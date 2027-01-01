import json
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "pipeline"))

import figures  # noqa: E402
import fulltext  # noqa: E402
import taste  # noqa: E402
import llm  # noqa: E402
import run  # noqa: E402
import sources  # noqa: E402

RSS2 = b"""<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel><title>Physics</title>
<item>
  <title>Spin squeezing of an NV ensemble via cavity-mediated one-axis twisting</title>
  <link>https://physics.aps.org/articles/v18/1</link>
  <description>&lt;img src="https://physics.aps.org/fig.png"/&gt;Researchers squeeze a spin ensemble of nitrogen-vacancy centers.</description>
  <dc:creator>A. Author, B. Author</dc:creator>
  <pubDate>Mon, 06 Jan 2025 10:00:00 GMT</pubDate>
  <guid>doi:10.1103/Physics.18.1</guid>
</item>
<item>
  <title>Cooking pasta with lasers</title>
  <link>https://physics.aps.org/articles/v18/2</link>
  <description>Unrelated.</description>
  <pubDate>Mon, 06 Jan 2025 10:00:00 GMT</pubDate>
</item>
</channel></rss>"""

RDF = b"""<?xml version="1.0"?>
<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" xmlns="http://purl.org/rss/1.0/"
  xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:prism="http://prismstandard.org/namespaces/basic/2.0/">
<item rdf:about="http://link.aps.org/doi/10.1103/PhysRevLett.134.010101">
  <title>Non-Markovian dynamics of a trapped-ion quantum memory</title>
  <link>http://link.aps.org/doi/10.1103/PhysRevLett.134.010101</link>
  <description>We study non-Markovian dephasing of a trapped ion quantum memory.</description>
  <dc:date>2025-01-05</dc:date>
  <prism:doi>10.1103/PhysRevLett.134.010101</prism:doi>
</item>
</rdf:RDF>"""

ARXIV = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry>
  <id>http://arxiv.org/abs/2501.01234v2</id>
  <published>2025-01-05T18:00:00Z</published>
  <title>Spin squeezing of an NV
   ensemble via cavity-mediated one-axis twisting</title>
  <summary>We demonstrate spin squeezing in a nitrogen-vacancy spin ensemble coupled to a cavity.</summary>
  <author><name>A. Author</name></author>
  <arxiv:doi>10.1103/Physics.18.1</arxiv:doi>
</entry>
<entry>
  <id>http://arxiv.org/abs/2501.04321v1</id>
  <published>2025-01-05T18:00:00Z</published>
  <title>Logical qubits on a neutral atom array with Rydberg gates</title>
  <summary>We run surface code logical qubits on a neutral atom array.</summary>
  <author><name>C. Author</name></author>
