"""Fetch and normalize papers from RSS/Atom feeds and the arXiv API.

Every source is turned into a list of Paper dicts with the same keys, so the rest
of the pipeline never needs to know where a paper came from.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

USER_AGENT = "PaperShorts/0.1 (personal research digest)"

_ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.I)
_DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+")
_TAG_RE = re.compile(r"<[^>]+>")
_IMG_RE = re.compile(r"<img[^>]+src=[\"']([^\"']+)[\"']", re.I)


def fetch_url(url: str, timeout: int = 30, retries: int = 2) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as err:  # network errors, HTTP errors
            last_err = err
            if attempt < retries:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url}: {last_err}")


def strip_html(text: str | None) -> str:
    if not text:
        return ""
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(el: ET.Element, *names: str) -> str:
    for child in el:
        if _local(child.tag) in names:
            text = "".join(child.itertext()).strip()
            if text:
                return text
    return ""


def _parse_date(text: str) -> str:
    """Return an ISO-8601 UTC timestamp, or "" if the date can't be parsed."""
    text = (text or "").strip()
    if not text:
        return ""
    dt: datetime | None = None
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _find_arxiv_id(*texts: str) -> str:
    for text in texts:
        if text and "arxiv" in text.lower():
            m = _ARXIV_ID_RE.search(text.split("arxiv", 1)[-1] if "arxiv.org" in text.lower() else text)
            if m:
                return m.group(1)
    return ""


def _find_doi(*texts: str) -> str:
    for text in texts:
        if text:
            m = _DOI_RE.search(text)
            if m:
                return m.group(0).rstrip(".,;)")
    return ""


def make_paper(**kw) -> dict:
    paper = {
        "title": "",
        "abstract": "",
        "url": "",
        "authors": [],
        "published": "",
        "source": "",
        "quality": 0.0,
        "editorial": "",
        "image": "",
        "doi": "",
        "arxiv_id": "",
        "status": "",  # "peer-reviewed" (journal) or "preprint"
    }
    paper.update(kw)
    if paper["image"].startswith("//"):  # APS feeds use protocol-relative image URLs
        paper["image"] = "https:" + paper["image"]
    paper["title"] = strip_html(paper["title"])
    paper["abstract"] = strip_html(paper["abstract"])
    if paper["doi"]:
        paper["id"] = "doi:" + paper["doi"].lower()
    elif paper["arxiv_id"]:
        paper["id"] = "arxiv:" + paper["arxiv_id"]
    else:
        paper["id"] = "title:" + normalize_title(paper["title"])[:120]
    return paper


def parse_feed(xml_bytes: bytes, source: dict) -> list[dict]:
    """Parse RSS 1.0 (RDF), RSS 2.0 or Atom into Paper dicts."""
    root = ET.fromstring(xml_bytes)
    papers = []
    for el in root.iter():
        if _local(el.tag) not in ("item", "entry"):
            continue
        title = _child_text(el, "title")
        if not title:
            continue
        link = ""
        image = ""
        authors = []
        doi = ""
        for child in el:
            name = _local(child.tag)
            if name == "link":
                href = child.get("href")
                rel = child.get("rel", "alternate")
                if href and rel == "alternate" and not link:
                    link = href
                elif (child.text or "").strip() and not link:
                    link = child.text.strip()
            elif name in ("enclosure", "content", "thumbnail") and child.get("url"):
                if (child.get("type") or "image").startswith("image") or name == "thumbnail":
                    image = image or child.get("url")
            elif name in ("creator", "author"):
                author = _child_text(child, "name") or "".join(child.itertext()).strip()
                if author:
                    authors.extend(a.strip() for a in re.split(r",| and ", author) if a.strip())
            elif name == "doi":
                doi = (child.text or "").strip()
        if not link:
            link = el.get("{http://www.w3.org/1999/02/22-rdf-syntax-ns#}about", "")
        description = _child_text(el, "encoded", "description", "summary", "content", "abstract")
        if not image:
            m = _IMG_RE.search(description or "")
            if m:
                image = m.group(1)
        identifier = _child_text(el, "identifier", "id", "guid")
        date = _child_text(el, "pubdate", "date", "published", "updated", "issued")
        papers.append(
            make_paper(
                title=title,
                abstract=description,
                url=link,
                authors=authors[:12],
                published=_parse_date(date),
                source=source["name"],
                quality=float(source.get("quality", 0.5)),
                editorial=source.get("editorial", ""),
                status="peer-reviewed",
                image=image,
                doi=doi or _find_doi(identifier, link),
                arxiv_id=_find_arxiv_id(link, identifier),
            )
        )
    return papers


ATOM_NS = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"


