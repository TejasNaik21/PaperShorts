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
import prompts  # noqa: E402
from fulltext import arxiv_fulltext  # noqa: E402
from sources import dedupe, fetch_source, find_arxiv_by_title  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"
STATE = ROOT / "state"
RERANK_POOL = 24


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
    if not paper["published"]:
        return True  # some journal feeds omit dates; the used-id list prevents repeats
    try:
        published = datetime.fromisoformat(paper["published"]).date()
    except ValueError:
        return True
    return today - timedelta(days=lookback_days) <= published <= today + timedelta(days=1)


def prescore(papers: list[dict], profile: dict) -> list[dict]:
    settings = profile["settings"]
    out = []
    for p in papers:
        lanes = keyword_scores(p, profile)
        best_lane = max(lanes, key=lanes.get)
        if lanes[best_lane] < settings.get("min_score", 3.0):
            continue
        p = dict(p)
        p["lane_scores"] = lanes
        p["lane"] = best_lane
        p["prescore"] = lanes[best_lane] + settings.get("quality_weight", 2.0) * p["quality"] * 3
        out.append(p)
    return sorted(out, key=lambda p: -p["prescore"])


def rerank(cands: list[dict], profile: dict, cache: dict) -> None:
    """Add LLM ratings in place. Uses a cache so the same paper is never rated twice."""
    todo = [c for c in cands if c["id"] not in cache]
    if todo and llm.available():
        lines = []
        for c in todo:
            lines.append(
                json.dumps({
                    "id": c["id"], "title": c["title"], "source": c["source"],
                    "abstract": c["abstract"][:1100],
                }, ensure_ascii=False)
            )
        try:
            out = llm.complete_json(
                prompts.RERANK_SYSTEM,
                prompts.RERANK_PROMPT.format(about=profile["settings"].get("about", ""), candidates="\n".join(lines)),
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
        "lane_label": profile["lanes"][lane].get("label", lane),
        "title": paper["title"],
        "authors": paper["authors"],
        "source": paper["source"],
        "editorial": paper.get("editorial", ""),
        "url": paper["url"],
        "pdf": f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else "",
        "arxiv_id": arxiv_id,
        "doi": paper.get("doi", ""),
        "image": paper.get("image", ""),
        "image_caption": "",
        "abstract": paper["abstract"],
        "basis": "abstract only",
        "model": "",
        "reason": (paper.get("rating") or {}).get("reason", ""),
    }


def fallback_card(card: dict) -> dict:
    """Card without an LLM: the abstract becomes the story; no deep dive."""
    card.update({
        "hook": card["title"],
        "teaser": "",
        "story": card["abstract"],
        "emoji": "📄",
        "deep": None,
        "patterns": [],
        "tags": [],
        "quiz": None,
        "verdict": None,
    })
    return card


def build_card(paper: dict, profile: dict, today: date, existing: list[dict]) -> dict:
    card = base_card(paper, paper["lane"], profile, today)
    if not llm.available():
        return fallback_card(card)

    if not card["arxiv_id"]:
        found = find_arxiv_by_title(paper["title"])
        if found:
            card["arxiv_id"] = found
            card["pdf"] = f"https://arxiv.org/pdf/{found}"
    full = arxiv_fulltext(card["arxiv_id"]) if card["arxiv_id"] else {"text": "", "figures": [], "basis": ""}
    text = full["text"] or f"ABSTRACT ONLY (full text unavailable):\n{paper['abstract']}"
    basis = full["basis"] or "abstract only"
    figures = full["figures"]

    problems, methods = atlas_vocab(existing)
    prompt = prompts.CARD_PROMPT.format(
        about=profile["settings"].get("about", ""),
        title=paper["title"],
        authors=", ".join(paper["authors"][:8]) or "unknown",
        source=paper["source"] + (f" ({paper['editorial']})" if paper.get("editorial") else ""),
        url=paper["url"],
        basis=basis,
        figures="\n".join(f"{i}: {f['caption'][:250]}" for i, f in enumerate(figures)) or "none",
        problem_vocab=", ".join(problems) or "(empty, you are starting it)",
        method_vocab=", ".join(methods) or "(empty, you are starting it)",
        text=text,
    )
    try:
        out = llm.complete_json(prompts.CARD_SYSTEM, prompt, temperature=0.5)
    except llm.LLMError as err:
        log(f"card generation failed for {paper['title'][:60]}: {err}")
        return fallback_card(card)

    best = out.get("best_figure", -1)
    if isinstance(best, int) and 0 <= best < len(figures):
        card["image"] = figures[best]["src"]
        card["image_caption"] = figures[best]["caption"]
    elif figures and not card["image"]:
        card["image"] = figures[0]["src"]
        card["image_caption"] = figures[0]["caption"]

    quiz = out.get("quiz")
    if not (isinstance(quiz, dict) and isinstance(quiz.get("options"), list) and len(quiz["options"]) >= 2
            and isinstance(quiz.get("answer"), int) and 0 <= quiz["answer"] < len(quiz["options"])):
        quiz = None

    card.update({
        "hook": out.get("hook") or paper["title"],
        "teaser": out.get("teaser", ""),
        "story": out.get("story") or paper["abstract"],
        "emoji": out.get("emoji", "📄"),
        "deep": out.get("deep"),
        "patterns": [p for p in out.get("patterns", []) if isinstance(p, dict) and p.get("problem") and p.get("method")],
        "tags": [t for t in out.get("tags", []) if isinstance(t, str)][:6],
        "quiz": quiz,
        "verdict": out.get("verdict"),
        "basis": basis,
        "model": llm.model_name(),
    })
    return card


