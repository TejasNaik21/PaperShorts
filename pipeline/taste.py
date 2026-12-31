"""Learn the reader's taste from reactions, with bounded size and built-in forgetting.

Inputs: feedback/<device>.json files written by the web app (reactions, saves).
Output: site/data/taste.json, which the pipeline uses for ranking and the app shows on the You tab.

Design choices:
- Recomputed from scratch on every run, so nothing accumulates: a preference that stops being
  reinforced fades out by itself (half-life HALF_LIFE_DAYS) and is dropped below MIN_WEIGHT.
- A term needs reactions on at least MIN_CARDS different cards before it counts, so one stray
  reaction can't derail the feed.
- The learned bonus is capped (MAX_BONUS) and never replaces profile.toml, which stays the anchor.
- The written taste summary is rewritten weekly from (previous summary + recent reactions only),
  with a fixed word limit. That is the "context compaction": old details survive only if new
  reactions keep confirming them.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import llm

HALF_LIFE_DAYS = 45
MAX_AGE_DAYS = 180
MIN_CARDS = 2
MIN_WEIGHT = 0.25
MAX_POSITIVE, MAX_NEGATIVE = 40, 20
MAX_BONUS = 5.0
NOTES_EVERY_DAYS = 7
NOTES_MIN_REACTIONS = 5
NOTES_MAX_EXAMPLES = 40

SIGNALS = {"fire": 1.0, "mind": 0.8, "meh": -1.0}
SAVE_SIGNAL = 0.6


def load_feedback(folder: Path) -> dict[str, float]:
    """Merge all device files into {card_id: signal}. If devices disagree on a reaction, the most
    recently updated device wins."""
    devices = []
    for f in sorted(folder.glob("*.json")) if folder.exists() else []:
        try:
            devices.append(json.loads(f.read_text()))
        except (json.JSONDecodeError, OSError):
            continue
    devices.sort(key=lambda d: d.get("updated", ""))
    reactions: dict[str, str] = {}
    saved: set[str] = set()
    for d in devices:  # later (newer) devices overwrite earlier ones
        reactions.update({k: v for k, v in (d.get("reactions") or {}).items() if v in SIGNALS})
        saved.update((d.get("saved") or {}).keys())
    signals = {cid: SIGNALS[r] for cid, r in reactions.items()}
    for cid in saved:
        signals[cid] = min(1.2, signals.get(cid, 0.0) + SAVE_SIGNAL)
    return signals


def card_terms(card: dict, profile: dict) -> set[str]:
    """Features of a card: its tags plus the profile keywords its title/abstract mention."""
    text = (card.get("title", "") + " " + card.get("abstract", "")).lower()
    terms = {t.lower().strip() for t in card.get("tags", []) if isinstance(t, str) and 2 < len(t) < 40}
    for lane in profile["lanes"].values():
        for kw in lane.get("keywords", {}):
            if len(kw) > 3 and kw.lower() in text:
                terms.add(kw.lower())
    return terms


def compute_terms(cards: list[dict], signals: dict[str, float], profile: dict, today: date) -> tuple[dict, dict]:
    weights: dict[str, float] = {}
    counts: dict[str, int] = {}
    used = 0
    for card in cards:
        s = signals.get(card["id"])
        if not s:
            continue
        age = (today - date.fromisoformat(card["date"])).days
        if age > MAX_AGE_DAYS:
            continue  # old feedback is forgotten entirely
        used += 1
        decay = 0.5 ** (max(age, 0) / HALF_LIFE_DAYS)
        terms = card_terms(card, profile)
        if not terms:
            continue
        share = s * decay / math.sqrt(len(terms))  # many-tag cards don't dominate
        for t in terms:
            weights[t] = weights.get(t, 0.0) + share
            counts[t] = counts.get(t, 0) + 1
    kept = {t: w for t, w in weights.items() if counts[t] >= MIN_CARDS and abs(w) >= MIN_WEIGHT}
    pos = sorted((t for t in kept if kept[t] > 0), key=lambda t: -kept[t])[:MAX_POSITIVE]
    neg = sorted((t for t in kept if kept[t] < 0), key=lambda t: kept[t])[:MAX_NEGATIVE]
    terms = {t: round(kept[t], 2) for t in pos + neg}
    return terms, {"reacted_cards_used": used, "terms_considered": len(weights)}


def bonus(paper: dict, taste: dict) -> float:
    terms = taste.get("terms") or {}
    if not terms:
        return 0.0
    text = (paper.get("title", "") + " " + paper.get("abstract", "")).lower()
    total = sum(w for t, w in terms.items() if t in text)
    return max(-MAX_BONUS, min(MAX_BONUS, 1.5 * total))


NOTES_SYSTEM = """You maintain a short, evidence-based note about a researcher's reading taste.
Return JSON only."""

NOTES_PROMPT = """Researcher's stated profile (the anchor; never contradict it):
{about}

