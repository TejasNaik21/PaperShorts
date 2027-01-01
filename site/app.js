/* PaperShorts web app. Plain JS, no build step.
 * Data: data/index.json lists months; data/cards-YYYY-MM.json holds cards written by the pipeline.
 * If no real cards exist yet, data/demo.json is shown instead.
 * Reading state (read/unread, saved, reactions, quiz answers) lives in localStorage.
 */
(() => {
  "use strict";

  const STORE_KEY = "papershorts.v1";
  const CARRY_DAYS = 14; // unread cards stay in the feed this many days, then live in the archive
  const LANE_ORDER = ["research", "field", "world"];
  const REACTIONS = [
    ["fire", "🔥", "Fascinating"],
    ["mind", "🤯", "Learned something"],
    ["meh", "😴", "Not for me"],
  ];

  // ---------- state ----------
  const defaults = { read: {}, saved: {}, reactions: {}, quiz: {}, readDays: {}, settings: { autoReadOnDeep: true } };
  let store = load();
  function load() {
    try {
      const s = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
      return { ...defaults, ...s, settings: { ...defaults.settings, ...(s.settings || {}) } };
    } catch { return structuredClone(defaults); }
  }
  function save() { localStorage.setItem(STORE_KEY, JSON.stringify(store)); }

  let cards = [];
  let byId = new Map();
  let isDemo = false;
  let latestDate = "";
  let currentView = "feed";
  let taste = null;
  let peopleData = null;

  // ---------- helpers ----------
  const $ = (sel, root = document) => root.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const paras = (s) => String(s ?? "").split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean).map((p) => `<p>${esc(p)}</p>`).join("");
  // Sections are {text, quotes} in quote-checked cards and plain strings in older ones.
  const txt = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v.text || "" : Array.isArray(v) ? v.map(txt).join("\n\n") : v || "");
  const quotesOf = (v) => (v && typeof v === "object" && Array.isArray(v.quotes) ? v.quotes : []);
  function sourcesHTML(quotes, label = "From the paper") {
    if (!quotes || !quotes.length) return "";
    return `<details class="src"><summary>❝ ${esc(label)}</summary>${quotes.map((q) => `<blockquote>${esc(q)}</blockquote>`).join("")}</details>`;
  }
  const words = (s) => String(s ?? "").split(/\s+/).filter(Boolean).length;
  const localDate = (d = new Date()) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const addDays = (iso, n) => { const d = new Date(iso + "T12:00:00"); d.setDate(d.getDate() + n); return localDate(d); };
  const dayDiff = (a, b) => Math.round((new Date(a + "T12:00:00") - new Date(b + "T12:00:00")) / 86400000);
  const isRead = (id) => Boolean(store.read[id]);
  const safeUrl = (u) => { u = u || ""; if (u.startsWith("//")) u = "https:" + u; return /^https?:\/\//i.test(u) ? u : ""; };
  function hash(str) { let h = 2166136261; for (const ch of str) { h ^= ch.charCodeAt(0); h = Math.imul(h, 16777619); } return h >>> 0; }
  function dayLabel(iso) {
    const diff = dayDiff(latestDate, iso);
    if (diff === 0) return "Today";
    if (diff === 1) return "Yesterday";
    return new Date(iso + "T12:00:00").toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
  }
  function pubMonth(c) {
    let ym = c.published || "";
    if (!ym && /^\d{4}\./.test(c.arxiv_id || "")) ym = `20${c.arxiv_id.slice(0, 2)}-${c.arxiv_id.slice(2, 4)}`;
    const m = /^(\d{4})-(\d{2})/.exec(ym);
    if (!m) return "";
    return new Date(Number(m[1]), Number(m[2]) - 1, 15).toLocaleDateString(undefined, { month: "short", year: "numeric" });
  }
  function shortAuthors(a) {
    if (!a || !a.length) return "";
    const last = (n) => n.split(/\s+/).slice(-1)[0];
    return a.length > 2 ? `${last(a[0])} et al.` : a.map(last).join(" & ");
  }
  function toast(msg) {
    const t = $("#toast"); t.textContent = msg; t.classList.add("show");
    clearTimeout(toast._t); toast._t = setTimeout(() => t.classList.remove("show"), 1800);
  }

  // ---------- data ----------
  async function getJSON(url) {
    const r = await fetch(url, { cache: "no-cache" });
    if (!r.ok) throw new Error(`${url}: ${r.status}`);
    return r.json();
  }
  async function loadCards() {
    let list = [];
    try {
      const index = await getJSON("data/index.json");
      const months = await Promise.all((index.months || []).map((m) => getJSON(`data/cards-${m}.json`).catch(() => [])));
      list = months.flat();
    } catch { /* no real data yet */ }
    if (!list.length) {
      try {
        const demo = await getJSON("data/demo.json");
        const today = localDate();
        list = demo.cards.map((c) => ({ ...c, date: addDays(today, -(c.day_offset || 0)) }));
        isDemo = true;
      } catch { list = []; }
    }
    try { taste = await getJSON("data/taste.json"); } catch { taste = null; }
    try { peopleData = await getJSON("data/people.json"); } catch { peopleData = null; }
    cards = list.sort((a, b) => (b.date.localeCompare(a.date)) || (LANE_ORDER.indexOf(a.lane) - LANE_ORDER.indexOf(b.lane)));
    byId = new Map(cards.map((c) => [c.id, c]));
    const today = localDate();
    latestDate = cards.map((c) => c.date).filter((d) => d <= addDays(today, 1)).sort().pop() || today;
  }

  function feedCards() {
    const fresh = cards.filter((c) => c.date === latestDate);
    const missed = cards.filter((c) => c.date < latestDate && !isRead(c.id) && dayDiff(latestDate, c.date) <= CARRY_DAYS);
    return [...fresh, ...missed];
  }

  // ---------- feedback sync ----------
  // Reactions and saves are written to feedback/<device>.json in the GitHub repo, where the daily
  // pipeline reads them. The token stays in this browser and is sent only to api.github.com.
  const TOKEN_KEY = "papershorts.ghtoken";
  const FEEDBACK_DAYS = 180; // older feedback is not sent; the pipeline forgets it anyway
  const sync = { status: "", timer: null, busy: false };
  function repoSlug() {
    if (store.settings.repo) return store.settings.repo;
    const h = location.hostname;
    if (h.endsWith(".github.io")) {
      const repo = location.pathname.split("/").filter(Boolean)[0];
      if (repo) return `${h.split(".")[0]}/${repo}`;
    }
    return "";
  }
  function deviceId() {
    if (!store.settings.device) {
      store.settings.device = "dev-" + Math.random().toString(36).slice(2, 8);
      save();
    }
    return store.settings.device;
  }
  const b64 = (str) => { const bytes = new TextEncoder().encode(str); let bin = ""; bytes.forEach((b) => { bin += String.fromCharCode(b); }); return btoa(bin); };
  function feedbackPayload() {
    const cutoff = addDays(localDate(), -FEEDBACK_DAYS);
    const keep = (obj) => Object.fromEntries(Object.entries(obj).filter(([id]) => !byId.has(id) || byId.get(id).date >= cutoff));
    return { device: deviceId(), updated: new Date().toISOString(), reactions: keep(store.reactions), saved: keep(store.saved), read: keep(store.read) };
  }
  function scheduleSync(delay = 15000) {
    if (!localStorage.getItem(TOKEN_KEY) || isDemo) return;
    clearTimeout(sync.timer);
    sync.timer = setTimeout(pushFeedback, delay);
  }
  async function pushFeedback() {
    const token = localStorage.getItem(TOKEN_KEY); const slug = repoSlug();
    if (!token || !slug || sync.busy) return;
    sync.busy = true;
    const url = `https://api.github.com/repos/${slug}/contents/feedback/${deviceId()}.json`;
    const headers = { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json" };
    try {
      const cur = await fetch(url, { headers, cache: "no-store" });
      const sha = cur.ok ? (await cur.json()).sha : undefined;
      if (!cur.ok && cur.status !== 404) throw new Error(`GitHub said ${cur.status}`);
      const body = { message: `feedback: ${deviceId()}`, content: b64(JSON.stringify(feedbackPayload(), null, 1)), ...(sha ? { sha } : {}) };
      const r = await fetch(url, { method: "PUT", headers, body: JSON.stringify(body) });
      if (!r.ok) throw new Error(`GitHub said ${r.status}${r.status === 401 || r.status === 403 ? " (check the token's permissions)" : ""}`);
      store.settings.lastSync = new Date().toISOString(); save();
      sync.status = "";
    } catch (err) {
      sync.status = String(err.message || err);
    } finally {
      sync.busy = false;
      if (currentView === "me") renderMe();
    }
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden" && sync.timer) { clearTimeout(sync.timer); pushFeedback(); } });

  // ---------- follow: seed papers, people, card requests ----------
  // Stored in feedback/follow.json in the repo (one shared file, so phone and laptop agree).
  const SEED_LIFE_DAYS = 180;
  const MAX_PEOPLE = 5;
  const follow = { data: { seeds: [], people: [], card_requests: [] }, sha: null, loaded: false, error: "", busy: false };
  const ghHeaders = () => ({ Authorization: `Bearer ${localStorage.getItem(TOKEN_KEY)}`, Accept: "application/vnd.github+json" });
  const followUrl = () => `https://api.github.com/repos/${repoSlug()}/contents/feedback/follow.json`;
  const fromB64 = (b) => new TextDecoder().decode(Uint8Array.from(atob(b.replace(/\n/g, "")), (ch) => ch.charCodeAt(0)));
  function normFollow(d) { return { seeds: d.seeds || [], people: d.people || [], card_requests: d.card_requests || [] }; }
  async function fetchFollow() {
    const slug = repoSlug();
    if (!slug) throw new Error("Can't tell which GitHub repo this site belongs to");
    if (localStorage.getItem(TOKEN_KEY)) {
      const r = await fetch(followUrl(), { headers: ghHeaders(), cache: "no-store" });
      if (r.status === 404) return { data: normFollow({}), sha: null };
      if (!r.ok) throw new Error(`GitHub said ${r.status}`);
      const j = await r.json();
      return { data: normFollow(JSON.parse(fromB64(j.content))), sha: j.sha };
    }
    const r = await fetch(`https://raw.githubusercontent.com/${slug}/main/feedback/follow.json`, { cache: "no-store" });
    return { data: normFollow(r.ok ? await r.json() : {}), sha: null };
  }
  async function loadFollow() {
    try { const f = await fetchFollow(); follow.data = f.data; follow.sha = f.sha; follow.error = ""; }
    catch (err) { follow.error = String(err.message || err); }
    follow.loaded = true;
    if (currentView === "follow") renderFollow();
  }
  async function updateFollow(mutate, okMsg) {
    if (!localStorage.getItem(TOKEN_KEY)) { toast("Connect GitHub on the You tab first"); return false; }
    if (follow.busy) return false;
    follow.busy = true;
    try {
      for (let attempt = 0; attempt < 2; attempt++) {
        const cur = await fetchFollow();  // always apply the change to the latest version
        const data = structuredClone(cur.data);
        mutate(data);
        const body = { message: "follow: update", content: b64(JSON.stringify(data, null, 1)), ...(cur.sha ? { sha: cur.sha } : {}) };
        const r = await fetch(followUrl(), { method: "PUT", headers: ghHeaders(), body: JSON.stringify(body) });
        if (r.ok) { follow.data = data; follow.sha = (await r.json()).content?.sha || null; if (okMsg) toast(okMsg); return true; }
        if (r.status !== 409 && r.status !== 422) throw new Error(`GitHub said ${r.status}`);
      }
      throw new Error("the file changed while saving; try again");
    } catch (err) { toast(`Couldn't save: ${err.message || err}`); return false; }
    finally { follow.busy = false; if (currentView === "follow") renderFollow(); }
  }
  function parseIdentifier(text) {
    text = (text || "").trim();
    let m = /arxiv\.org\/(?:abs|pdf|html)\/(\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?\/\d{7})/i.exec(text) || /^(?:arxiv:)?\s*(\d{4}\.\d{4,5})(v\d+)?$/i.exec(text);
    if (m) return "arxiv:" + m[1];
    m = /10\.\d{4,9}\/[^\s"<>?#]+/.exec(text);
    if (m) {
      const doi = m[0].replace(/[.,;)]+$/, "");
      const a = /^10\.48550\/arxiv\.(.+)$/i.exec(doi);
      return a ? "arxiv:" + a[1] : "doi:" + doi.toLowerCase();
    }
    return "";
  }
  async function openalexWork(id) {
    const doi = id.startsWith("arxiv:") ? "10.48550/arXiv." + id.slice(6) : id.slice(4);
    const r = await fetch(`https://api.openalex.org/works/doi:${encodeURIComponent(doi).replace(/%2F/g, "/")}`);
    return r.ok ? r.json() : null;
  }
  const seedWeight = (sd) => Math.max(0, 1 - dayDiff(localDate(), sd.added || localDate()) / SEED_LIFE_DAYS);
  async function addSeed(id, title = "") {
    if (!id) { toast("Paste an arXiv link or ID, or a DOI"); return; }
    if (follow.data.seeds.some((sd) => sd.id === id)) { toast("Already a seed paper"); return; }
    if (!title) { try { title = (await openalexWork(id))?.title || ""; } catch { /* the pipeline resolves it later */ } }
    await updateFollow((d) => { d.seeds = d.seeds.filter((sd) => sd.id !== id); d.seeds.push({ id, title, added: localDate() }); },
      title ? `🌱 Seed added: ${title.slice(0, 40)}…` : "🌱 Seed added; details appear after the next run");
  }
  function seedFromCard(c) {
    if (c.arxiv_id) return "arxiv:" + c.arxiv_id;
    if (c.doi) return "doi:" + c.doi.toLowerCase();
    return "";
  }

  // ---------- actions ----------
  function setRead(id, value) {
    if (value) {
      store.read[id] = Date.now();
      const d = localDate();
      store.readDays[d] = (store.readDays[d] || 0) + 1;
    } else {
      delete store.read[id];
    }
    save();
    refreshCardState(id);
    renderProgress();
    scheduleSync();
  }
  function toggleSaved(id) {
    if (store.saved[id]) { delete store.saved[id]; toast("Removed from weekend queue"); }
    else { store.saved[id] = Date.now(); toast("Saved for the weekend 🔖"); }
    save(); refreshCardState(id); scheduleSync();
  }
  function react(id, key) {
    store.reactions[id] = store.reactions[id] === key ? undefined : key;
    if (!store.reactions[id]) delete store.reactions[id];
    save(); refreshCardState(id); scheduleSync();
  }
  function answerQuiz(id, choice) {
    if (store.quiz[id] !== undefined) return;
    store.quiz[id] = choice; save();
    document.querySelectorAll(`[data-quiz="${CSS.escape(id)}"]`).forEach((el) => { el.outerHTML = quizHTML(byId.get(id), true); });
    const c = byId.get(id);
    toast(choice === c.quiz.answer ? "Nice, you'd have had a lead 🎯" : "Now you know one more pattern ✦");
  }

  function streak() {
    let n = 0; let d = localDate();
    if (!store.readDays[d]) d = addDays(d, -1);
    while (store.readDays[d]) { n++; d = addDays(d, -1); }
    return n;
  }

  // ---------- rendering: shared bits ----------
  function coverArt(c) {
    const h = hash(c.id);
    const lanes = { research: 275, field: 205, world: 30 };
    const hue = ((lanes[c.lane] ?? h % 360) + (h % 40) - 20 + 360) % 360;
    const waves = [0, 1, 2, 3].map((i) => {
      const amp = 10 + ((h >>> (i * 3)) % 26); const y = 40 + i * 22; const k = 1 + ((h >>> (i * 5)) % 3);
      let d = `M0 ${y}`;
      for (let x = 0; x <= 400; x += 10) d += ` L${x} ${(y + amp * Math.sin((x / 400) * Math.PI * 2 * k + i)).toFixed(1)}`;
      return `<path d="${d}" fill="none" stroke="hsla(${(hue + i * 25) % 360},90%,75%,${0.18 + i * 0.07})" stroke-width="${1.5 + i * 0.6}"/>`;
    }).join("");
    const orbs = [0, 1, 2].map((i) => `<circle cx="${(h >>> (i * 4)) % 400}" cy="${(h >>> (i * 6)) % 150}" r="${20 + ((h >>> i) % 50)}" fill="hsla(${(hue + 40 * i) % 360},80%,60%,.18)"/>`).join("");
    return `<div class="art"><svg viewBox="0 0 400 150" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs><linearGradient id="g${esc(c.id)}" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="hsl(${hue},55%,18%)"/><stop offset="1" stop-color="hsl(${(hue + 50) % 360},60%,9%)"/></linearGradient></defs>
      <rect width="400" height="150" fill="url(#g${esc(c.id)})"/>${orbs}${waves}</svg>
      <span class="emoji">${esc(c.emoji || "📄")}</span></div>`;
  }
  function cover(c) {
    const img = safeUrl(c.image);
    // Generated art sits underneath; if the figure fails to load it is simply removed.
    return coverArt(c) + (img
      ? `<img style="position:relative" src="${esc(img)}" alt="${esc(c.image_caption || "Figure from the paper")}" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">`
      : "");
  }
  function badges(c, inFeed) {
    const out = [`<span class="badge lane-${esc(c.lane)}">${esc(c.lane_label || c.lane)}</span>`];
    if (inFeed && c.date < latestDate) out.push(`<span class="badge missed">Missed · ${esc(dayLabel(c.date))}</span>`);
    if (c.editorial) out.push(`<span class="badge editorial">★ ${esc(c.editorial)}</span>`);
    if (c.lane === "requested") out.push(`<span class="badge lane-research">You asked for this</span>`);
    if (c.status === "preprint") out.push(`<span class="badge missed" title="Not peer-reviewed yet">Preprint</span>`);
    else if (c.status === "peer-reviewed") out.push(`<span class="badge editorial" title="Published in a peer-reviewed journal">Peer-reviewed</span>`);
    if (isRead(c.id)) out.push(`<span class="badge read">✓ Read</span>`);
    if (isDemo) out.push(`<span class="badge missed" title="Written by Kiro from memory to show the format. Numbers may be approximate.">Demo sample</span>`);
    return out.join("");
  }
  function quizHTML(c, revealed) {
    if (!c.quiz) return "";
    const ans = store.quiz[c.id];
    const done = revealed || ans !== undefined;
    const opts = c.quiz.options.map((o, i) => {
      let cls = "quiz-opt";
      if (done && i === c.quiz.answer) cls += " right";
      else if (done && i === ans) cls += " wrong";
      return `<button class="${cls}" data-action="quiz" data-id="${esc(c.id)}" data-choice="${i}" ${done ? "disabled" : ""}>${esc(o)}</button>`;
    }).join("");
    return `<div class="quiz" data-quiz="${esc(c.id)}">
      <p class="quiz-q"><b>🧩 Guess the method.</b> ${esc(c.quiz.question)}</p>${opts}
      ${done ? `<p class="quiz-ex">${esc(c.quiz.explanation)} <span class="label">wrong options are made up</span></p>` : ""}</div>`;
  }
  function actionsHTML(c) {
    const r = store.reactions[c.id];
    return `<div class="actions" data-actions="${esc(c.id)}">
      <button class="act done ${isRead(c.id) ? "on" : ""}" data-action="read" data-id="${esc(c.id)}" title="Mark read / unread (r)">
        ${isRead(c.id) ? "✓ Read" : "○ Unread"}</button>
      <button class="act ${store.saved[c.id] ? "on" : ""}" data-action="save" data-id="${esc(c.id)}" title="Save for weekend deep reading (s)">🔖</button>
      <button class="act ${follow.data.seeds.some((sd) => sd.id === seedFromCard(c)) ? "on" : ""}" data-action="seed-card" data-id="${esc(c.id)}" title="More like this: make it a seed paper">🌱</button>
      <span class="react">${REACTIONS.map(([k, e, l]) => `<button class="act ${r === k ? "on" : ""}" data-action="react" data-id="${esc(c.id)}" data-key="${k}" title="${l}">${e}</button>`).join("")}</span>
      ${c.deep ? `<button class="act deeper" data-action="deep" data-id="${esc(c.id)}" title="Go deeper (Enter)">Go deeper →</button>`
               : `<a class="act deeper" href="${esc(safeUrl(c.url))}" target="_blank" rel="noopener">Open paper ↗</a>`}
    </div>`;
  }
  function metaHTML(c) {
    const mins = Math.max(1, Math.round(words(txt(c.story)) / 220));
    const pub = pubMonth(c);
    return `<div class="meta"><span>${esc(c.source)}</span>${pub ? `<span>·</span><span title="Published">${esc(pub)}</span>` : ""}<span>·</span><span>${esc(shortAuthors(c.authors))}</span>
      <span>·</span><span>${mins} min</span>${c.basis === "abstract only" ? `<span>·</span><span title="Full text was not available; card is based on the abstract">abstract-based</span>` : ""}${c.grounding ? `<span>·</span><span class="sourced" title="${esc(groundingNote(c))}">✓ sourced</span>` : ""}</div>`;
  }

  function groundingNote(c) {
    const g = c.grounding; if (!g) return "";
    const removed = (g.removed || []).length + (g.numbers_removed || 0);
    return `${g.quotes_verified}/${g.quotes_total} quotes found in the paper${removed ? ` · ${removed} unsupported part${removed > 1 ? "s" : ""} removed` : ""}`;
  }
  function storyHTML(c) {
    if (c.story_is_abstract) return `<p class="label">Abstract, in the authors' words</p>${paras(c.story)}`;
    if (!Array.isArray(c.story)) return paras(c.story);
    return c.story.map((p) => `<p>${esc(p.text)}</p>${sourcesHTML(p.quotes, "Source")}`).join("");
  }
  function cardHTML(c) {
    return `<section class="slot" data-card="${esc(c.id)}">
      <article class="card ${isRead(c.id) ? "is-read" : ""}" aria-label="${esc(c.hook)}">
        <div class="cover">${cover(c)}<div class="cover-badges">${badges(c, true)}</div></div>
        <div class="card-body">
          <h2 class="hook">${esc(c.hook)}</h2>
          ${metaHTML(c)}
          <div class="story">
            ${c.teaser ? `<p class="teaser">${esc(c.teaser)}</p>` : ""}
            ${storyHTML(c)}
            ${quizHTML(c)}
          </div>
        </div>
        ${actionsHTML(c)}
      </article></section>`;
  }

  function refreshCardState(id) {
    const c = byId.get(id); if (!c) return;
    document.querySelectorAll(`[data-actions="${CSS.escape(id)}"]`).forEach((el) => { el.outerHTML = actionsHTML(c); });
    document.querySelectorAll(`[data-card="${CSS.escape(id)}"] .card`).forEach((el) => {
      el.classList.toggle("is-read", isRead(id));
      const b = el.querySelector(".cover-badges"); if (b) b.innerHTML = badges(c, true);
    });
  }

  function renderProgress() {
    const fresh = cards.filter((c) => c.date === latestDate);
    const dots = fresh.map((c) => `<span class="dot ${isRead(c.id) ? "on" : ""}"></span>`).join("");
    const s = streak();
    $("#today-progress").innerHTML = `${s ? `<span class="streak" title="Days in a row with at least one card read">🔥 ${s}</span>` : ""}<span class="dots" title="Today's cards read">${dots}</span>`;
  }

  // ---------- views ----------
  function renderFeed() {
    const view = $("#view");
    view.className = "feed-mode";
    const list = feedCards();
    const missed = list.filter((c) => c.date < latestDate).length;
    const banner = "";
    const unreadLeft = list.filter((c) => !isRead(c.id)).length;
    const end = `<section class="slot"><article class="card endcard">
        <div class="big">${unreadLeft ? "📚" : "🌙"}</div>
        <h2>${unreadLeft ? `${unreadLeft} still unread` : "You're all caught up"}</h2>
        <p>${unreadLeft ? "Unread cards stay in your feed for two weeks, then move to the archive." : "New cards arrive tomorrow. Meanwhile, browse the patterns you've collected."}</p>
        ${isDemo ? `<p class="banner">These are demo cards Kiro wrote from memory about well-known papers to show the format. Numbers may be approximate and the cover art stands in for real figures. Real cards come from the daily pipeline, which reads each paper's full text.</p>` : ""}
        ${missed ? `<p>Includes ${missed} card${missed > 1 ? "s" : ""} carried over from earlier days.</p>` : ""}
        <div class="pill-row"><button class="btn" data-nav="atlas">✦ Method atlas</button><button class="btn" data-nav="saved">🔖 Weekend queue</button></div>
      </article></section>`;
    view.innerHTML = list.length
      ? banner + list.map(cardHTML).join("") + end
      : `<div class="page"><div class="empty">No cards yet.<br>Run the pipeline to generate today's cards.</div></div>`;
    view.scrollTop = 0;
  }

  function rowHTML(c) {
    return `<button class="row" data-action="open" data-id="${esc(c.id)}">
      <span class="unread-dot ${isRead(c.id) ? "no" : ""}"></span>
      <span class="em">${esc(c.emoji || "📄")}</span>
      <span><div class="rt">${esc(c.hook)}</div>
      <div class="rm"><span>${esc(dayLabel(c.date))}</span><span>${esc(c.lane_label || c.lane)}</span><span>${esc(c.source)}</span>
      ${store.saved[c.id] ? "<span>🔖</span>" : ""}${store.reactions[c.id] ? `<span>${REACTIONS.find((r) => r[0] === store.reactions[c.id])?.[1] || ""}</span>` : ""}</div></span>
    </button>`;
  }

  function matches(c, q) {
    if (!q) return true;
    const hay = [c.hook, c.title, txt(c.story), c.source, (c.tags || []).join(" "), (c.authors || []).join(" "),
      ...(c.patterns || []).flatMap((p) => [p.problem, p.method]), ...((c.deep && c.deep.methods) || []).map((m) => m.name)].join(" ").toLowerCase();
    return q.toLowerCase().split(/\s+/).every((w) => hay.includes(w));
  }

  const archiveState = { q: "", filter: "all", lane: "" };
  function renderArchive() {
    const view = $("#view"); view.className = "";
    const filters = [["all", "All"], ["unread", "Unread"], ["read", "Read"], ["fire", "🔥 Loved"]];
    const lanes = [...new Map(cards.map((c) => [c.lane, c.lane_label || c.lane])).entries()];
    let list = cards.filter((c) => matches(c, archiveState.q));
    if (archiveState.filter === "unread") list = list.filter((c) => !isRead(c.id));
    if (archiveState.filter === "read") list = list.filter((c) => isRead(c.id));
    if (archiveState.filter === "fire") list = list.filter((c) => store.reactions[c.id] === "fire");
    if (archiveState.lane) list = list.filter((c) => c.lane === archiveState.lane);
    let lastGroup = ""; let body = "";
    for (const c of list) {
      const g = dayLabel(c.date);
      if (g !== lastGroup) { body += `<div class="group-h">${esc(g)}</div>`; lastGroup = g; }
      body += rowHTML(c);
    }
    view.innerHTML = `<div class="page"><h1>Archive</h1><p class="sub">Every card so far. Search covers titles, stories, tags, methods and authors.</p>
      <input class="search" id="archive-q" type="search" placeholder="Search e.g. squeezing, GRAPE, non-Markovian…" value="${esc(archiveState.q)}">
      <div class="filters">${filters.map(([k, l]) => `<button class="chip ${archiveState.filter === k ? "on" : ""}" data-action="afilter" data-key="${k}">${l}</button>`).join("")}
      ${lanes.map(([k, l]) => `<button class="chip ${archiveState.lane === k ? "on" : ""}" data-action="alane" data-key="${esc(k)}">${esc(l)}</button>`).join("")}</div>
      <div id="archive-list">${body || `<div class="empty">Nothing matches.</div>`}</div></div>`;
  }

  function renderSaved() {
    const view = $("#view"); view.className = "";
    const list = cards.filter((c) => store.saved[c.id]).sort((a, b) => store.saved[b.id] - store.saved[a.id]);
    view.innerHTML = `<div class="page"><h1>Weekend queue</h1>
      <p class="sub">Papers you want to read properly. Each deep dive has a "where to look" note so you know which sections to start with.</p>
      ${list.map(rowHTML).join("") || `<div class="empty">Nothing saved yet.<br>Tap 🔖 on a card to queue it for the weekend.</div>`}</div>`;
  }

  const atlasState = { by: "problem", q: "" };
  function renderAtlas() {
    const view = $("#view"); view.className = "";
    const groups = new Map();
    for (const c of cards) {
      for (const p of c.patterns || []) {
        const [outer, inner] = atlasState.by === "problem" ? [p.problem, p.method] : [p.method, p.problem];
        if (!groups.has(outer)) groups.set(outer, new Map());
        const g = groups.get(outer);
        if (!g.has(inner)) g.set(inner, []);
        if (!g.get(inner).includes(c)) g.get(inner).push(c);
      }
    }
    const q = atlasState.q.toLowerCase();
    const entries = [...groups.entries()]
      .filter(([outer, inner]) => !q || outer.toLowerCase().includes(q) || [...inner.keys()].some((k) => k.toLowerCase().includes(q)))
      .sort((a, b) => [...b[1].values()].flat().length - [...a[1].values()].flat().length);
    const body = entries.map(([outer, inner]) => {
      const n = new Set([...inner.values()].flat()).size;
      return `<div class="atlas-p"><h3>${esc(outer)}</h3><div class="count">${n} paper${n > 1 ? "s" : ""}</div>
        ${[...inner.entries()].map(([name, cs]) => `<div class="atlas-m"><span class="mname">${esc(name)}</span>
          ${cs.map((c) => `<button class="chip" data-action="open" data-id="${esc(c.id)}">${esc(c.emoji || "📄")} ${esc(c.hook.slice(0, 48))}${c.hook.length > 48 ? "…" : ""}</button>`).join("")}</div>`).join("")}
      </div>`;
    }).join("");
    view.innerHTML = `<div class="page"><h1>Method atlas</h1>
      <p class="sub">Every card adds a "this kind of problem → this kind of method" link. When you're stuck, look up your problem type and see what has worked before.</p>
      <div class="toggle"><button class="chip ${atlasState.by === "problem" ? "on" : ""}" data-action="atlasby" data-key="problem">By problem</button>
      <button class="chip ${atlasState.by === "method" ? "on" : ""}" data-action="atlasby" data-key="method">By method</button></div>
      <input class="search" id="atlas-q" type="search" placeholder="Filter e.g. bound, decoherence, optimization…" value="${esc(atlasState.q)}">
      ${body || `<div class="empty">The atlas fills up as you get cards.</div>`}</div>`;
  }

  const followState = { q: "", results: null, searching: false, allPositions: false };
  function renderFollow() {
    const view = $("#view"); view.className = "";
    const canEdit = Boolean(localStorage.getItem(TOKEN_KEY));
    if (!follow.loaded) { loadFollow(); }
    const seeds = follow.data.seeds;
    const seedRows = seeds.map((sd) => {
      const w = seedWeight(sd);
      return `<div class="row" style="cursor:default"><span class="em">🌱</span><span style="flex:1">
        <div class="rt">${esc(sd.title || sd.id)}</div>
        <div class="rm"><span>added ${esc(sd.added || "")}</span><span>${w > 0 ? `${Math.round(w * 100)}% strength` : "expired"}</span></div>
        <div class="fade"><i style="width:${Math.round(w * 100)}%"></i></div>
        ${canEdit ? `<div style="margin-top:8px"><button class="chip" data-action="seed-renew" data-key="${esc(sd.id)}">↻ Renew</button><button class="chip" data-action="seed-remove" data-key="${esc(sd.id)}">✕ Remove</button></div>` : ""}
      </span></div>`;
    }).join("");
    const people = follow.data.people;
    const worksFor = (pid) => ((peopleData?.people || []).find((x) => x.openalex_id === pid)?.works || [])
      .filter((w) => followState.allPositions || ["first", "last"].includes(w.position));
    const requested = new Set(follow.data.card_requests.map((r) => r.openalex_id));
    const cardFor = (wid) => cards.find((c) => c.request_id === wid);
    const peopleBlocks = people.map((pp) => {
      const works = worksFor(pp.openalex_id);
      return `<div class="atlas-p"><div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline">
          <h3>${esc(pp.name)}</h3>${canEdit ? `<button class="chip" data-action="person-remove" data-key="${esc(pp.openalex_id)}">Unfollow</button>` : ""}</div>
        <div class="count">${esc(pp.institution || "")}</div>
        ${works.length ? works.map((w) => {
          const c = cardFor(w.openalex_id);
          const btn = c ? `<button class="chip" data-action="open" data-id="${esc(c.id)}">Open card →</button>`
            : requested.has(w.openalex_id) ? `<span class="chip">Card coming in the next run</span>`
            : canEdit ? `<button class="chip" data-action="request-card" data-key="${esc(w.openalex_id)}" data-title="${esc(w.title)}">✦ Make a card</button>` : "";
          return `<div class="atlas-m" style="display:block">
            <a href="${esc(safeUrl(w.url))}" target="_blank" rel="noopener" style="color:var(--text);font-weight:600;text-decoration:none">${esc(w.title)}</a>
            <div class="rm" style="font-size:12.5px;color:var(--faint);margin:4px 0;display:flex;gap:8px;flex-wrap:wrap">
              <span>${esc(w.date)}</span><span>${esc(w.venue)}</span><span style="color:${w.status === "preprint" ? "var(--warn)" : "var(--good)"}">${w.status === "preprint" ? "Preprint" : "Peer-reviewed"}</span>
              <span>${esc(w.position)} author${w.n_authors > 1 ? ` of ${w.n_authors}` : ""}</span></div>${btn}</div>`;
        }).join("") : `<p class="meta">${peopleData && (peopleData.people || []).some((x) => x.openalex_id === pp.openalex_id)
          ? `No ${followState.allPositions ? "" : "first- or last-author "}papers in the last ${peopleData.lookback_days || 120} days.` : "Papers appear after the next daily run."}</p>`}
      </div>`;
    }).join("");
    const results = followState.results ? (followState.results.length ? followState.results.map((a) => {
      const already = people.some((pp) => pp.openalex_id === a.id);
      return `<div class="row" style="cursor:default"><span style="flex:1"><div class="rt">${esc(a.name)}</div>
        <div class="rm"><span>${esc(a.institution || "no institution listed")}</span><span>${a.works} works</span>${a.topic ? `<span>${esc(a.topic)}</span>` : ""}${a.orcid ? `<span>ORCID ✓</span>` : ""}</div></span>
        ${already ? `<span class="chip">Following</span>` : `<button class="btn" data-action="person-add" data-key="${esc(a.id)}">Follow</button>`}</div>`;
    }).join("") : `<div class="empty">No one found.</div>`) : "";
    view.innerHTML = `<div class="page"><h1>Follow</h1>
      ${follow.error ? `<div class="banner">${esc(follow.error)}</div>` : ""}
      ${!canEdit ? `<div class="banner">To add seeds or people, connect GitHub on the <b>You</b> tab.</div>` : ""}
      <div class="group-h">Seed papers</div>
      <p class="sub">Papers that capture your work. New papers that cite them join your feed, and their topics rank higher. A seed fades to zero over 6 months unless you renew it.</p>
      ${canEdit ? `<div style="display:flex;gap:8px;margin-bottom:12px"><input class="search" id="seed-input" placeholder="arXiv link or ID, or DOI" style="margin:0" autocomplete="off">
        <button class="btn primary" data-action="seed-add">Add</button></div>` : ""}
      ${seedRows || `<div class="empty" style="padding:16px">No seed papers yet. Tip: tap 🌱 on any card.</div>`}
      <div class="group-h">People (${people.length}/${MAX_PEOPLE})</div>
      <p class="sub">Recent papers by researchers you follow. Their first- and last-author papers also rank higher in your feed.</p>
      ${canEdit && people.length < MAX_PEOPLE ? `<div style="display:flex;gap:8px;margin-bottom:12px"><input class="search" id="person-q" placeholder="Search a name, e.g. Warren" value="${esc(followState.q)}" style="margin:0" autocomplete="off">
        <button class="btn primary" data-action="person-search">${followState.searching ? "…" : "Search"}</button></div>${results}` : ""}
      ${people.length ? `<div class="filters"><button class="chip ${followState.allPositions ? "" : "on"}" data-action="positions" data-key="fl">First/last author</button><button class="chip ${followState.allPositions ? "on" : ""}" data-action="positions" data-key="all">All papers</button></div>` : ""}
      ${peopleBlocks}
    </div>`;
  }
  async function searchPeople(q) {
    followState.q = q; followState.searching = true; renderFollow();
    try {
      const r = await fetch(`https://api.openalex.org/authors?search=${encodeURIComponent(q)}&per-page=8`);
      const j = r.ok ? await r.json() : { results: [] };
      followState.results = (j.results || []).map((a) => ({
        id: (a.id || "").split("/").pop(), name: a.display_name, works: a.works_count || 0, orcid: a.orcid || "",
        institution: (a.last_known_institutions || [])[0]?.display_name || "",
        topic: (a.topics || [])[0]?.display_name || "",
      }));
    } catch { followState.results = []; toast("Search failed"); }
    followState.searching = false; renderFollow();
  }

  function renderMe() {
    const view = $("#view"); view.className = "";
    const readN = Object.keys(store.read).filter((id) => byId.has(id)).length;
    const quizN = Object.entries(store.quiz).filter(([id]) => byId.has(id));
    const right = quizN.filter(([id, a]) => byId.get(id).quiz && a === byId.get(id).quiz.answer).length;
    const methods = new Set(cards.filter((c) => isRead(c.id)).flatMap((c) => (c.patterns || []).map((p) => p.method)));
    const heat = Array.from({ length: 28 }, (_, i) => {
      const n = store.readDays[addDays(localDate(), i - 27)] || 0;
      return `<i class="${n >= 3 ? "l3" : n === 2 ? "l2" : n === 1 ? "l1" : ""}" title="${addDays(localDate(), i - 27)}: ${n}"></i>`;
    }).join("");
    view.innerHTML = `<div class="page"><h1>You</h1>
      <div class="stats">
        <div class="stat"><div class="n">🔥 ${streak()}</div><div class="l">day streak</div></div>
        <div class="stat"><div class="n">${readN}</div><div class="l">cards read</div></div>
        <div class="stat"><div class="n">${methods.size}</div><div class="l">methods met</div></div>
      </div>
      <div class="group-h">Last 4 weeks</div><div class="heat">${heat}</div>
      <div class="stats" style="grid-template-columns:1fr 1fr">
        <div class="stat"><div class="n">${quizN.length ? Math.round((100 * right) / quizN.length) : 0}%</div><div class="l">"guess the method" right (${right}/${quizN.length})</div></div>
        <div class="stat"><div class="n">${Object.keys(store.saved).length}</div><div class="l">in weekend queue</div></div>
      </div>
      ${tasteHTML()}
      <div class="group-h">Settings</div>
      ${syncHTML()}
      <label class="setting"><span>Mark read when I open "Go deeper"<small>Otherwise only the Read button marks a card read.</small></span>
        <input type="checkbox" id="set-autoread" ${store.settings.autoReadOnDeep ? "checked" : ""}></label>
      <div class="setting"><span>Back up or move your reading history<small>Reading history is stored in this browser. With sync on, reactions, saves and read marks are also sent to your repo.</small></span>
        <span><button class="btn" data-action="export">Export</button> <button class="btn" data-action="import">Import</button></span></div>
      <div class="setting"><span>Keyboard<small>↑/↓ or j/k move between cards · Enter go deeper · r read · s save · Esc close</small></span></div>
      <input type="file" id="import-file" accept="application/json" hidden>
    </div>`;
  }

  function tasteHTML() {
    const t = taste || {};
    const terms = Object.entries(t.terms || {});
    const pos = terms.filter(([, w]) => w > 0).slice(0, 12);
    const neg = terms.filter(([, w]) => w < 0).slice(0, 6);
    const n = t.notes || {};
    const st = t.stats || {};
    const body = (n.summary || pos.length || neg.length)
      ? `${n.summary ? `<p class="sub" style="margin:0 0 10px">${esc(n.summary)}</p>` : ""}
         ${pos.length ? `<div>${pos.map(([k]) => `<span class="chip" style="color:var(--good)">＋ ${esc(k)}</span>`).join("")}</div>` : ""}
         ${neg.length ? `<div>${neg.map(([k]) => `<span class="chip" style="color:var(--bad)">− ${esc(k)}</span>`).join("")}</div>` : ""}`
      : `<p class="sub" style="margin:0">Nothing learned yet. React to cards with 🔥 🤯 😴 or save them, and turn on sync below. A topic needs reactions on at least ${st.min_cards_per_term || 2} cards before it counts.</p>`;
    return `<div class="group-h">What PaperShorts has learned</div>
      <div class="atlas-p">${body}
      <p class="meta" style="margin:10px 0 0">Recomputed daily from ${st.feedback_cards || 0} cards with feedback. Older reactions fade (half-life ${st.half_life_days || 45} days) and are forgotten after ${st.forget_after_days || 180} days. Your profile in profile.toml always comes first.</p></div>`;
  }
  function syncHTML() {
    const has = Boolean(localStorage.getItem(TOKEN_KEY));
    const last = store.settings.lastSync ? new Date(store.settings.lastSync).toLocaleString() : "never";
    return `<div class="setting" style="display:block">
      <span>Send reactions to the pipeline<small>So tomorrow's picks learn from today's 🔥/🤯/😴 and 🔖. Needs a GitHub token that can write only to ${esc(repoSlug() || "your PaperShorts repo")}; it stays in this browser.</small></span>
      ${has
        ? `<p class="meta" style="margin:8px 0">Connected as device <b>${esc(deviceId())}</b> · last sync ${esc(last)}${sync.status ? ` · <span style="color:var(--bad)">${esc(sync.status)}</span>` : ""}</p>
           <button class="btn" data-action="sync-now">Sync now</button> <button class="btn" data-action="sync-off">Disconnect</button>`
        : `<div style="display:flex;gap:8px;margin-top:8px"><input class="search" id="gh-token" type="password" placeholder="github_pat_…" style="margin:0" autocomplete="off">
           <button class="btn primary" data-action="sync-on">Connect</button></div>`}
    </div>`;
  }

  // ---------- deep sheet ----------
  function sec(title, body, cls = "", label = "") {
    return body ? `<div class="sec ${cls}"><h3>${esc(title)}${label ? ` <span class="label">${esc(label)}</span>` : ""}</h3>${body}</div>` : "";
  }
  const fact = (v) => (txt(v) ? paras(txt(v)) + sourcesHTML(quotesOf(v)) : "");
  function deepHTML(c) {
    const d = c.deep || {};
    const img = safeUrl(c.image);
    const methods = (d.methods || []).map((m, i) => `<details class="method" ${i === 0 ? "open" : ""}>
        <summary><span>${esc(m.name)}</span></summary>
        <dl>${m.what ? `<dt>What it does</dt><dd>${esc(m.what)}</dd>` : ""}
          ${m.role ? `<dt>Its job in this paper</dt><dd>${esc(m.role)}</dd>` : ""}
          ${m.intuition ? `<dt>Intuition <span class="label">explanation</span></dt><dd>${esc(m.intuition)}</dd>` : ""}
          ${m.reach_for_it_when ? `<dt>Reach for it when <span class="label">general pattern, not from the paper</span></dt><dd class="reach">${esc(m.reach_for_it_when)}</dd>` : ""}
          ${m.quotes ? `<dd>${sourcesHTML(m.quotes)}</dd>` : ""}</dl></details>`).join("");
    const sClass = (s) => (/partly/i.test(s) ? "s-partly" : /shown/i.test(s) ? "s-shown" : "s-claimed");
    const claims = (d.claims || []).length
      ? `<table class="claims">${d.claims.map((cl) => `<tr><td><b>${esc(cl.claim)}</b><br><span style="color:var(--muted)">${esc(cl.evidence)}</span>${sourcesHTML(cl.quotes)}</td>
          <td><span class="strength ${sClass(cl.strength)}">${esc(cl.strength)}</span></td></tr>`).join("")}</table>` : "";
    const gloss = (d.glossary || []).length ? `<dl class="gloss">${d.glossary.map((g) => `<dt>${esc(g.term)}</dt><dd>${esc(g.meaning)}</dd>`).join("")}</dl>` : "";
    const v = c.verdict;
    const verdict = v ? `<div class="verdict v-${esc((v.read_full || "").toLowerCase())}"><b>Full read: ${esc(v.read_full)}</b><span>${esc(v.reason)} <span class="label">opinion</span></span></div>` : "";
    const gnote = c.grounding ? `<p class="meta sourced-note">✓ ${esc(groundingNote(c))}. Tap ❝ under a section to see the exact sentences it is based on.</p>`
      : isDemo ? "" : `<p class="meta sourced-note" style="color:var(--warn)">Written before quote checking existed; not verified against the paper.</p>`;
    const patterns = (c.patterns || []).map((p) => `<button class="chip" data-action="atlas-jump" data-key="${esc(p.problem)}">${esc(p.problem)} <span class="arrow">→</span> ${esc(p.method)}</button>`).join("");
    return `<div class="sheet-head"><span class="grab"></span><span class="t">${esc(c.emoji || "")} ${esc(c.hook)}</span>
        <button class="close" data-close aria-label="Close">✕</button></div>
      <div class="deep">
        <div class="cover-badges" style="position:static;margin-top:12px">${badges(c, false)}</div>
        <h2>${esc(c.hook)}</h2>
        <p class="ptitle">${esc(c.title)}</p>
        <div class="meta">${esc((c.authors || []).slice(0, 6).join(", "))}${(c.authors || []).length > 6 ? " et al." : ""} · ${esc(c.source)}${pubMonth(c) ? ` · ${esc(pubMonth(c))}` : ""} · based on ${esc(c.basis)}</div>
        ${verdict}
        ${gnote}
        ${img ? `<figure><img src="${esc(img)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.closest('figure').remove()">${c.image_caption ? `<figcaption>${esc(c.image_caption)}</figcaption>` : ""}</figure>` : ""}
        ${sec("The problem", fact(d.problem))}
        ${sec("Why it was hard", fact(d.why_hard))}
        ${sec("Key idea", fact(d.key_idea))}
        ${sec("Background", paras(d.background), "bg", "general knowledge, not from this paper")}
        ${sec("Methods used", methods)}
        ${sec("What they found", fact(d.results))}
        ${sec("Claimed vs. shown", claims)}
        ${sec("Assumptions", fact(d.assumptions))}
        ${sec("Limitations and open questions", fact(d.limitations))}
        ${sec("Why this matters to you", paras(d.why_you), "you", "opinion")}
        ${(c.seed_cites || []).length || c.by_followed_person ? sec("Connected to what you follow", `<p>${(c.seed_cites || []).length ? `Cites your seed paper${c.seed_cites.length > 1 ? "s" : ""}: ${c.seed_cites.map((t) => `<i>${esc(t)}</i>`).join("; ")}. ` : ""}${c.by_followed_person ? "By a person you follow." : ""}</p>`) : ""}
        ${c.reason || c.taste_bonus ? sec("Why you're seeing this", `<p>${esc(c.reason || "It matched your profile keywords.")}${c.taste_bonus > 0.5 ? " It also matches topics you reacted well to." : c.taste_bonus < -0.5 ? " It scored a little lower because of past 😴 reactions, but still made the cut." : ""}</p>`) : ""}
        ${sec("Pattern for your atlas", patterns)}
        ${c.quiz ? sec("Test your intuition", quizHTML(c)) : ""}
        ${sec("Jargon", gloss, "", "general definitions")}
        ${sec("If you read the paper", paras(d.where_to_look), "", "reading guide")}
        <div class="links">
          ${safeUrl(c.url) ? `<a class="btn primary" href="${esc(c.url)}" target="_blank" rel="noopener">Open paper ↗</a>` : ""}
          ${safeUrl(c.pdf) ? `<a class="btn" href="${esc(c.pdf)}" target="_blank" rel="noopener">PDF ↗</a>` : ""}
          ${c.arxiv_id ? `<a class="btn" href="https://arxiv.org/abs/${esc(c.arxiv_id)}" target="_blank" rel="noopener">arXiv ↗</a>` : ""}
        </div>
        ${actionsHTML(c).replace("Go deeper →", "Back to top ↑").replace('data-action="deep"', 'data-action="top"')}
        ${c.model ? `<p class="meta" style="margin-top:16px">Written by ${esc(c.model)} from the paper's ${esc(c.basis)}. Check numbers against the paper before citing.</p>` : ""}
      </div>`;
  }

  let sheetReturnFocus = null;
  function openSheet(id, fromHash = false) {
    const c = byId.get(id); if (!c) return;
    if (!c.deep) { if (safeUrl(c.url)) window.open(c.url, "_blank", "noopener"); return; }
    sheetReturnFocus = document.activeElement;
    const sheet = $("#sheet"); const panel = $(".sheet-panel", sheet);
    panel.innerHTML = deepHTML(c); panel.scrollTop = 0;
    sheet.classList.add("open"); sheet.setAttribute("aria-hidden", "false");
    panel.focus();
    if (store.settings.autoReadOnDeep && !isRead(id)) setRead(id, true);
    if (!fromHash) history.pushState(null, "", `#card/${id}`);
  }
  function closeSheet(fromHash = false) {
    const sheet = $("#sheet");
    if (!sheet.classList.contains("open")) return;
    sheet.classList.remove("open"); sheet.setAttribute("aria-hidden", "true");
    if (!fromHash && location.hash.startsWith("#card/")) history.back();
    if (sheetReturnFocus) sheetReturnFocus.focus({ preventScroll: true });
  }

  // ---------- routing ----------
  const views = { feed: renderFeed, atlas: renderAtlas, follow: renderFollow, saved: renderSaved, archive: renderArchive, me: renderMe };
  function navigate(name) {
    if (!views[name]) name = "feed";
    currentView = name;
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.nav === name));
    views[name]();
    $("#view").scrollTop = 0;
  }
  function route() {
    const h = location.hash.slice(1);
    if (h.startsWith("card/")) {
      if (!$("#view").innerHTML) navigate("feed");
      openSheet(h.slice(5), true);
      return;
    }
    closeSheet(true);
    navigate(h || "feed");
  }

  // ---------- events ----------
  document.addEventListener("click", (e) => {
    const nav = e.target.closest("[data-nav]");
    if (nav) { e.preventDefault(); closeSheet(true); location.hash = nav.dataset.nav; return; }
    if (e.target.closest("[data-close]")) { closeSheet(); return; }
    const a = e.target.closest("[data-action]");
    if (!a) return;
    const id = a.dataset.id; const key = a.dataset.key;
    switch (a.dataset.action) {
      case "read": setRead(id, !isRead(id)); break;
      case "save": toggleSaved(id); break;
      case "react": react(id, key); break;
      case "deep": case "open": openSheet(id); break;
      case "top": $(".sheet-panel").scrollTo({ top: 0, behavior: "smooth" }); break;
      case "quiz": answerQuiz(id, Number(a.dataset.choice)); break;
      case "afilter": archiveState.filter = key; renderArchive(); break;
      case "alane": archiveState.lane = archiveState.lane === key ? "" : key; renderArchive(); break;
      case "atlasby": atlasState.by = key; renderAtlas(); break;
      case "atlas-jump": closeSheet(true); atlasState.by = "problem"; atlasState.q = key; location.hash = "atlas"; break;
      case "seed-card": {
        const c = byId.get(id); const sid = seedFromCard(c);
        if (!sid) { toast("This card has no arXiv ID or DOI"); break; }
        if (follow.data.seeds.some((sd) => sd.id === sid)) { toast("Already a seed; manage it on the Follow tab"); break; }
        addSeed(sid, c.title).then(() => refreshCardState(id)); break;
      }
      case "seed-add": addSeed(parseIdentifier($("#seed-input")?.value)); break;
      case "seed-renew": updateFollow((d) => { d.seeds.forEach((sd) => { if (sd.id === key) sd.added = localDate(); }); }, "Seed renewed for 6 months"); break;
      case "seed-remove": updateFollow((d) => { d.seeds = d.seeds.filter((sd) => sd.id !== key); }, "Seed removed"); break;
      case "person-search": { const q = ($("#person-q")?.value || "").trim(); if (q.length > 1) searchPeople(q); break; }
      case "person-add": {
        const a = (followState.results || []).find((x) => x.id === key); if (!a) break;
        updateFollow((d) => { if (d.people.length < MAX_PEOPLE && !d.people.some((pp) => pp.openalex_id === a.id))
          d.people.push({ openalex_id: a.id, name: a.name, institution: a.institution, orcid: a.orcid, added: localDate() }); },
          `Following ${a.name}. Papers appear after the next daily run.`).then(() => { followState.results = null; renderFollow(); });
        break;
      }
      case "person-remove": updateFollow((d) => { d.people = d.people.filter((pp) => pp.openalex_id !== key); }, "Unfollowed"); break;
      case "positions": followState.allPositions = key === "all"; renderFollow(); break;
      case "request-card": {
        const title = a.dataset.title || "";
        updateFollow((d) => { if (!d.card_requests.some((r) => r.openalex_id === key)) d.card_requests.push({ openalex_id: key, title, requested: localDate() }); },
          "Card requested. It will be in your feed after the next daily run.");
        break;
      }
      case "export": exportState(); break;
      case "import": $("#import-file").click(); break;
      case "sync-on": {
        const v = ($("#gh-token")?.value || "").trim();
        if (!/^(github_pat_|ghp_)[A-Za-z0-9_]+$/.test(v)) { toast("That doesn't look like a GitHub token"); break; }
        localStorage.setItem(TOKEN_KEY, v); sync.status = "Syncing…"; renderMe(); pushFeedback(); break;
      }
      case "sync-now": sync.status = "Syncing…"; renderMe(); pushFeedback(); break;
      case "sync-off": localStorage.removeItem(TOKEN_KEY); delete store.settings.lastSync; save(); renderMe(); toast("Disconnected"); break;
    }
  });
  document.addEventListener("input", (e) => {
    if (e.target.id === "archive-q") {
      archiveState.q = e.target.value; const pos = e.target.selectionStart;
      renderArchive(); const el = $("#archive-q"); el.focus(); el.setSelectionRange(pos, pos);
    } else if (e.target.id === "atlas-q") {
      atlasState.q = e.target.value; const pos = e.target.selectionStart;
      renderAtlas(); const el = $("#atlas-q"); el.focus(); el.setSelectionRange(pos, pos);
    }
  });
  document.addEventListener("change", (e) => {
    if (e.target.id === "set-autoread") { store.settings.autoReadOnDeep = e.target.checked; save(); }
    if (e.target.id === "import-file" && e.target.files[0]) importState(e.target.files[0]);
  });

  function visibleCardId() {
    const view = $("#view");
    const slots = [...view.querySelectorAll(".slot[data-card]")];
    const mid = view.scrollTop + view.clientHeight / 2;
    const s = slots.find((el) => el.offsetTop <= mid && el.offsetTop + el.offsetHeight > mid);
    return s ? s.dataset.card : null;
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.id === "seed-input") { addSeed(parseIdentifier(e.target.value)); return; }
    if (e.key === "Enter" && e.target.id === "person-q") { const q = e.target.value.trim(); if (q.length > 1) searchPeople(q); return; }
    if (e.target.matches("input, textarea")) return;
    const sheetOpen = $("#sheet").classList.contains("open");
    if (e.key === "Escape" && sheetOpen) { closeSheet(); return; }
    if (sheetOpen || currentView !== "feed") return;
    const view = $("#view");
    if (["ArrowDown", "j", "PageDown"].includes(e.key)) { e.preventDefault(); view.scrollBy({ top: view.clientHeight, behavior: "smooth" }); }
    else if (["ArrowUp", "k", "PageUp"].includes(e.key)) { e.preventDefault(); view.scrollBy({ top: -view.clientHeight, behavior: "smooth" }); }
    else {
      const id = visibleCardId(); if (!id) return;
      if (e.key === "Enter") openSheet(id);
      else if (e.key === "r") setRead(id, !isRead(id));
      else if (e.key === "s") toggleSaved(id);
    }
  });
  window.addEventListener("hashchange", route);

  function exportState() {
    // Include card titles next to reactions so the file is useful for tuning profile.toml later.
    const out = { ...store, exported: new Date().toISOString(),
      feedback: Object.entries(store.reactions).map(([id, r]) => ({ id, reaction: r, title: byId.get(id)?.title, lane: byId.get(id)?.lane })) };
    const blob = new Blob([JSON.stringify(out, null, 1)], { type: "application/json" });
    const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: `papershorts-history-${localDate()}.json` });
    a.click(); URL.revokeObjectURL(a.href);
  }
  async function importState(file) {
    try {
      const s = JSON.parse(await file.text());
      for (const k of ["read", "saved", "reactions", "quiz", "readDays"]) store[k] = { ...(store[k] || {}), ...(s[k] || {}) };
      save(); toast("History imported"); navigate(currentView); renderProgress();
    } catch { toast("That file couldn't be read"); }
  }

  // ---------- boot ----------
  loadCards().then(() => { renderProgress(); route(); if (!isDemo) loadFollow().then(() => { if (currentView === "feed") cards.forEach((c) => refreshCardState(c.id)); }); });
})();