def retry_fallbacks(existing: list[dict], profile: dict, today: date, days: int = 3, limit: int = 3) -> list[dict]:
    """Rewrite recent abstract-only cards (from LLM outages or rate limits) now that the LLM may work.
    Keeps the card's original date and lane so the feed doesn't shuffle."""
    if not llm.available():
        return []
    cutoff = (today - timedelta(days=days)).isoformat()
    todo = [c for c in existing if c.get("deep") is None and c["date"] >= cutoff][:limit]
    fixed = []
    for old in todo:
        paper = {
            "id": old["paper_id"], "title": old["title"], "abstract": old.get("abstract", ""),
            "url": old["url"], "authors": old.get("authors", []), "source": old["source"],
            "editorial": old.get("editorial", ""), "image": old.get("image", ""),
            "doi": old.get("doi", ""), "arxiv_id": old.get("arxiv_id", ""),
            "lane": old["lane"] if old["lane"] in profile["lanes"] else next(iter(profile["lanes"])),
        }
        card = build_card(paper, profile, date.fromisoformat(old["date"]), existing)
        if card.get("deep"):
            fixed.append(card)
            log(f"rewrote abstract-only card: {old['title'][:70]}")
        time.sleep(6)
    return fixed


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
        fixed = retry_fallbacks(existing, profile, today)
        if fixed:
            write_cards(fixed)
            existing = load_all_cards()
    already_today = [c for c in existing if c["date"] == today.isoformat()]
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
    papers = dedupe(papers)

    used = {c["paper_id"] for c in existing}
    papers = [
        p for p in papers
        if p["id"] not in used and not is_excluded(p, profile)
        and is_recent(p, today, int(settings.get("lookback_days", 4)))
    ]
    cands = prescore(papers, profile)[:RERANK_POOL]
    log(f"{len(papers)} new papers, {len(cands)} candidates after keyword scoring")
    if not cands:
        return 0

    cache_path = STATE / "ratings.json"
    cache = load_json(cache_path, {})
    cutoff = (today - timedelta(days=21)).isoformat()
    cache = {k: v for k, v in cache.items() if v.get("rated", "9999") >= cutoff}
    rerank(cands, profile, cache)
    picks = pick(cands, profile, n)

    for c in picks:
        r = c.get("rating", {})
        log(f"  [{c['lane']:8}] {c.get('final', c['prescore']):5.1f}  {c['title'][:90]}  ({c['source']})"
            + (f"\n             {r.get('reason')}" if r.get("reason") else ""))
    if args.dry_run:
        return 0

    save_json(cache_path, cache)
    new_cards = []
    for c in picks:
        new_cards.append(build_card(c, profile, today, existing + new_cards))
        if llm.available():
            time.sleep(6)  # stay well inside free-tier requests-per-minute limits
    write_cards(new_cards)
    log(f"wrote {len(new_cards)} cards for {today}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
