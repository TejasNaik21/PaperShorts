"""Seed papers, followed people and card requests.

The web app writes feedback/follow.json:
  {"seeds":  [{"id": "arxiv:2401.01234" | "doi:10.1063/...", "input": "...", "added": "YYYY-MM-DD", "title": "..."}],
   "people": [{"openalex_id": "A123...", "name": "...", "institution": "...", "added": "YYYY-MM-DD"}],
   "card_requests": [{"openalex_id": "W123...", "title": "...", "requested": "YYYY-MM-DD"}]}

The pipeline only reads that file (so it never conflicts with the app) and writes:
  state/seeds.json        resolved seed metadata (cache)
  site/data/people.json   recent papers by followed people, shown on the Follow tab

Seeds: a seed counts fully when added and fades linearly to zero over SEED_LIFE_DAYS unless you
renew or remove it in the app. New papers that cite a seed join the candidate pool with a strong
boost; the seed's keywords also boost matching papers.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import openalex

SEED_LIFE_DAYS = 180
CITING_LOOKBACK_DAYS = 45   # OpenAlex indexes new papers with a delay of days to weeks
SEED_CITE_BONUS = 8.0
SEED_TERM_WEIGHT = 1.5
PEOPLE_LOOKBACK_DAYS = 120
PEOPLE_MAX = 5
MAX_REQUESTS_PER_RUN = 2


def load_follow(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        data = {}
    return {"seeds": data.get("seeds") or [], "people": (data.get("people") or [])[:PEOPLE_MAX],
            "card_requests": data.get("card_requests") or []}


def seed_weight(seed: dict, today: date) -> float:
    try:
        age = (today - date.fromisoformat(seed.get("added", ""))).days
    except ValueError:
        age = 0
    return max(0.0, 1.0 - max(age, 0) / SEED_LIFE_DAYS)


def resolve_seeds(seeds: list[dict], cache: dict, log=print) -> dict:
    """Fill the cache with OpenAlex metadata for new seeds. Returns the updated cache."""
    for s in seeds:
        sid = s.get("id", "")
        if not sid or sid in cache:
            continue
        w = openalex.work(sid)
        if not w:
            log(f"seed not found in OpenAlex (will retry tomorrow): {sid}")
            continue
        cache[sid] = {
            "openalex_id": openalex.short_id(w.get("id", "")),
            "title": w.get("title") or "",
            "year": w.get("publication_year"),
            "keywords": openalex.keywords(w),
            "authors": [(a.get("author") or {}).get("display_name", "") for a in (w.get("authorships") or [])][:6],
        }
        log(f"seed resolved: {cache[sid]['title'][:70]} ({cache[sid]['year']})")
    return cache


def active_seeds(follow: dict, cache: dict, today: date) -> list[dict]:
    out = []
    for s in follow["seeds"]:
        meta = cache.get(s.get("id", ""))
        w = seed_weight(s, today)
        if meta and w > 0:
            out.append({**meta, "id": s["id"], "weight": w})
    return out


def seed_terms(seeds: list[dict]) -> dict[str, float]:
    terms: dict[str, float] = {}
    for s in seeds:
        for k in s.get("keywords", []):
            terms[k] = max(terms.get(k, 0.0), round(SEED_TERM_WEIGHT * s["weight"], 2))
    return terms


def citing_candidates(seeds: list[dict], today: date, log=print) -> list[dict]:
    """New papers citing any active seed, as pipeline Paper dicts with seed_cites/seed_weight set."""
    by_oa = {s["openalex_id"]: s for s in seeds if s.get("openalex_id")}
    if not by_oa:
        return []
    since = (today - timedelta(days=CITING_LOOKBACK_DAYS)).isoformat()
    try:
        works = openalex.citing_works(list(by_oa), since)
    except Exception as err:
        log(f"citing-paper lookup failed: {err}")
        return []
    papers = []
    for w in works:
        refs = {openalex.short_id(r) for r in (w.get("referenced_works") or [])}
        cited = [by_oa[i] for i in by_oa if i in refs]
        if not cited:
            continue
        p = openalex.to_paper(w, quality=0.5)
        if not p["abstract"] or not p["title"]:
            continue
        p["seed_cites"] = [c["title"] for c in cited]
        p["seed_weight"] = max(c["weight"] for c in cited)
        papers.append(p)
    log(f"seed papers: {len(papers)} recent papers cite your {len(by_oa)} active seeds")
    return papers


def people_papers(follow: dict, today: date, log=print) -> dict:
    """Recent works of followed people, for the Follow tab."""
    since = (today - timedelta(days=PEOPLE_LOOKBACK_DAYS)).isoformat()
    people = []
    for person in follow["people"]:
        aid = person.get("openalex_id", "")
        if not aid:
            continue
        try:
            works = openalex.author_works(aid, since)
        except Exception as err:
            log(f"could not fetch works for {person.get('name')}: {err}")
            works = []
        items = []
        for w in works:
            p = openalex.to_paper(w)
            items.append({
                "openalex_id": openalex.short_id(w.get("id", "")),
                "title": p["title"], "date": w.get("publication_date", ""), "venue": p["source"],
                "url": p["url"], "arxiv_id": p["arxiv_id"], "doi": p["doi"], "status": p["status"],
                "position": openalex.author_position(w, aid),
                "authors": p["authors"][:6], "n_authors": len(w.get("authorships") or []),
            })
        people.append({**person, "works": items})
        log(f"people: {person.get('name')}: {len(items)} works since {since}")
    return {"updated": today.isoformat(), "lookback_days": PEOPLE_LOOKBACK_DAYS, "people": people}


def people_ids(people_data: dict) -> set[str]:
    """DOIs and arXiv IDs of recent first/last-author papers by followed people, to boost in the feed."""
    out = set()
    for person in people_data.get("people", []):
        for w in person.get("works", []):
            if w.get("position") in ("first", "last"):
                if w.get("doi"):
                    out.add("doi:" + w["doi"].lower())
                if w.get("arxiv_id"):
                    out.add("arxiv:" + w["arxiv_id"])
    return out


def pending_requests(follow: dict, existing_cards: list[dict]) -> list[dict]:
    done = {c.get("request_id") for c in existing_cards if c.get("request_id")}
    return [r for r in follow["card_requests"] if r.get("openalex_id") and r["openalex_id"] not in done][:MAX_REQUESTS_PER_RUN]


def request_paper(req: dict) -> dict | None:
    try:
        w = openalex.get("works/" + openalex.short_id(req["openalex_id"]))
    except Exception:
        return None
    p = openalex.to_paper(w)
    p["request_id"] = req["openalex_id"]
    return p
