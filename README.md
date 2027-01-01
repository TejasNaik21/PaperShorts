# PaperShorts

Three short paper stories a day, picked for my research interests, in an Inshorts-style feed.
Each card is a 2-minute story. **Go deeper** opens the full breakdown: the problem, why it was
hard, key idea, methods (with "reach for it when…"), results, claimed vs. shown, assumptions,
limitations, why it matters to me, jargon and where to start reading.

## Features

- **Daily feed of 3 cards**, one per lane when possible: *Close to your work*, *Your field*, *Wider quantum world*.
- **Missed cards carry over.** Unread cards from earlier days stay in the feed (marked "Missed · Tue") for 14 days, then live in the archive.
- **Read / unread** per card (opening "Go deeper" marks it read; this can be turned off).
- **Guess the method**: a quick quiz on each card. You see the problem and pick the approach before you're told.
- **Method atlas** builds a "problem type → method" map from every card. Browse it by problem or by method.
- **Weekend queue (🔖)** for papers worth a proper read.
- Reactions (🔥 🤯 😴) that tune future picks, streak, 4-week activity heatmap, archive search.
- Publication month on every card, and "Why you're seeing this" in the deep view.
- Keyboard: ↑/↓ or j/k, Enter, r, s, Esc.
- Reading state is stored in the browser and, with sync on, in `feedback/`. Export/Import is on the **You** tab.

## Follow tab: seed papers and people

Both are saved to `feedback/follow.json` through the same GitHub token as reactions, and the
06:30 UTC run uses them. None of this uses Gemini; lookups go to [OpenAlex](https://openalex.org).

**Seed papers** (paste an arXiv link or DOI, or tap 🌱 on any card):
- New papers that **cite** a seed (last 45 days) join the candidate pool with a strong boost and go
  to "Close to your work", even if they match no keywords.
- The seed's OpenAlex keywords and topics boost matching papers, and the reranker is told which
  papers you marked as relevant.
- A seed counts fully when added and **fades linearly to zero over 6 months**. Renew or remove it
  on the Follow tab.
- Paywalled seeds are fine: only metadata and citation links are needed.

**People** (up to 5, searched by name, then pick the right person):
- The Follow tab lists their papers from the last 120 days, first/last-author only by default.
- Their first/last-author papers get a boost in the daily feed.
- **✦ Make a card** on any paper queues it; the next run writes a quote-checked card marked
  "You asked for this" (at most 2 per run, in addition to the daily 3).

## Models

- Gemini **Flash** picks papers and writes cards (and the weekly taste note).
- Gemini **Flash-Lite** chooses cover figures (a mechanical job with far higher free limits).
- Override with the repository variables `GEMINI_MODEL` and `GEMINI_LITE_MODEL`.
- Optional `OPENALEX_API_KEY` secret raises OpenAlex's free daily allowance; not needed at this volume.

## No made-up content

Papers are **selected** from titles and abstracts, but cards are **written** only from the paper:

- The model must attach exact quotes from the paper to every factual part (story paragraphs,
  problem, why it was hard, key idea, methods, results, claims, assumptions, limitations).
- `pipeline/grounding.py` checks every quote against the paper text with plain string matching
  (no LLM). Parts whose quotes aren't found are deleted. Sentences with numbers that don't appear
  in the paper are deleted (rounding is allowed).
- If too little survives, the model gets one retry and is told which quotes failed. If that also
  fails, the card shows the abstract verbatim.
- Cards are written from the full text: if a pick has no readable full text (arXiv HTML, found
  directly, via OpenAlex or by title), the next-best paper in the same lane is used. Abstract-only
  cards get a story but no deep dive.
- In the app, tap ❝ under any part to see its source sentences. Parts that are not from the paper
  are labelled: *background*, *opinion*, *explanation*, *general pattern*, *general definitions*.
- Every card shows **Preprint** or **Peer-reviewed**.

## Cover images

- Experimental papers: the figure showing the setup, apparatus or a schematic of it.
- Theory and numerics: a pictorial diagram (schematic, level diagram, circuit, concept sketch).
- Data plots are never used. Gemini looks at the paper's figures (not just captions) to decide;
  without it, caption keywords decide.
- If the paper has no suitable figure, the journal's own feed image is used when there is one
  (APS key images), and only then generated art.

## Learning from your reactions

Turn on **You → Send reactions to the pipeline** (one-time setup below). Each reaction or save is
written to `feedback/<device>.json` in this repo, and every daily run recomputes
`site/data/taste.json` from scratch:

- 🔥 +1, 🤯 +0.8, 🔖 +0.6, 😴 −1, applied to the card's tags and the profile keywords it mentions.
- A topic counts only after reactions on **2 or more cards**, so one stray tap can't derail the feed.
- Reactions fade with a **45-day half-life** and are dropped after **180 days**.
- The learned bonus is capped; `profile.toml` stays the anchor and the three lanes keep variety.
- Once a week the model rewrites a short taste note (≤80 words) from the previous note plus the
  last 60 days of reactions only. Preferences survive only while new reactions keep confirming them.

Every LLM call starts fresh with a bounded input (profile, taste note, 24 candidates, one paper),
so nothing builds up over time. The You tab shows what has been learned.

**Token setup (once per browser):** GitHub → Settings → Developer settings → Personal access
tokens → **Fine-grained tokens** → Generate new token. Repository access: *Only select
repositories* → PaperShorts. Permissions: **Contents: Read and write** (nothing else). Paste it on
the You tab and click Connect. The token is stored only in that browser.

## How cards are made

`pipeline/run.py` runs once a day:

1. Fetches APS Physics Magazine, PRL, PRX Quantum, Nature, Nature Physics, npj QI and arXiv quant-ph / physics.atom-ph.
2. Merges duplicates (DOI, arXiv ID, title) and drops papers already shown.
3. Scores each paper against the keyword lanes in `profile.toml`, with a bonus for curated sources.
4. An LLM reranks the top 24 for relevance, substance (penalizing vague or hype-heavy abstracts) and how well the story can be told.
5. For each pick it fetches the arXiv HTML full text and figures, then writes the card. If no LLM key is set, cards show the abstract only.

That is about 4 LLM calls a day, well inside free-tier limits.

## Setup

Get a free Gemini API key at https://aistudio.google.com/apikey.

**Local run**
```bash
export GEMINI_API_KEY=...
python pipeline/run.py --dry-run   # see what would be picked
python pipeline/run.py             # write today's cards
cd site && python -m http.server 8000   # open http://localhost:8000
```

**Automatic (GitHub)**
1. Push this folder as a GitHub repo.
2. Settings → Secrets and variables → Actions → add secret `GEMINI_API_KEY`.
   Optional variable `GEMINI_MODEL` (default `gemini-flash-latest`; if a model name stops working, the pipeline picks an available Flash model).
3. Settings → Pages → Source: **GitHub Actions**.
4. Actions → *Daily cards* → *Run workflow* once. It then runs every day at 06:30 UTC.

Other free providers with OpenAI-compatible endpoints (Groq, OpenRouter, GitHub Models) work too.
See `pipeline/llm.py`.

## Tuning

Edit `profile.toml`: keywords and weights per lane, sources, cards per day. The `about` text is
what the LLM uses to judge relevance and write the "why this matters to you" section.
Prompts live in `pipeline/prompts.py`.

## Tests

```bash
python -m pytest -q
```

The demo cards in `site/data/demo.json` are shown only until the first real cards exist.
Kiro wrote them from memory to show the format.