Previous taste note (may be outdated):
{previous}

Their reactions to recent paper cards, newest first. fire = fascinating, mind = learned something,
saved = wants to read in full, meh = not for me:
{examples}

Write an updated note:
- Keep only preferences supported by at least 2 reactions. Drop anything from the previous note
  that recent reactions no longer support.
- Be specific about topics, methods, paper styles (experiment vs theory, broad vs technical).
- "summary" max 80 words. "likes" max 6 short items. "dislikes" max 4 short items.

Return: {{"summary": "...", "likes": ["..."], "dislikes": ["..."]}}"""


def maybe_update_notes(taste: dict, previous: dict, cards: list[dict], signals: dict[str, float],
                       profile: dict, today: date, reactions_by_id: dict[str, str]) -> None:
    """Rewrite the taste note at most once a week, from a bounded window of reactions."""
    taste["notes"] = previous.get("notes")
    taste["notes_updated"] = previous.get("notes_updated", "")
    last = taste["notes_updated"]
    if last and (today - date.fromisoformat(last)).days < NOTES_EVERY_DAYS:
        return
    cutoff = (today - timedelta(days=60)).isoformat()
    recent = sorted((c for c in cards if c["id"] in signals and c["date"] >= cutoff),
                    key=lambda c: c["date"], reverse=True)[:NOTES_MAX_EXAMPLES]
    if len(recent) < NOTES_MIN_REACTIONS or not llm.available():
        return
    lines = []
    for c in recent:
        label = reactions_by_id.get(c["id"]) or "saved"
        lines.append(f"- [{label}] ({c.get('lane_label', c['lane'])}) {c['title']} | tags: {', '.join(c.get('tags', []))}")
    prev = previous.get("notes") or {}
    try:
        out = llm.complete_json(NOTES_SYSTEM, NOTES_PROMPT.format(
            about=profile["settings"].get("about", ""),
            previous=json.dumps(prev, ensure_ascii=False) if prev else "(none yet)",
            examples="\n".join(lines)), temperature=0.2)
    except llm.LLMError:
        return
    taste["notes"] = {
        "summary": str(out.get("summary", ""))[:700],
        "likes": [str(x)[:80] for x in out.get("likes", [])][:6],
        "dislikes": [str(x)[:80] for x in out.get("dislikes", [])][:4],
    }
    taste["notes_updated"] = today.isoformat()


def reactions_by_card(folder: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    docs = []
    for f in files:
        try:
            docs.append(json.loads(f.read_text()))
        except (json.JSONDecodeError, OSError):
            pass
    for d in sorted(docs, key=lambda d: d.get("updated", "")):
        out.update({k: v for k, v in (d.get("reactions") or {}).items() if v in SIGNALS})
    return out


def update(cards: list[dict], profile: dict, feedback_dir: Path, previous: dict, today: date) -> dict:
    signals = load_feedback(feedback_dir)
    terms, stats = compute_terms(cards, signals, profile, today)
    taste = {
        "updated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "terms": terms,
        "stats": {**stats, "feedback_cards": len(signals), "half_life_days": HALF_LIFE_DAYS,
                  "forget_after_days": MAX_AGE_DAYS, "min_cards_per_term": MIN_CARDS},
    }
    maybe_update_notes(taste, previous, cards, signals, profile, today, reactions_by_card(feedback_dir))
    return taste


def notes_for_prompt(taste: dict) -> str:
    n = taste.get("notes") or {}
    if not n:
        return "(no learned taste yet)"
    parts = [n.get("summary", "")]
    if n.get("likes"):
        parts.append("Likes: " + "; ".join(n["likes"]))
    if n.get("dislikes"):
        parts.append("Less interested in: " + "; ".join(n["dislikes"]))
    return "\n".join(p for p in parts if p)
