"""Check that every statement on a card can be traced back to the paper.

The model must attach verbatim quotes from the paper to every factual section. This module checks
those quotes against the paper text with plain string matching (no LLM involved), and removes
whatever can't be backed up:

- a section, paragraph, method or claim with no verified quote is dropped;
- a sentence containing a number that doesn't appear in the paper is dropped;
- the headline falls back to the paper's own title if its quotes don't check out.

Paraphrasing is fine: only the quotes must match the paper, not the explanation built on them.
Text that is explicitly labelled as background, opinion or a general pattern is kept but shown
with that label in the app.
"""

from __future__ import annotations

import re
import unicodedata

SHINGLE = 5            # words per shingle for fuzzy quote matching
MATCH_THRESHOLD = 0.8  # share of a quote's shingles that must occur in the paper
MIN_QUOTE_WORDS = 4
SECTIONS = ["problem", "why_hard", "key_idea", "results", "assumptions", "limitations"]

_NUM = re.compile(r"(?<![\w.])[-−]?\d+(?:[.,]\d+)?(?:\s?%)?")
_SENT = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\"'“])")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"\$[^$]{0,200}\$", " ", text)  # inline LaTeX kept by the HTML extractor
    text = text.replace("−", "-").replace("–", "-").replace("—", "-")
    text = re.sub(r"[‘’´`]", "'", text)
    text = re.sub(r"[“”]", '"', text)
    text = re.sub(r"(\w)-\s+(\w)", r"\1\2", text)  # words hyphenated across line breaks
    text = re.sub(r"[^a-z0-9.%' ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class PaperIndex:
    def __init__(self, text: str):
        self.norm = normalize(text)
        words = self.norm.split()
        self.shingles = {" ".join(words[i:i + SHINGLE]) for i in range(max(0, len(words) - SHINGLE + 1))}
        self.numbers = {self._num(m) for m in _NUM.findall(text or "")}

    @staticmethod
    def _num(s: str) -> str:
        s = s.replace("−", "-").replace(" ", "").replace(",", ".")
        return s.rstrip("%")

    def has_quote(self, quote: str) -> bool:
        q = normalize(quote)
        words = q.split()
        if len(words) < MIN_QUOTE_WORDS:
            return False
        if q in self.norm:
            return True
        if len(words) < SHINGLE:
            return False
        sh = [" ".join(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)]
        return sum(s in self.shingles for s in sh) / len(sh) >= MATCH_THRESHOLD

    def unknown_numbers(self, text: str) -> list[str]:
        out = []
        for m in _NUM.findall(text or ""):
            n = self._num(m)
            core = n.lstrip("-")
            if core.isdigit() and int(core) <= 10:
                continue  # small counts ("3 qubits") are often written as words in papers
            if re.fullmatch(r"(19|20)\d\d", core):
                continue  # years
            if n in self.numbers or core in self.numbers or self._rounded_match(core):
                continue
            out.append(m.strip())
        return out

    def _rounded_match(self, core: str) -> bool:
        """Accept 2.1 or 0.14 when the paper says 2.14 or 0.143 (rounding only, never invention)."""
        if "." not in core:
            return False
        try:
            value = float(core)
        except ValueError:
            return False
        tol = 0.5 * 10 ** -len(core.split(".")[1])
        for p in self.numbers:
            try:
                pv = abs(float(p))
            except ValueError:
                continue
            if pv == abs(value):
                return True  # same value, different formatting (3.2 vs 3.20)
            if abs(pv - abs(value)) <= tol + 1e-12 and "." in p and len(p.split(".")[1]) >= len(core.split(".")[1]):
                return True
        return False


class Report:
    def __init__(self):
        self.quotes_total = 0
        self.quotes_verified = 0
        self.removed: list[str] = []
        self.numbers_removed = 0
        self.unverified_quotes: list[str] = []

    def as_dict(self) -> dict:
        return {"quotes_total": self.quotes_total, "quotes_verified": self.quotes_verified,
                "removed": self.removed, "numbers_removed": self.numbers_removed}


def _check_quotes(quotes, idx: PaperIndex, rep: Report) -> list[str]:
    good = []
    for q in quotes if isinstance(quotes, list) else []:
        if not isinstance(q, str) or not q.strip():
            continue
        rep.quotes_total += 1
        if idx.has_quote(q):
            rep.quotes_verified += 1
            good.append(q.strip())
        else:
            rep.unverified_quotes.append(q.strip()[:200])
    return good


def _strip_unknown_numbers(text: str, idx: PaperIndex, rep: Report) -> str:
    if not text:
        return ""
    kept = []
    for sent in _SENT.split(text.strip()):
        if idx.unknown_numbers(sent):
            rep.numbers_removed += 1
            continue
        kept.append(sent)
    return " ".join(kept).strip()


def _section(obj, idx: PaperIndex, rep: Report, name: str) -> dict | None:
    if isinstance(obj, str):
        obj = {"text": obj, "quotes": []}
    if not isinstance(obj, dict):
        return None
    text = obj.get("text", "")
    if not text or text.strip().lower().startswith("not stated"):
        return None
    quotes = _check_quotes(obj.get("quotes"), idx, rep)
    text = _strip_unknown_numbers(text, idx, rep)
    if not quotes or not text:
        rep.removed.append(name)
        return None
    return {"text": text, "quotes": quotes}


def verify_card(out: dict, paper_text: str, title: str) -> tuple[dict, Report]:
    """Return a cleaned copy of the model output plus a report of what was checked and removed."""
    idx = PaperIndex(paper_text + "\n" + title)
    rep = Report()
    card: dict = {}

    hook_quotes = _check_quotes(out.get("hook_quotes"), idx, rep)
    hook = _strip_unknown_numbers(out.get("hook", ""), idx, rep)
    teaser = _strip_unknown_numbers(out.get("teaser", ""), idx, rep)
    if hook_quotes and hook:
        card["hook"], card["teaser"], card["hook_quotes"] = hook, teaser, hook_quotes
    else:
        card["hook"], card["teaser"], card["hook_quotes"] = title, "", []
        rep.removed.append("headline")

    story = []
    for i, para in enumerate(out.get("story") or []):
        sec = _section(para, idx, rep, f"story paragraph {i + 1}")
        if sec:
            story.append(sec)
    card["story"] = story

    deep_in = out.get("deep") or {}
    deep: dict = {}
    for name in SECTIONS:
        sec = _section(deep_in.get(name), idx, rep, name.replace("_", " "))
        if sec:
            deep[name] = sec

    methods = []
    for m in deep_in.get("methods") or []:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        quotes = _check_quotes(m.get("quotes"), idx, rep)
        if not quotes:
            rep.removed.append(f"method: {m['name'][:40]}")
            continue
        methods.append({
            "name": m["name"],
            "what": _strip_unknown_numbers(m.get("what", ""), idx, rep),
            "role": _strip_unknown_numbers(m.get("role", ""), idx, rep),
            "intuition": m.get("intuition", ""),                  # explanation, labelled in the app
            "reach_for_it_when": m.get("reach_for_it_when", ""),  # general pattern, labelled in the app
            "quotes": quotes,
        })
    deep["methods"] = methods

    claims = []
    for c in deep_in.get("claims") or []:
        if not isinstance(c, dict) or not c.get("claim"):
            continue
        quotes = _check_quotes([c.get("quote")] if c.get("quote") else c.get("quotes"), idx, rep)
        if not quotes:
            rep.removed.append("claim")
            continue
        claims.append({"claim": _strip_unknown_numbers(c["claim"], idx, rep) or c["claim"],
                       "evidence": c.get("evidence", ""), "strength": c.get("strength", "claimed"),
                       "quotes": quotes})
    deep["claims"] = claims

    # Labelled, non-factual parts are kept as written; the app marks them clearly.
    for key in ("background", "why_you", "where_to_look"):
        if isinstance(deep_in.get(key), str):
            deep[key] = deep_in[key]
    deep["glossary"] = [g for g in deep_in.get("glossary") or [] if isinstance(g, dict) and g.get("term")]
    card["deep"] = deep
    return card, rep


def passes(card: dict) -> bool:
    """Minimum for a usable card: a grounded story and the core of the deep dive."""
    deep = card.get("deep") or {}
    return (len(card.get("story", [])) >= 2 and "results" in deep
            and ("problem" in deep or "key_idea" in deep))


def passes_short(card: dict) -> bool:
    """Minimum for an abstract-only card, which shows only the story."""
    return len(card.get("story", [])) >= 1
