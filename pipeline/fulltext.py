"""Get the readable text and figures of a paper from arXiv's HTML rendering.

arXiv renders most recent LaTeX submissions to HTML at https://arxiv.org/html/<id>.
That gives us section text and figure images without parsing PDFs. When no HTML
version exists we fall back to the abstract, and the card is marked as abstract-only.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

from sources import fetch_url

MAX_CHARS = 60_000  # roughly 15k tokens; enough for intro, methods and results of most papers


class _ArxivHTMLParser(HTMLParser):
    SKIP = {"script", "style", "nav", "header", "footer", "math", "annotation", "svg"}

    def __init__(self, base_url: str):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.parts: list[str] = []
        self.figures: list[dict] = []
        self._skip_depth = 0
        self._in_figure = 0
        self._in_caption = 0
        self._current_fig: dict | None = None
        self._in_bib = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "") or ""
        if tag in self.SKIP:
            self._skip_depth += 1
            if tag == "math" and a.get("alttext"):
                # keep inline math as compact LaTeX so the model can still read it
                self.parts.append(f" ${a['alttext']}$ ")
            return
        if "ltx_bibliography" in cls:
            self._in_bib += 1
        if tag == "figure":
            # arXiv nests subfigures inside the main figure; treat the outermost one as the figure
            if self._in_figure == 0:
                self._current_fig = {"src": "", "caption": ""}
            self._in_figure += 1
        elif tag == "img" and self._in_figure and self._current_fig is not None and a.get("src"):
            if not self._current_fig["src"]:
                self._current_fig["src"] = urljoin(self.base_url, a["src"])
        elif tag == "figcaption":
            self._in_caption += 1
        elif tag in ("h1", "h2", "h3", "h4"):
            self.parts.append("\n\n## ")
        elif tag in ("p", "div", "li", "br"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "figcaption":
            self._in_caption = max(0, self._in_caption - 1)
        elif tag == "figure" and self._in_figure:
            self._in_figure -= 1
            if self._in_figure == 0:
                if self._current_fig and self._current_fig["src"]:
                    self.figures.append(self._current_fig)
                self._current_fig = None
        elif tag == "section" and self._in_bib:
            self._in_bib = max(0, self._in_bib - 1)

    def handle_data(self, data):
        if self._skip_depth or self._in_bib:
            return
        if self._in_caption and self._current_fig is not None:
            self._current_fig["caption"] += data
        self.parts.append(data)

    def text(self) -> str:
        text = "".join(self.parts)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
        return text.strip()


def arxiv_fulltext(arxiv_id: str) -> dict:
    """Return {"text", "figures", "basis"}; basis is "full text" or "" if unavailable."""
    base = f"https://arxiv.org/html/{arxiv_id}"
    try:
        raw = fetch_url(base, timeout=45, retries=1).decode("utf-8", errors="replace")
    except Exception:
        return {"text": "", "figures": [], "basis": ""}
    parser = _ArxivHTMLParser(base + "/")
    try:
        parser.feed(raw)
    except Exception:
        return {"text": "", "figures": [], "basis": ""}
    text = parser.text()
    if len(text) < 2000:  # arXiv returns a short stub page when no HTML render exists
        return {"text": "", "figures": [], "basis": ""}
    # SVGs are kept: arXiv often renders TikZ schematics as SVG, and those are exactly the
    # diagrams we want on a cover. Browsers display them fine; only the vision check skips them.
    figures, seen = [], set()
    for f in parser.figures:
        if f["src"] in seen:
            continue
        seen.add(f["src"])
        figures.append({"src": f["src"], "caption": re.sub(r"\s+", " ", f["caption"]).strip()[:400]})
    return {"text": text[:MAX_CHARS], "figures": figures[:10], "basis": "full text"}
