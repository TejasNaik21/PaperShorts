"""Daily PaperShorts pipeline.

    python pipeline/run.py                # fetch, pick today's cards, write them to site/data
    python pipeline/run.py --dry-run      # fetch and show what would be picked; writes nothing
    python pipeline/run.py --date 2025-01-31

Steps:
1. Fetch all sources in profile.toml and merge duplicates.
2. Score each paper against the keyword lanes, plus a bonus for curated sources.
3. If an LLM is configured, rerank the top candidates for relevance and substance.
4. Pick up to cards_per_day papers, one per lane when possible.
5. For each pick, fetch arXiv full text and write a card (short story + deep dive).
6. Append the cards to site/data/cards-YYYY-MM.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import tomllib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import llm  # noqa: E402
import follow as follow_mod  # noqa: E402
import grounding  # noqa: E402
import prompts  # noqa: E402
import taste as taste_mod  # noqa: E402
from figures import choose_figure  # noqa: E402
from fulltext import arxiv_fulltext  # noqa: E402
from sources import dedupe, fetch_source, find_arxiv_by_title, find_arxiv_via_openalex  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"
STATE = ROOT / "state"
FEEDBACK = ROOT / "feedback"
RERANK_POOL = 24
REQUESTED_LANE = ("requested", "You asked for this")
PEOPLE_BONUS = 4.0


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------- profile and state ----------

def load_profile(path: Path = ROOT / "profile.toml") -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def load_json(path: Path, default):
    if path.exists():
        return json.loads(path.read_text())
    return default


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1))
    tmp.replace(path)


def load_all_cards() -> list[dict]:
    index = load_json(DATA / "index.json", {"months": []})
    cards = []
    for month in index.get("months", []):
        cards.extend(load_json(DATA / f"cards-{month}.json", []))
    return cards


def write_cards(new_cards: list[dict]) -> None:
    index = load_json(DATA / "index.json", {"months": []})
    months = set(index.get("months", []))
    for card in new_cards:
        month = card["date"][:7]
        path = DATA / f"cards-{month}.json"
        existing = load_json(path, [])
        existing = [c for c in existing if c["id"] != card["id"]] + [card]
        save_json(path, existing)
        months.add(month)
    index["months"] = sorted(months)
    index["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_json(DATA / "index.json", index)


# ---------- scoring ----------

def keyword_scores(paper: dict, profile: dict) -> dict[str, float]:
    title = paper["title"].lower()
    body = (paper["title"] + " " + paper["abstract"]).lower()
    scores = {}
    for lane, cfg in profile["lanes"].items():
        s = 0.0
        for kw, weight in cfg.get("keywords", {}).items():
            kw = kw.lower()
            if kw in body:
                s += weight * (2 if kw in title else 1)
        scores[lane] = s
    return scores


def is_excluded(paper: dict, profile: dict) -> bool:
    text = (paper["title"] + " " + paper["abstract"][:300]).lower()
    return any(x.lower() in text for x in profile.get("exclude", []))


def is_recent(paper: dict, today: date, lookback_days: int) -> bool:
    if paper.get("seed_cites"):
        return True  # already limited to the citing-paper lookback window
    if not paper["published"]:
        return True  # some journal feeds omit dates; the used-id list prevents repeats
    try:
        published = datetime.fromisoformat(paper["published"]).date()
    except ValueError:
        return True
    return today - timedelta(days=lookback_days) <= published <= today + timedelta(days=1)


def prescore(papers: list[dict], profile: dict, taste: dict | None = None,
             seed_terms: dict | None = None, people: set | None = None) -> list[dict]:
    settings = profile["settings"]
    out = []
    for p in papers:
        lanes = keyword_scores(p, profile)
        best_lane = max(lanes, key=lanes.get)
        learned = taste_mod.bonus(p, taste or {}) + taste_mod.bonus(p, {"terms": seed_terms or {}})
        learned = max(-taste_mod.MAX_BONUS, min(taste_mod.MAX_BONUS * 1.5, learned))
        special = 0.0
        if p.get("seed_cites"):
            special += follow_mod.SEED_CITE_BONUS * p.get("seed_weight", 1.0)
            best_lane = "research" if "research" in lanes else best_lane
        if people and p["id"] in people:
            special += PEOPLE_BONUS
            p = dict(p, by_followed_person=True)
        if lanes[best_lane] + min(learned, 0) + special < settings.get("min_score", 3.0):
            continue
        p = dict(p)
        p["lane_scores"] = lanes
        p["lane"] = best_lane
        p["taste_bonus"] = learned
        p["prescore"] = (lanes[best_lane] + settings.get("quality_weight", 2.0) * p["quality"] * 3
                         + learned + special)
        out.append(p)
    return sorted(out, key=lambda p: -p["prescore"])


def rerank(cands: list[dict], profile: dict, cache: dict, taste: dict | None = None,
           seeds: list[dict] | None = None) -> None:
    """Add LLM ratings in place. Uses a cache so the same paper is never rated twice."""
    todo = [c for c in cands if c["id"] not in cache]
    if todo and llm.available():
        lines = []
        for c in todo:
            lines.append(
                json.dumps({
                    "id": c["id"], "title": c["title"], "source": c["source"],
                    "abstract": c["abstract"][:1100],
                    **({"cites_reader_seed_papers": c["seed_cites"]} if c.get("seed_cites") else {}),
                    **({"by_person_reader_follows": True} if c.get("by_followed_person") else {}),
                }, ensure_ascii=False)
            )
        try:
            out = llm.complete_json(
                prompts.RERANK_SYSTEM,
                prompts.RERANK_PROMPT.format(about=profile["settings"].get("about", ""),
                                             taste=taste_mod.notes_for_prompt(taste or {}),
                                             seeds="\n".join(f"- {sd['title']} ({sd.get('year') or ''})" for sd in seeds or [])
                                             or "(none yet)",
                                             candidates="\n".join(lines)),
                temperature=0.2,
            )
            for r in out.get("ratings", []):
                if r.get("id"):
                    r["rated"] = date.today().isoformat()
                    cache[r["id"]] = r
        except llm.LLMError as err:
            log(f"rerank failed, using keyword scores only: {err}")
    lanes = set(profile["lanes"])
    for c in cands:
        r = cache.get(c["id"])
        if not r:
            c["final"] = c["prescore"]
            continue
        c["rating"] = r
        if r.get("lane") in lanes:
            c["lane"] = r["lane"]
        llm_score = 0.5 * r.get("relevance", 0) + 0.35 * r.get("substance", 0) + 0.15 * r.get("story", 0)
        # LLM judgement dominates; keyword/source score breaks ties and carries the editorial bonus
        c["final"] = llm_score * 2 + c["prescore"] * 0.3


def pick(cands: list[dict], profile: dict, n: int) -> list[dict]:
    order = profile["settings"].get("lane_order", list(profile["lanes"]))
    ranked = sorted(cands, key=lambda c: -c.get("final", c["prescore"]))
    picks: list[dict] = []
    min_score = profile["settings"].get("min_score", 3.0)
    for lane in order:  # first pass: best paper in each lane
        best = next((c for c in ranked if c["lane"] == lane and c not in picks), None)
        if best is None:
            # A paper can fit several lanes (e.g. "non-Markovian trapped-ion memory"). If this lane
            # has no paper of its own, borrow one that also scores well for it, unless the LLM chose its lane.
            best = next((c for c in ranked if c not in picks and "rating" not in c
                         and c.get("lane_scores", {}).get(lane, 0) >= min_score), None)
            if best:
                best["lane"] = lane
        if best and len(picks) < n:
            picks.append(best)
    for c in ranked:  # fill remaining slots with the best leftovers
        if len(picks) >= n:
            break
        if c not in picks:
            picks.append(c)
    return picks


# ---------- cards ----------

def published_month(paper: dict) -> str:
    """YYYY-MM of publication: the feed date if known, else derived from a new-style arXiv ID (YYMM.NNNNN)."""
    if paper.get("published"):
        return paper["published"][:7]
    aid = paper.get("arxiv_id", "")
    if len(aid) >= 4 and aid[:4].isdigit() and "." in aid:
        return f"20{aid[:2]}-{aid[2:4]}"
    return ""


def card_id(paper: dict) -> str:
    return hashlib.sha1(paper["id"].encode()).hexdigest()[:12]


def atlas_vocab(cards: list[dict]) -> tuple[list[str], list[str]]:
    problems, methods = {}, {}
    for c in cards:
        for pat in c.get("patterns", []):
            problems[pat.get("problem", "")] = problems.get(pat.get("problem", ""), 0) + 1
            methods[pat.get("method", "")] = methods.get(pat.get("method", ""), 0) + 1
    clean = lambda d: [k for k, _ in sorted(d.items(), key=lambda kv: -kv[1]) if k][:80]  # noqa: E731
    return clean(problems), clean(methods)


def base_card(paper: dict, lane: str, profile: dict, today: date) -> dict:
    arxiv_id = paper.get("arxiv_id", "")
    return {
        "id": card_id(paper),
        "paper_id": paper["id"],
        "date": today.isoformat(),
        "lane": lane,
        "lane_label": REQUESTED_LANE[1] if lane == REQUESTED_LANE[0] else profile["lanes"][lane].get("label", lane),
        "title": paper["title"],
        "authors": paper["authors"],
        "source": paper["source"],
        "editorial": paper.get("editorial", ""),
        "url": paper["url"],
        "pdf": f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else "",
        "arxiv_id": arxiv_id,
        "doi": paper.get("doi", ""),
        "image": paper.get("image", ""),
        "feed_image": paper.get("image", ""),
        "image_caption": "",
        "abstract": paper["abstract"],
        "published": published_month(paper),
        "status": paper.get("status", ""),
        "basis": "abstract only",
        "model": "",
        "reason": (paper.get("rating") or {}).get("reason", ""),
        "taste_bonus": round(paper.get("taste_bonus", 0.0), 2),
        "seed_cites": paper.get("seed_cites", []),
        "by_followed_person": bool(paper.get("by_followed_person")),
        **({"request_id": paper["request_id"]} if paper.get("request_id") else {}),
    }


def fallback_card(card: dict) -> dict:
    """Card without generated text: the story is the abstract, verbatim (the authors' own words)."""
    card.update({
        "hook": card["title"],
        "teaser": "",
        "story": card["abstract"],
        "story_is_abstract": True,
        "emoji": "📄",
        "deep": None,
        "patterns": [],
        "tags": [],
        "quiz": None,
        "verdict": None,
    })
    return card


def apply_figure(card: dict, figures: list[dict]) -> None:
    """Set the cover: setup/schematic for experiments, a pictorial diagram for theory. If the paper has
    none, keep the journal's own feed image (APS key images are editor-chosen), else no image, and
    the app draws generated art."""
    pick = choose_figure(card["title"], card.get("abstract", ""), figures)
    log(f"  cover: {len(figures)} figures, chose {pick['index']} by {pick['method']}"
        + (f" ({pick['paper_kind']}: {pick['figure_kind']})" if pick["paper_kind"] else ""))
    card["figure_checked"] = True
    card["paper_kind"] = pick["paper_kind"]
    if pick["index"] >= 0:
        fig = figures[pick["index"]]
        card["image"], card["image_caption"] = fig["src"], fig["caption"]
        card["figure_kind"] = pick["figure_kind"]
    elif card.get("feed_image"):
        card["image"], card["image_caption"], card["figure_kind"] = card["feed_image"], "", "journal image"
    else:
        card["image"], card["image_caption"], card["figure_kind"] = "", "", ""


def get_fulltext(paper: dict) -> dict:
    """Find the paper's arXiv version (directly, via OpenAlex, or by exact title) and fetch its text."""
    arxiv_id = paper.get("arxiv_id", "")
    if not arxiv_id and paper.get("doi"):
        arxiv_id = find_arxiv_via_openalex(paper["doi"])
    if not arxiv_id:
        arxiv_id = find_arxiv_by_title(paper["title"])
    full = arxiv_fulltext(arxiv_id) if arxiv_id else {"text": "", "figures": [], "basis": ""}
    full["arxiv_id"] = arxiv_id
    return full


def _valid_quiz(quiz) -> dict | None:
    if (isinstance(quiz, dict) and isinstance(quiz.get("options"), list) and len(quiz["options"]) >= 2
            and isinstance(quiz.get("answer"), int) and 0 <= quiz["answer"] < len(quiz["options"])
            and quiz.get("question")):
        return quiz
    return None


def build_card(paper: dict, profile: dict, today: date, existing: list[dict], full: dict | None = None) -> dict:
    card = base_card(paper, paper["lane"], profile, today)
    if not llm.available():
        return fallback_card(card)

    if full is None:
        full = get_fulltext(paper)
    if full.get("arxiv_id") and not card["arxiv_id"]:
        card["arxiv_id"] = full["arxiv_id"]
        card["pdf"] = f"https://arxiv.org/pdf/{full['arxiv_id']}"
    has_full = bool(full.get("text"))
    source_text = full["text"] if has_full else paper["abstract"]
    basis = "full text" if has_full else "abstract only"
    figures = full.get("figures", [])

    problems, methods = atlas_vocab(existing)
    base_prompt = prompts.CARD_PROMPT.format(
        about=profile["settings"].get("about", ""),
        title=paper["title"],
        authors=", ".join(paper["authors"][:8]) or "unknown",
        source=paper["source"] + (f" ({paper['editorial']})" if paper.get("editorial") else ""),
        url=paper["url"],
        basis=basis,
        figures="\n".join(f"{i}: {f['caption'][:250]}" for i, f in enumerate(figures)) or "none",
        problem_vocab=", ".join(problems) or "(empty, you are starting it)",
        method_vocab=", ".join(methods) or "(empty, you are starting it)",
        text=source_text if has_full else "ABSTRACT ONLY:\n" + source_text,
    ) + ("" if has_full else prompts.CARD_SHORT_PROMPT_NOTE)

    prompt, clean, report, out = base_prompt, None, None, None
    for attempt in range(2):  # one retry, told exactly which quotes failed
        try:
            out = llm.complete_json(prompts.CARD_SYSTEM, prompt, temperature=0.3)
        except llm.LLMError as err:
            log(f"card generation failed for {paper['title'][:60]}: {err}")
            return fallback_card(card)
        clean, report = grounding.verify_card(out, source_text, paper["title"])
        ok = grounding.passes(clean) if has_full else grounding.passes_short(clean)
        log(f"  grounding (attempt {attempt + 1}): {report.quotes_verified}/{report.quotes_total} quotes verified, "
            f"removed {len(report.removed)} parts, {report.numbers_removed} sentences with unknown numbers")
        if ok:
            break
        bad = "\n".join(f"- {q}" for q in report.unverified_quotes[:12]) or "- (too few supported parts)"
        prompt = base_prompt + prompts.CARD_RETRY_NOTE.format(bad=bad)
    else:
        log(f"  not enough verifiable content; showing the abstract instead: {paper['title'][:60]}")
        apply_figure(card, figures)
        return fallback_card(card)

    apply_figure(card, figures)
    deep = clean["deep"] if has_full else None
    quiz = _valid_quiz(out.get("quiz")) if has_full and deep and deep.get("methods") else None
    card.update({
        "hook": clean["hook"],
        "teaser": clean["teaser"],
        "hook_quotes": clean["hook_quotes"],
        "story": clean["story"],
        "emoji": out.get("emoji", "📄"),
        "deep": deep,
        "patterns": [p for p in out.get("patterns", []) if isinstance(p, dict) and p.get("problem") and p.get("method")],
        "tags": [t for t in out.get("tags", []) if isinstance(t, str)][:6],
        "quiz": quiz,
        "verdict": out.get("verdict") if has_full else None,
        "grounding": report.as_dict(),
        "basis": basis,
        "model": llm.model_name(),
    })
    return card


def _guess_status(card: dict) -> str:
    """For cards written before status existed: journal feeds are peer-reviewed; arXiv items are
    preprints unless arXiv listed a journal DOI for them."""
    if "arxiv" not in card.get("source", "").lower():
        return "peer-reviewed"
    return "peer-reviewed" if card.get("doi") else "preprint"


def _paper_from_card(old: dict, profile: dict) -> dict:
    feed_image = old.get("feed_image")
    if feed_image is None:  # cards written before feed_image existed
        img = old.get("image", "")
        feed_image = "" if "arxiv.org/html" in img else img
    return {
        "id": old["paper_id"], "title": old["title"], "abstract": old.get("abstract", ""),
        "url": old["url"], "authors": old.get("authors", []), "source": old["source"],
        "editorial": old.get("editorial", ""), "image": feed_image,
        "doi": old.get("doi", ""), "arxiv_id": old.get("arxiv_id", ""), "published": "",
        "status": old.get("status") or _guess_status(old),
        "lane": old["lane"] if old["lane"] in profile["lanes"] or old["lane"] == REQUESTED_LANE[0] else next(iter(profile["lanes"])),
        "seed_cites": old.get("seed_cites", []), "by_followed_person": old.get("by_followed_person", False),
        **({"request_id": old["request_id"]} if old.get("request_id") else {}),
    }


def refresh_recent(existing: list[dict], profile: dict, today: date, days: int = 3, limit: int = 3) -> list[dict]:
    """Repair recent cards, keeping their date and lane so the feed doesn't shuffle:
    - cards without quote checking (older format, LLM outages, rate limits) are rewritten, at most
      twice per card;
    - cards from before the figure rules get their cover re-chosen and a publication month."""
    cutoff = (today - timedelta(days=days)).isoformat()
    recent = [c for c in existing if c["date"] >= cutoff]
    updated = []
    if llm.available():
        todo = [c for c in recent if "grounding" not in c and c.get("rewrites", 0) < 2][:limit]
        for old in todo:
            others = [c for c in existing if c["id"] != old["id"]]  # don't let it copy its own old patterns
            card = build_card(_paper_from_card(old, profile), profile, date.fromisoformat(old["date"]), others)
            card["published"] = old.get("published") or card["published"] or old["date"][:7]
            card["rewrites"] = old.get("rewrites", 0) + 1
            updated.append(card)
            log(f"rewrote card with quote checking ({'ok' if 'grounding' in card else 'abstract shown'}): {old['title'][:60]}")
            time.sleep(6)
    done = {c["id"] for c in updated}
    for old in recent:
        if old["id"] in done or old.get("figure_checked"):
            continue
        card = dict(old)
        paper = _paper_from_card(old, profile)
        card["feed_image"] = paper["image"]
        card["published"] = old.get("published") or published_month(paper) or old["date"][:7]
        figures = arxiv_fulltext(card["arxiv_id"])["figures"] if card.get("arxiv_id") else []
        apply_figure(card, figures)
        updated.append(card)
        log(f"re-chose cover ({card.get('figure_kind') or 'generated art'}): {old['title'][:60]}")
    return updated


def refresh_taste(cards: list[dict], profile: dict, today: date) -> dict:
    previous = load_json(DATA / "taste.json", {})
    taste = taste_mod.update(cards, profile, FEEDBACK, previous, today)
    save_json(DATA / "taste.json", taste)
    log(f"taste: {len(taste['terms'])} learned terms from {taste['stats']['feedback_cards']} cards with feedback"
        + ("; note updated" if taste.get("notes_updated") == today.isoformat() else ""))
    return taste


def refresh_follow(existing: list[dict], profile: dict, today: date) -> dict:
    """Resolve new seeds, fetch followed people's recent papers and write requested cards.
    Returns {"seeds": active seeds, "seed_terms": {...}, "people": set of paper ids}."""
    follow = follow_mod.load_follow(FEEDBACK / "follow.json")
    cache = follow_mod.resolve_seeds(follow["seeds"], load_json(STATE / "seeds.json", {}), log)
    save_json(STATE / "seeds.json", cache)
    seeds = follow_mod.active_seeds(follow, cache, today)
    people_data = follow_mod.people_papers(follow, today, log) if follow["people"] else {"people": []}
    save_json(DATA / "people.json", people_data)

    new_cards = []
    for req in follow_mod.pending_requests(follow, existing):
        paper = follow_mod.request_paper(req)
        if not paper:
            log(f"card request not found: {req.get('title', req['openalex_id'])[:60]}")
            continue
        paper["lane"] = REQUESTED_LANE[0]
        card = build_card(paper, profile, today, existing + new_cards)
        new_cards.append(card)
        log(f"wrote requested card: {paper['title'][:60]}")
        time.sleep(6)
    if new_cards:
        write_cards(new_cards)
    return {"seeds": seeds, "seed_terms": follow_mod.seed_terms(seeds),
            "people": follow_mod.people_ids(people_data), "added": new_cards}


# ---------- main ----------

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="show picks without writing anything")
    ap.add_argument("--date", help="feed date to assign (YYYY-MM-DD); default today (UTC)")
    ap.add_argument("--force", action="store_true", help="add cards even if this date already has its quota")
    args = ap.parse_args(argv)

    profile = load_profile()
    settings = profile["settings"]
    today = date.fromisoformat(args.date) if args.date else datetime.now(timezone.utc).date()
    n = int(settings.get("cards_per_day", 3))

    existing = load_all_cards()
    if not args.dry_run:
        fixed = refresh_recent(existing, profile, today)
        if fixed:
            write_cards(fixed)
            existing = load_all_cards()
        taste = refresh_taste(existing, profile, today)
        try:
            fol = refresh_follow(existing, profile, today)
        except Exception as err:  # following is a bonus; never block the daily cards
            log(f"follow stage failed: {err}")
            fol = {"seeds": [], "seed_terms": {}, "people": set(), "added": []}
        existing = existing + fol["added"]
    else:
        taste = load_json(DATA / "taste.json", {})
        fol = {"seeds": [], "seed_terms": {}, "people": set(), "added": []}
    already_today = [c for c in existing if c["date"] == today.isoformat() and c["lane"] != REQUESTED_LANE[0]]
    if len(already_today) >= n and not args.force and not args.dry_run:
        log(f"{today} already has {len(already_today)} cards; nothing to do (use --force to add more)")
        return 0
    n -= 0 if args.force else len(already_today)

    papers = []
    for src in profile["sources"]:
        try:
            got = fetch_source(src)
            log(f"{src['name']}: {len(got)} items")
            papers.extend(got)
        except Exception as err:
            log(f"{src['name']}: FAILED ({err})")
        if src.get("kind") == "arxiv":
            time.sleep(3)  # arXiv asks for at most one request every 3 seconds
    if fol["seeds"]:
        papers.extend(follow_mod.citing_candidates(fol["seeds"], today, log))
    papers = dedupe(papers)

    used = {c["paper_id"] for c in existing}
    papers = [
        p for p in papers
        if p["id"] not in used and not is_excluded(p, profile)
        and is_recent(p, today, int(settings.get("lookback_days", 4)))
    ]
    cands = prescore(papers, profile, taste, fol["seed_terms"], fol["people"])[:RERANK_POOL]
    log(f"{len(papers)} new papers, {len(cands)} candidates after keyword scoring")
    if not cands:
        return 0

    cache_path = STATE / "ratings.json"
    cache = load_json(cache_path, {})
    cutoff = (today - timedelta(days=21)).isoformat()
    cache = {k: v for k, v in cache.items() if v.get("rated", "9999") >= cutoff}
    rerank(cands, profile, cache, taste, fol["seeds"])
    picks = pick(cands, profile, n)

    for c in picks:
        r = c.get("rating", {})
        log(f"  [{c['lane']:8}] {c.get('final', c['prescore']):5.1f}  {c['title'][:90]}  ({c['source']})"
            + (f"\n             {r.get('reason')}" if r.get("reason") else ""))
    if args.dry_run:
        return 0

    save_json(cache_path, cache)
    new_cards = []
    ranked = sorted(cands, key=lambda c: -c.get("final", c["prescore"]))
    tried = {c["id"] for c in picks}
    for c in picks:
        full = get_fulltext(c) if llm.available() else None
        if full is not None and not full["text"]:
            # Cards are written only from full text when possible: swap in the next-best paper in
            # the same lane that has a readable full text (up to 3 tries).
            for alt in [x for x in ranked if x["lane"] == c["lane"] and x["id"] not in tried][:3]:
                tried.add(alt["id"])
                alt_full = get_fulltext(alt)
                if alt_full["text"]:
                    log(f"  no full text for '{c['title'][:50]}', using '{alt['title'][:50]}' instead")
                    c, full = alt, alt_full
                    break
        new_cards.append(build_card(c, profile, today, existing + new_cards, full))
        if llm.available():
            time.sleep(6)  # stay well inside free-tier requests-per-minute limits
    write_cards(new_cards)
    log(f"wrote {len(new_cards)} cards for {today}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
