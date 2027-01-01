"""Choose the cover figure for a card.

Rule (from the reader): experimental papers show their setup or schematic; theory papers show a
pictorial diagram (schematic, level diagram, circuit, geometry sketch). Data plots don't count.
Only when no such figure exists does the app fall back to generated cover art.

With Gemini, the candidate figures are sent as images so the model judges what they actually show.
Otherwise, or if that fails, caption keywords decide.
"""

from __future__ import annotations

import re

import llm
from sources import fetch_url

MAX_CANDIDATES = 6
MAX_IMAGE_BYTES = 3_000_000
VISION_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}

_GOOD = re.compile(
    r"schematic|set-?up|apparatus|sketch|illustration|cartoon|concept|diagram|layout|overview|"
    r"architecture|device|geometry|configuration|level structure|energy levels?|protocol|"
    r"circuit|pulse sequence|principle|scheme|depiction|artist", re.I)
_BAD = re.compile(r"\b(plot|plotted|versus|vs\.?|as a function of|histogram|scaling|dependence|"
                  r"benchmark|comparison of|results? for|numerical results?|fidelity of|error rates?)\b", re.I)

SYSTEM = """You pick the cover image for a short explainer of a physics paper. Return JSON only."""

PROMPT = """Paper: {title}
Abstract: {abstract}

You are shown {n} figures from the paper, labelled Figure 0..{last}, with their captions:
{captions}

Rules:
1. Decide if the paper is mainly "experiment", "theory" or "numerics".
2. Experiment: choose the figure that shows the experimental setup, apparatus, device or a schematic of it.
3. Theory or numerics: choose a pictorial diagram (schematic, concept sketch, energy-level diagram,
   circuit, protocol or geometry drawing).
4. NEVER choose a data plot, line graph, colormap, histogram or table, even if it is the most important figure.
   A figure whose panel (a) is a clear schematic is acceptable even if other panels are plots.
5. If no figure qualifies, return -1.

Return: {{"paper_kind": "experiment|theory|numerics", "figure": -1, "figure_kind": "what the chosen figure shows", "why": "one short sentence"}}"""


def caption_score(caption: str) -> int:
    head = caption[:220]  # panel (a) is usually described first
    return 2 * len(_GOOD.findall(head)) + len(_GOOD.findall(caption)) - len(_BAD.findall(head))


def choose_by_caption(figures: list[dict]) -> int:
    best, best_score = -1, 0
    for i, f in enumerate(figures[:MAX_CANDIDATES]):
        s = caption_score(f.get("caption", ""))
        if s > best_score:
            best, best_score = i, s
    return best


def _download(fig: dict) -> tuple[str, bytes] | None:
    ext = fig["src"].rsplit(".", 1)[-1].lower().split("?")[0]
    mime = VISION_MIME.get(ext)
    if not mime:
        return None
    try:
        data = fetch_url(fig["src"], timeout=30, retries=1)
    except Exception:
        return None
    if not data or len(data) > MAX_IMAGE_BYTES:
        return None
    return mime, data


def choose_figure(title: str, abstract: str, figures: list[dict]) -> dict:
    """Return {"index", "paper_kind", "figure_kind", "method"}; index -1 means no suitable figure."""
    cands = figures[:MAX_CANDIDATES]
    if not cands:
        return {"index": -1, "paper_kind": "", "figure_kind": "", "method": "none"}

    if llm.available() and llm.supports_images():
        images = []
        for i, f in enumerate(cands):
            got = _download(f)
            if got:
                images.append((f"Figure {i}:", got[0], got[1]))
        if images:
            captions = "\n".join(f"Figure {i}: {f.get('caption', '')[:300] or '(no caption)'}" for i, f in enumerate(cands))
            try:
                out = llm.complete_json(
                    SYSTEM,
                    PROMPT.format(title=title, abstract=abstract[:1200], n=len(cands), last=len(cands) - 1, captions=captions),
                    temperature=0.1,
                    images=images,
                    tier="lite",  # mechanical job: Flash-Lite has far higher free limits
                )
                idx = out.get("figure", -1)
                if not isinstance(idx, int) or not -1 <= idx < len(cands):
                    idx = -1
                return {"index": idx, "paper_kind": out.get("paper_kind", ""),
                        "figure_kind": out.get("figure_kind", ""), "method": "vision"}
            except llm.LLMError as err:
                print(f"  figure check failed, using captions: {str(err)[:120]}", flush=True)

    return {"index": choose_by_caption(cands), "paper_kind": "", "figure_kind": "", "method": "caption"}