def parse_arxiv(xml_bytes: bytes, source: dict) -> list[dict]:
    root = ET.fromstring(xml_bytes)
    papers = []
    for entry in root.findall(f"{ATOM_NS}entry"):
        raw_id = entry.findtext(f"{ATOM_NS}id", "")
        m = _ARXIV_ID_RE.search(raw_id.split("/abs/")[-1])
        if not m:
            continue
        arxiv_id = m.group(1)
        authors = [a.findtext(f"{ATOM_NS}name", "").strip() for a in entry.findall(f"{ATOM_NS}author")]
        doi = entry.findtext(f"{ARXIV_NS}doi", "") or ""
        journal_ref = entry.findtext(f"{ARXIV_NS}journal_ref", "") or ""
        papers.append(
            make_paper(
                title=entry.findtext(f"{ATOM_NS}title", ""),
                abstract=entry.findtext(f"{ATOM_NS}summary", ""),
                url=f"https://arxiv.org/abs/{arxiv_id}",
                authors=[a for a in authors if a][:12],
                published=_parse_date(entry.findtext(f"{ATOM_NS}published", "")),
                source=source["name"],
                quality=float(source.get("quality", 0.2)),
                editorial=source.get("editorial", ""),
                doi=doi.strip(),
                arxiv_id=arxiv_id,
                status="peer-reviewed" if (doi.strip() or journal_ref.strip()) else "preprint",
            )
        )
    return papers


def arxiv_query_url(categories: list[str], max_results: int) -> str:
    query = " OR ".join(f"cat:{c}" for c in categories)
    params = {
        "search_query": query,
        "sortBy": "submittedDate",
        "sortOrder": "descending",
        "max_results": str(max_results),
    }
    return "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)


def find_arxiv_by_title(title: str) -> str:
    """Best-effort lookup of a journal paper's arXiv version. Returns "" if not found."""
    words = normalize_title(title).split()
    if len(words) < 3:
        return ""
    query = "ti:" + " AND ti:".join(words[:12])
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(
        {"search_query": query, "max_results": "3"}
    )
    try:
        results = parse_arxiv(fetch_url(url), {"name": "arXiv"})
    except Exception:
        return ""
    target = normalize_title(title)
    for paper in results:
        if normalize_title(paper["title"]) == target:
            return paper["arxiv_id"]
    return ""


def find_arxiv_via_openalex(doi: str) -> str:
    """OpenAlex lists all known copies of a paper; return the arXiv ID if one is an arXiv preprint."""
    if not doi:
        return ""
    url = "https://api.openalex.org/works/doi:" + urllib.parse.quote(doi, safe="/")
    try:
        import json
        work = json.loads(fetch_url(url, timeout=20, retries=1))
    except Exception:
        return ""
    for loc in work.get("locations") or []:
        for key in ("landing_page_url", "pdf_url"):
            u = (loc or {}).get(key) or ""
            if "arxiv.org/" in u:
                m = _ARXIV_ID_RE.search(u.split("arxiv.org/", 1)[1].split("/", 1)[-1])
                if m:
                    return m.group(1)
    return ""


def fetch_source(source: dict) -> list[dict]:
    kind = source.get("kind", "rss")
    if kind == "arxiv":
        url = arxiv_query_url(source.get("categories", ["quant-ph"]), int(source.get("max_results", 200)))
        return parse_arxiv(fetch_url(url, timeout=60), source)
    return parse_feed(fetch_url(source["url"]), source)


def dedupe(papers: list[dict]) -> list[dict]:
    """Merge duplicates by DOI, arXiv ID or title. Keeps the copy with the best source quality,
    but carries over identifiers and images from the other copies."""
    merged: dict[str, dict] = {}
    alias: dict[str, str] = {}
    for paper in sorted(papers, key=lambda p: -p["quality"]):
        keys = [k for k in (
            paper["doi"] and "doi:" + paper["doi"].lower(),
            paper["arxiv_id"] and "arxiv:" + paper["arxiv_id"],
            "title:" + normalize_title(paper["title"])[:120],
        ) if k]
        existing = next((alias[k] for k in keys if k in alias), None)
        if existing is None:
            merged[paper["id"]] = paper
            existing = paper["id"]
        else:
            kept = merged[existing]
            if paper.get("status") == "peer-reviewed":
                kept["status"] = "peer-reviewed"
            for field in ("seed_cites", "seed_weight"):
                if paper.get(field) and not kept.get(field):
                    kept[field] = paper[field]
            for field in ("doi", "arxiv_id", "image", "abstract", "editorial"):
                if not kept[field] and paper[field]:
                    kept[field] = paper[field]
            if len(paper["abstract"]) > len(kept["abstract"]) * 1.5:
                kept["abstract"] = paper["abstract"]
        for k in keys:
            alias[k] = existing
    return list(merged.values())
