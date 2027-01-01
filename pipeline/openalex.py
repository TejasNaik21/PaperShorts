"""Small OpenAlex client (https://openalex.org): paper metadata, citations and author works.

No key is needed for our volume (a few dozen requests a day). If OPENALEX_API_KEY is set it is
sent along, which raises the free daily allowance.
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse

from sources import fetch_url, make_paper

BASE = "https://api.openalex.org"
_ARXIV_IN_URL = re.compile(r"arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})", re.I)


def short_id(oa_id: str) -> str:
    return (oa_id or "").rstrip("/").rsplit("/", 1)[-1]


def get(path: str, params: dict | None = None) -> dict:
    params = dict(params or {})
    key = (os.environ.get("OPENALEX_API_KEY") or "").strip()
    if key:
        params["api_key"] = key
    url = f"{BASE}/{path.lstrip('/')}"
    if params:
        url += "?" + urllib.parse.urlencode(params, safe=":|,")
    return json.loads(fetch_url(url, timeout=30, retries=1))


def parse_identifier(text: str) -> str:
    """Turn a pasted link or ID into "arxiv:<id>" or "doi:<doi>"; "" if unrecognized."""
    text = (text or "").strip()
    m = _ARXIV_IN_URL.search(text) or re.fullmatch(r"(?:arxiv:)?\s*(\d{4}\.\d{4,5})(v\d+)?", text, re.I)
    if m:
        return "arxiv:" + m.group(1)
    m = re.search(r"10\.\d{4,9}/[^\s\"<>?#]+", text)
    if m:
        doi = m.group(0).rstrip(".,;)")
        am = re.fullmatch(r"10\.48550/arxiv\.(.+)", doi, re.I)
        return "arxiv:" + am.group(1) if am else "doi:" + doi.lower()
    return ""


def work(identifier: str) -> dict | None:
    """Look up a work by "arxiv:<id>" or "doi:<doi>". arXiv papers have DataCite DOIs 10.48550/arXiv.<id>."""
    if identifier.startswith("arxiv:"):
        doi = "10.48550/arXiv." + identifier[6:]
    elif identifier.startswith("doi:"):
        doi = identifier[4:]
    else:
        return None
    try:
        return get("works/doi:" + urllib.parse.quote(doi, safe="/"))
    except Exception:
        return None


def abstract_text(w: dict) -> str:
    inv = w.get("abstract_inverted_index") or {}
    if not inv:
        return ""
    pos = {}
    for word, idxs in inv.items():
        for i in idxs:
            pos[i] = word
    return " ".join(pos[i] for i in sorted(pos))


def arxiv_id_of(w: dict) -> str:
    for loc in [w.get("primary_location")] + (w.get("locations") or []):
        for key in ("landing_page_url", "pdf_url"):
            m = _ARXIV_IN_URL.search((loc or {}).get(key) or "")
            if m:
                return m.group(1)
    doi = (w.get("doi") or "").lower()
    m = re.search(r"10\.48550/arxiv\.(.+)$", doi)
    return m.group(1) if m else ""


def to_paper(w: dict, source_name: str = "", quality: float = 0.5) -> dict:
    doi = re.sub(r"^https?://doi\.org/", "", w.get("doi") or "", flags=re.I)
    arxiv_id = arxiv_id_of(w)
    if doi.lower().startswith("10.48550/arxiv"):
        doi = ""
    primary = w.get("primary_location") or {}
    venue = ((primary.get("source") or {}).get("display_name")) or ("arXiv" if arxiv_id else "")
    is_preprint = w.get("type") == "preprint" or venue.lower().startswith("arxiv")
    url = (f"https://doi.org/{doi}" if doi else "") or (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "") \
        or primary.get("landing_page_url") or w.get("id", "")
    return make_paper(
        title=w.get("title") or w.get("display_name") or "",
        abstract=abstract_text(w),
        url=url,
        authors=[(a.get("author") or {}).get("display_name", "") for a in (w.get("authorships") or [])][:12],
        published=(w.get("publication_date") or "") + ("T00:00:00+00:00" if w.get("publication_date") else ""),
        source=source_name or venue or "OpenAlex",
        quality=quality,
        doi=doi,
        arxiv_id=arxiv_id,
        status="preprint" if is_preprint else "peer-reviewed",
    )


def keywords(w: dict, n_keywords: int = 5, n_topics: int = 2) -> list[str]:
    out = [k.get("display_name", "") for k in (w.get("keywords") or [])[:n_keywords]]
    out += [t.get("display_name", "") for t in (w.get("topics") or [])[:n_topics]]
    return [k.lower() for k in out if k and len(k) < 60]


def citing_works(openalex_ids: list[str], since: str, limit: int = 50) -> list[dict]:
    """Works published since `since` (YYYY-MM-DD) that cite any of the given works."""
    ids = [short_id(i) for i in openalex_ids if i][:50]
    if not ids:
        return []
    data = get("works", {"filter": f"cites:{'|'.join(ids)},from_publication_date:{since}",
                         "sort": "publication_date:desc", "per-page": str(limit)})
    return data.get("results") or []


def author_works(author_id: str, since: str, limit: int = 25) -> list[dict]:
    data = get("works", {"filter": f"author.id:{short_id(author_id)},from_publication_date:{since}",
                         "sort": "publication_date:desc", "per-page": str(limit)})
    return data.get("results") or []


def author_position(w: dict, author_id: str) -> str:
    """"first", "last", "middle" or "" for the given author in a work."""
    auths = w.get("authorships") or []
    target = short_id(author_id)
    for i, a in enumerate(auths):
        if short_id((a.get("author") or {}).get("id", "")) == target:
            if i == 0:
                return "first"
            if i == len(auths) - 1:
                return "last"
            return "middle"
    return ""