</entry>
</feed>"""


PAPER_TEXT = """## Introduction
Collective spin ensembles coupled to a microwave cavity can be squeezed by cavity-mediated interactions.
Previous approaches were limited by inhomogeneous broadening of the spin ensemble.
## Methods
We use a Holstein-Primakoff approximation to map the collective spin onto a bosonic mode.
## Results
We observe 3.2 dB of spin squeezing below the standard quantum limit in our experiment.
"""

GOOD_CARD = {
    "hook": "A hook", "teaser": "t",
    "hook_quotes": ["We observe 3.2 dB of spin squeezing below the standard quantum limit"],
    "story": [
        {"text": "Spin ensembles in a cavity can be squeezed.", "quotes": ["can be squeezed by cavity-mediated interactions"]},
        {"text": "They reach 3.2 dB of squeezing.", "quotes": ["We observe 3.2 dB of spin squeezing"]},
        {"text": "Invented paragraph.", "quotes": ["this sentence is not in the paper at all"]},
    ],
    "emoji": "🧲",
    "deep": {
        "problem": {"text": "Squeezing a spin ensemble.", "quotes": ["Collective spin ensembles coupled to a microwave cavity"]},
        "results": {"text": "3.2 dB of squeezing.", "quotes": ["observe 3.2 dB of spin squeezing below"]},
        "methods": [{"name": "Holstein-Primakoff", "what": "maps spins to a boson", "quotes": ["map the collective spin onto a bosonic mode"]}],
    },
    "patterns": [], "tags": ["x"],
    "quiz": {"question": "q", "options": ["a", "b", "c"], "answer": 2, "explanation": "e"},
    "verdict": {"read_full": "yes", "reason": "r"},
}


def test_parse_rss2_extracts_fields():
    papers = sources.parse_feed(RSS2, {"name": "Physics Magazine", "quality": 1.0, "editorial": "pick"})
    assert len(papers) == 2
    p = papers[0]
    assert p["title"].startswith("Spin squeezing")
    assert p["image"] == "https://physics.aps.org/fig.png"
    assert p["doi"] == "10.1103/Physics.18.1"
    assert p["authors"] == ["A. Author", "B. Author"]
    assert p["published"].startswith("2025-01-06")
    assert "img" not in p["abstract"]
    assert p["editorial"] == "pick"


def test_parse_rdf_uses_prism_doi():
    papers = sources.parse_feed(RDF, {"name": "PRL", "quality": 0.6})
    assert papers[0]["doi"] == "10.1103/PhysRevLett.134.010101"
    assert papers[0]["id"] == "doi:10.1103/physrevlett.134.010101"


def test_parse_arxiv_and_dedupe_merges_by_doi():
    ax = sources.parse_arxiv(ARXIV, {"name": "arXiv", "quality": 0.2})
    assert ax[0]["arxiv_id"] == "2501.01234"
    assert ax[0]["title"] == "Spin squeezing of an NV ensemble via cavity-mediated one-axis twisting"
    mag = sources.parse_feed(RSS2, {"name": "Physics Magazine", "quality": 1.0, "editorial": "pick"})
    merged = sources.dedupe(ax + mag)
    squeeze = [p for p in merged if p["title"].startswith("Spin squeezing")]
    assert len(squeeze) == 1
    assert squeeze[0]["source"] == "Physics Magazine"  # higher quality copy kept
    assert squeeze[0]["arxiv_id"] == "2501.01234"  # identifier carried over


def test_keyword_scoring_and_lanes():
    profile = run.load_profile()
    ax = sources.parse_arxiv(ARXIV, {"name": "arXiv", "quality": 0.2})
    pasta = sources.parse_feed(RSS2, {"name": "x", "quality": 1.0})[1]
    scored = run.prescore(ax + [pasta], profile)
    lanes = {p["title"][:13]: p["lane"] for p in scored}
    assert lanes["Spin squeezin"] == "research"
    assert lanes["Logical qubit"] == "world"
    assert all("pasta" not in p["title"].lower() for p in scored)


def test_pick_one_per_lane_then_fill():
    profile = run.load_profile()
    cands = [
        {"id": "a", "lane": "research", "prescore": 10},
        {"id": "b", "lane": "research", "prescore": 9},
        {"id": "c", "lane": "world", "prescore": 5},
        {"id": "d", "lane": "research", "prescore": 8},
    ]
    picks = run.pick(cands, profile, 3)
    assert [p["id"] for p in picks] == ["a", "c", "b"]


def test_arxiv_html_extraction(monkeypatch):
    body = "<p>" + ("The spins couple collectively to the cavity mode. " * 60) + "</p>"
    page = f"""<html><body><nav>menu</nav><h2>Introduction</h2>{body}
      <figure><img src="x1.png"><figcaption>Figure 1: Schematic of the setup.</figcaption></figure>
      <p>Energy <math alttext="E=\\hbar\\omega"><mi>E</mi></math> here.</p>
      <section class="ltx_bibliography"><p>[1] Some reference</p></section></body></html>"""
    monkeypatch.setattr(fulltext, "fetch_url", lambda *a, **k: page.encode())
    out = fulltext.arxiv_fulltext("2501.01234")
    assert out["basis"] == "full text"
    assert out["figures"][0]["src"] == "https://arxiv.org/html/2501.01234/x1.png"
    assert "Schematic" in out["figures"][0]["caption"]
    assert "$E=\\hbar\\omega$" in out["text"]
    assert "Some reference" not in out["text"]
    assert "menu" not in out["text"]


def test_parse_json_tolerates_fences():
    assert llm.parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.parse_json('Sure! {"a": 2} hope that helps') == {"a": 2}


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "DATA", tmp_path / "data")
    monkeypatch.setattr(run, "STATE", tmp_path / "state")
    monkeypatch.setattr(run, "FEEDBACK", tmp_path / "feedback")
    monkeypatch.setattr(run.time, "sleep", lambda s: None)

    def fake_fetch(src):
        if src["kind"] == "arxiv":
            return sources.parse_arxiv(ARXIV, src)
        if "physics.xml" in src["url"]:
            return sources.parse_feed(RSS2, src)
        if "prl.xml" in src["url"]:
            return sources.parse_feed(RDF, src)
        return []

    monkeypatch.setattr(run, "fetch_source", fake_fetch)
    monkeypatch.setattr(run, "find_arxiv_by_title", lambda t: "")
    return tmp_path


def read_cards(tmp_path):
    index = json.loads((tmp_path / "data" / "index.json").read_text())
    out = []
    for m in index["months"]:
        out += json.loads((tmp_path / "data" / f"cards-{m}.json").read_text())
    return out


def test_end_to_end_without_llm(sandbox, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert run.main(["--date", "2025-01-06"]) == 0
    cards = read_cards(sandbox)
    assert len(cards) == 3
    assert {c["lane"] for c in cards} == {"research", "field", "world"}
    assert all(c["deep"] is None and c["date"] == "2025-01-06" for c in cards)

    # Running again the same day adds nothing; the next day never repeats a paper.
    assert run.main(["--date", "2025-01-06"]) == 0
    assert len(read_cards(sandbox)) == 3
    assert run.main(["--date", "2025-01-07"]) == 0
    assert len(read_cards(sandbox)) == 3


def test_end_to_end_with_fake_llm(sandbox, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(run, "arxiv_fulltext", lambda i: {
        "text": PAPER_TEXT,
        "figures": [{"src": "https://arxiv.org/html/x/x1.png", "caption": "Fidelity versus time"},
                    {"src": "https://arxiv.org/html/x/x2.png", "caption": "Experimental setup"}],
        "basis": "full text"})
    monkeypatch.setattr(figures, "fetch_url", lambda *a, **k: b"\x89PNG fake")
    calls = []

    def fake_llm(system, prompt, temperature=0.4, retries=4, images=None, **kw_tier):
        calls.append(system)
        if system == figures.SYSTEM:
            assert len(images) == 2 and kw_tier.get("tier") == "lite"
            return {"paper_kind": "experiment", "figure": 1, "figure_kind": "setup", "why": "w"}
        if system == run.prompts.RERANK_SYSTEM:
            ids = [json.loads(line)["id"] for line in prompt.split("Candidates:\n")[1].split("\n\nReturn:")[0].splitlines()]
            return {"ratings": [{"id": i, "relevance": 8, "substance": 7, "story": 6, "lane": "field", "reason": "ok"} for i in ids]}
        return dict(GOOD_CARD, patterns=[{"problem": "P", "method": "M"}, {"bad": 1}])

    monkeypatch.setattr(run.llm, "complete_json", fake_llm)
    assert run.main(["--date", "2025-01-06"]) == 0
    cards = read_cards(sandbox)
    assert len(cards) == 3
    c = cards[0]
    assert c["hook"] == "A hook" and c["basis"] == "full text"
    assert c["grounding"]["quotes_verified"] == c["grounding"]["quotes_total"] - 1  # the invented paragraph
    assert len(c["story"]) == 2 and c["deep"]["results"]["quotes"]
    assert c["image"] == "https://arxiv.org/html/x/x2.png"
    assert c["paper_kind"] == "experiment" and c["figure_checked"]
    assert c["published"] == "2025-01"
    assert c["patterns"] == [{"problem": "P", "method": "M"}]
    assert c["quiz"]["answer"] == 2
    assert calls.count(run.prompts.RERANK_SYSTEM) == 1
    # ratings are cached so the next run doesn't re-rate the same papers
    assert json.loads((sandbox / "state" / "ratings.json").read_text())


def test_empty_model_env_uses_default(monkeypatch):
    # GitHub Actions passes an unset repository variable as "", which broke the first live run.
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "")
    monkeypatch.setattr(llm, "_resolved", {})
    assert llm.model_name() == llm.DEFAULT_GEMINI_MODEL
    assert llm.model_name("lite") == llm.DEFAULT_GEMINI_LITE_MODEL


def test_gemini_404_switches_to_available_model(monkeypatch):
    import io
    import urllib.error
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setenv("GEMINI_MODEL", "retired-model")
    monkeypatch.setattr(llm, "_resolved", {})
    monkeypatch.setattr(llm, "_pick_available_gemini_model", lambda tier="main": "gemini-9-flash")
    used = []

    def fake_call(system, prompt, temperature, images=None):
        used.append(llm.model_name())
        if llm.model_name() == "retired-model":
            raise urllib.error.HTTPError("u", 404, "nf", {}, io.BytesIO(b""))
        return '{"ok": true}'

    monkeypatch.setattr(llm, "_call_gemini", fake_call)
    assert llm.complete_json("s", "p") == {"ok": True}
    assert used == ["retired-model", "gemini-9-flash"]


def test_abstract_only_cards_are_rewritten_later(sandbox, monkeypatch):
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    run.main(["--date", "2025-01-06"])
    assert all(c["deep"] is None for c in read_cards(sandbox))

    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(run, "arxiv_fulltext", lambda i: {"text": PAPER_TEXT, "figures": [], "basis": "full text"})
    monkeypatch.setattr(run, "find_arxiv_via_openalex", lambda d: "")
    monkeypatch.setattr(run.llm, "complete_json", lambda *a, **k: dict(GOOD_CARD, ratings=[], figure=-1))
    run.main(["--date", "2025-01-06"])
    cards = read_cards(sandbox)
    assert len(cards) == 3
    assert all(c["date"] == "2025-01-06" and c["rewrites"] == 1 for c in cards)
    with_text = [c for c in cards if c["arxiv_id"]]
    assert len(with_text) == 2 and all(c["hook"] == "A hook" and c["deep"] for c in with_text)
    # the PRL paper has no arXiv version: its quotes can't match the abstract, so the abstract is shown
    prl = next(c for c in cards if not c["arxiv_id"])
    assert prl["story_is_abstract"] and prl["deep"] is None


def test_protocol_relative_image_gets_https():
    p = sources.make_paper(title="t", image="//cdn.journals.aps.org/x.png")
    assert p["image"] == "https://cdn.journals.aps.org/x.png"


def test_caption_fallback_prefers_schematics_and_rejects_plots():
    figs = [{"src": "a.png", "caption": "Logical error rate versus code distance."},
            {"src": "b.png", "caption": "Schematic of the experimental setup: NV ensemble in a cavity."},
            {"src": "c.png", "caption": "Histogram of outcomes."}]
    assert figures.choose_by_caption(figs) == 1
    assert figures.choose_by_caption([figs[0], figs[2]]) == -1


def test_no_suitable_figure_keeps_journal_image_else_generated_art(monkeypatch):
    monkeypatch.setattr(run, "choose_figure", lambda *a: {"index": -1, "paper_kind": "theory", "figure_kind": "", "method": "vision"})
    card = {"title": "t", "abstract": "", "feed_image": "https://cdn.journals.aps.org/k.png", "image": "x"}
    run.apply_figure(card, [{"src": "plot.png", "caption": "plot"}])
    assert card["image"] == "https://cdn.journals.aps.org/k.png"
    card = {"title": "t", "abstract": "", "feed_image": "", "image": "x"}
    run.apply_figure(card, [{"src": "plot.png", "caption": "plot"}])
    assert card["image"] == ""


def test_published_month():
    assert run.published_month({"published": "2026-12-30T10:00:00+00:00"}) == "2026-12"
    assert run.published_month({"published": "", "arxiv_id": "2612.49084"}) == "2026-12"
    assert run.published_month({"published": "", "arxiv_id": ""}) == ""


def _fb(tmp_path, name, **kw):
    d = tmp_path / "feedback"
    d.mkdir(exist_ok=True)
    (d / name).write_text(json.dumps(kw))
    return d


def _card(cid, day, tags, title="t"):
    return {"id": cid, "date": day, "lane": "field", "title": title, "abstract": "", "tags": tags}


def test_taste_needs_two_cards_and_forgets(tmp_path):
    profile = run.load_profile()
    today = date(2026, 6, 1)
    cards = [_card("a", "2026-05-30", ["Twirling"]), _card("b", "2026-05-25", ["twirling", "NMR"]),
             _card("c", "2026-05-20", ["solar cells"]), _card("old1", "2025-06-01", ["photonics"]),
             _card("old2", "2025-06-02", ["photonics"])]
    fb = _fb(tmp_path, "dev-1.json", updated="2026-05-31", reactions={"a": "fire", "b": "mind", "c": "meh", "old1": "fire", "old2": "fire"})
    t = taste.update(cards, profile, fb, {}, today)
    assert t["terms"]["twirling"] > 0          # two cards agree
    assert "solar cells" not in t["terms"]     # one stray 😴 doesn't count
    assert "photonics" not in t["terms"]       # older than 180 days: forgotten
    assert "nmr" not in t["terms"]             # appears on one card only


def test_taste_bonus_is_capped_and_newest_device_wins(tmp_path):
    fb = _fb(tmp_path, "dev-old.json", updated="2026-01-01", reactions={"a": "fire"})
    _fb(tmp_path, "dev-new.json", updated="2026-02-01", reactions={"a": "meh"})
    assert taste.load_feedback(fb)["a"] == -1.0
    t = {"terms": {"twirling": 9.0, "spin": 9.0}}
    assert taste.bonus({"title": "twirling spin", "abstract": ""}, t) == taste.MAX_BONUS


def test_taste_notes_rewritten_weekly_from_bounded_window(tmp_path, monkeypatch):
    profile = run.load_profile()
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = {}

    def fake(system, prompt, **kw):
        seen["prompt"] = prompt
        return {"summary": "Likes symmetry methods.", "likes": ["symmetry"], "dislikes": []}

    monkeypatch.setattr(taste.llm, "complete_json", fake)
    cards = [_card(f"c{i}", f"2026-05-{10 + i:02d}", ["x"], title=f"Paper {i}") for i in range(8)]
    cards.append(_card("ancient", "2026-01-01", ["x"], title="Ancient paper"))
    fb = _fb(tmp_path, "d.json", updated="2026-05-31", reactions={c["id"]: "fire" for c in cards})
    t = taste.update(cards, profile, fb, {}, date(2026, 6, 1))
    assert t["notes"]["summary"] == "Likes symmetry methods." and t["notes_updated"] == "2026-06-01"
    assert "Ancient paper" not in seen["prompt"]  # only the last 60 days are shown to the model
    seen.clear()
    t2 = taste.update(cards, profile, fb, t, date(2026, 6, 3))  # within a week: no rewrite
    assert not seen and t2["notes"] == t["notes"]


def test_grounding_drops_unsupported_parts_and_unknown_numbers():
    import grounding
    out = {
        "hook": "Squeezing reaches 9.9 dB", "hook_quotes": ["We observe 3.2 dB of spin squeezing"],
        "story": [{"text": "They reach 3.2 dB. Some say 45 dB is possible.", "quotes": ["We observe 3.2 dB of spin squeezing"]},
                  {"text": "Made up.", "quotes": ["the authors used a quantum computer"]}],
        "deep": {"problem": {"text": "p", "quotes": []},
                 "results": {"text": "About 3.20 dB, roughly 3 dB.", "quotes": ["3.2 dB of spin squeezing below the standard"]},
                 "claims": [{"claim": "c", "quote": "spin squeezing below the standard quantum limit"},
                            {"claim": "fake", "quote": "we prove the Riemann hypothesis in passing"}],
                 "methods": [{"name": "HP", "quotes": ["Holstein-Primakoff approximation to map the collective spin"]},
                             {"name": "Invented", "quotes": ["we use density matrix renormalization group"]}],
                 "background": "General context.", "why_you": "opinion"},
    }
    card, rep = grounding.verify_card(out, PAPER_TEXT, "Title")
    assert card["hook"] == "Title"                     # 9.9 dB is not in the paper -> safe fallback
    assert [p["text"] for p in card["story"]] == ["They reach 3.2 dB."]
    assert "problem" not in card["deep"]               # no quotes
    assert card["deep"]["results"]["text"].startswith("About 3.20 dB")  # rounding/format allowed
    assert [c["claim"] for c in card["deep"]["claims"]] == ["c"]
    assert [m["name"] for m in card["deep"]["methods"]] == ["HP"]
    assert card["deep"]["background"] == "General context."
    assert rep.numbers_removed == 2 and not grounding.passes(card)


def test_quote_matching_tolerates_formatting_but_not_edits():
    import grounding
    idx = grounding.PaperIndex("We use a Holstein–Primakoff\napproximation to map the collective spin onto a bosonic mode.")
    assert idx.has_quote("We use a Holstein-Primakoff approximation to map the collective spin")
    assert not idx.has_quote("We use a Schwinger boson approximation to map the collective spin")
    assert not idx.has_quote("bosonic mode")  # too short to count as evidence


def test_card_retries_once_then_falls_back_to_abstract(sandbox, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.setattr(run, "arxiv_fulltext", lambda i: {"text": PAPER_TEXT, "figures": [], "basis": "full text"})
    prompts_seen = []

    def bad_llm(system, prompt, **kw):
        if system == run.prompts.CARD_SYSTEM:
            prompts_seen.append(prompt)
        return {"hook": "h", "hook_quotes": [], "story": [{"text": "x", "quotes": ["not in the paper at all, no"]}], "deep": {}, "ratings": []}

    monkeypatch.setattr(run.llm, "complete_json", bad_llm)
    paper = sources.parse_arxiv(ARXIV, {"name": "arXiv", "quality": 0.2})[0]
    paper["lane"] = "research"
    card = run.build_card(paper, run.load_profile(), date(2025, 1, 6), [], {"text": PAPER_TEXT, "figures": [], "arxiv_id": "x"})
    assert len(prompts_seen) == 2 and "do NOT appear in the paper" in prompts_seen[1]
    assert card["story_is_abstract"] and card["story"] == paper["abstract"] and card["deep"] is None


def test_preprint_status_from_arxiv_metadata():
    ax = sources.parse_arxiv(ARXIV, {"name": "arXiv", "quality": 0.2})
    assert ax[0]["status"] == "peer-reviewed"  # has a journal DOI
    assert ax[1]["status"] == "preprint"


def test_guess_status_for_old_cards():
    assert run._guess_status({"source": "PRX Quantum"}) == "peer-reviewed"
    assert run._guess_status({"source": "arXiv quant-ph", "doi": ""}) == "preprint"
    assert run._guess_status({"source": "arXiv quant-ph", "doi": "10.1103/x"}) == "peer-reviewed"


# ---------- follow: seeds, people, requests ----------
import follow as follow_mod  # noqa: E402
import openalex  # noqa: E402


def _work(wid, title, refs=(), doi="", arxiv="", authors=("A. One", "B. Two"), author_ids=("A1", "A2"), date_="2025-01-05"):
    return {
        "id": f"https://openalex.org/{wid}", "title": title, "publication_date": date_, "publication_year": 2025,
        "doi": f"https://doi.org/{doi}" if doi else None, "type": "article",
        "abstract_inverted_index": {"We": [0], "study": [1], "dipolar": [2], "fields.": [3]},
        "referenced_works": [f"https://openalex.org/{r}" for r in refs],
        "primary_location": {"source": {"display_name": "J. Chem. Phys."},
                             "landing_page_url": f"https://arxiv.org/abs/{arxiv}" if arxiv else ""},
        "authorships": [{"author": {"id": f"https://openalex.org/{i}", "display_name": n}} for n, i in zip(authors, author_ids)],
        "keywords": [{"display_name": "Distant dipolar field"}], "topics": [{"display_name": "NMR spectroscopy"}],
    }


def test_parse_identifier_variants():
    assert openalex.parse_identifier("https://arxiv.org/abs/2401.01234v3") == "arxiv:2401.01234"
    assert openalex.parse_identifier("2401.01234") == "arxiv:2401.01234"
    assert openalex.parse_identifier("https://doi.org/10.1063/1.478343") == "doi:10.1063/1.478343"
    assert openalex.parse_identifier("10.48550/arXiv.2401.01234") == "arxiv:2401.01234"
    assert openalex.parse_identifier("hello") == ""


def test_seed_fades_over_six_months():
    today = date(2026, 7, 1)
    assert follow_mod.seed_weight({"added": "2026-07-01"}, today) == 1.0
    assert abs(follow_mod.seed_weight({"added": "2026-04-02"}, today) - 0.5) < 0.01
    assert follow_mod.seed_weight({"added": "2025-12-01"}, today) == 0.0


def test_citing_candidates_mark_which_seed(monkeypatch):
    seeds = [{"openalex_id": "W1", "title": "Jeener 1999", "weight": 0.8, "keywords": []}]
    monkeypatch.setattr(openalex, "citing_works", lambda ids, since: [
        _work("W9", "New distant dipolar field paper", refs=["W1"], arxiv="2501.05555"),
        _work("W8", "Unrelated", refs=["W7"])])
    got = follow_mod.citing_candidates(seeds, date(2025, 1, 10), log=lambda *a: None)
    assert len(got) == 1 and got[0]["seed_cites"] == ["Jeener 1999"] and got[0]["seed_weight"] == 0.8
    assert got[0]["arxiv_id"] == "2501.05555" and got[0]["abstract"] == "We study dipolar fields."


def test_seed_citing_paper_goes_to_research_lane_even_without_keywords():
    profile = run.load_profile()
    p = sources.make_paper(title="A paper with no profile words", abstract="Nothing matching.", quality=0.5)
    p["seed_cites"], p["seed_weight"] = ["Jeener 1999"], 1.0
    scored = run.prescore([p], profile)
    assert scored and scored[0]["lane"] == "research" and scored[0]["prescore"] >= follow_mod.SEED_CITE_BONUS


def test_people_positions_and_feed_boost(monkeypatch):
    monkeypatch.setattr(openalex, "author_works", lambda aid, since: [
        _work("W5", "Last-author paper", doi="10.1/x", author_ids=("A9", "A1")),
        _work("W6", "Middle-author paper", doi="10.1/y", authors=("x", "y", "z"), author_ids=("A9", "A1", "A3"))])
    data = follow_mod.people_papers({"people": [{"openalex_id": "A1", "name": "Warren"}]}, date(2025, 2, 1), log=lambda *a: None)
    works = data["people"][0]["works"]
    assert [w["position"] for w in works] == ["last", "middle"]
    assert follow_mod.people_ids(data) == {"doi:10.1/x"}  # only first/last-author papers boost the feed


def test_follow_stage_resolves_seeds_and_writes_requested_card(sandbox, monkeypatch):
    fb = sandbox / "feedback"
    fb.mkdir()
    (fb / "follow.json").write_text(json.dumps({
        "seeds": [{"id": "doi:10.1063/1.478343", "added": "2025-01-01"}],
        "people": [],
        "card_requests": [{"openalex_id": "W42", "title": "Requested", "requested": "2025-01-05"}]}))
    monkeypatch.setattr(openalex, "work", lambda i: _work("W1", "Jeener unified derivation"))
    monkeypatch.setattr(openalex, "get", lambda path, params=None: _work("W42", "Requested paper", arxiv="2501.09999"))
    monkeypatch.setattr(openalex, "citing_works", lambda ids, since: [])
    for k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER"):
        monkeypatch.delenv(k, raising=False)
    run.main(["--date", "2025-01-06"])
    cards = read_cards(sandbox)
    req = [c for c in cards if c["lane"] == "requested"]
    assert len(req) == 1 and req[0]["request_id"] == "W42" and req[0]["lane_label"] == "You asked for this"
    assert len([c for c in cards if c["lane"] != "requested"]) == 3  # requests don't use up the daily 3
    seeds = json.loads((sandbox / "state" / "seeds.json").read_text())
    assert seeds["doi:10.1063/1.478343"]["keywords"] == ["distant dipolar field", "nmr spectroscopy"]
    run.main(["--date", "2025-01-07"])
    assert len([c for c in read_cards(sandbox) if c["lane"] == "requested"]) == 1  # not written twice
