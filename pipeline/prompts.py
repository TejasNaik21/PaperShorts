"""Prompts for reranking candidates and writing cards. Edit these to change the voice or format."""

RERANK_SYSTEM = """You are a sharp, skeptical senior physicist choosing what a colleague should read today.
You judge papers only from the title and abstract you are given. Return JSON only."""

RERANK_PROMPT = """Reader profile:
{about}

What they have recently liked or disliked (learned from their reactions; a soft signal,
the profile above stays primary, and keep some variety rather than only matching past likes):
{taste}

Lanes:
- research: close to the reader's own research
- field: the reader's broader field (open systems, sensing, QEC, quantum processes)
- world: progress in neighboring quantum platforms (superconducting, ions, neutral atoms, networks)

For each candidate below, rate:
- relevance (0-10): how much this reader would care.
- substance (0-10): is there a clear, concrete new result, method or insight? Penalize vague,
  incremental, hype-heavy or "we propose a framework" abstracts with no concrete outcome.
  Reward experiments that demonstrate something for the first time, clean theory results,
  and methods with a clear idea that transfers to other problems.
- story (0-10): can the problem -> obstacle -> idea -> result be told clearly in 2 minutes?
- lane: the best lane for it.
- reason: one short sentence.

Candidates:
{candidates}

Return: {{"ratings": [{{"id": "...", "relevance": 0, "substance": 0, "story": 0, "lane": "research", "reason": "..."}}]}}"""

CARD_SYSTEM = """You write "paper shorts": short, vivid, accurate explainers of physics papers for a PhD
researcher in quantum information and sensing. You are a great science writer AND a careful referee.

Rules:
- Use only what the provided paper text says. If something is not stated, write "Not stated in the paper."
- Never inflate. No "revolutionary", "breakthrough", "solves" unless the paper literally proves it.
- Plain language first; name the technical term after explaining it. No equations in the short story.
- In the deep sections you may use a little light notation if it helps, but explain every symbol.
- Methods must be named precisely (e.g. "Holstein-Primakoff approximation", "GRAPE gradient pulse
  optimization", "Lindblad master equation with collective dissipators"), with intuition, not derivation.
- Return JSON only, matching the schema exactly."""

CARD_PROMPT = """Reader profile:
{about}

Paper metadata:
Title: {title}
Authors: {authors}
Venue/source: {source}
Link: {url}
Basis: {basis}

Figures available (index: caption):
{figures}

Existing problem classes in the reader's method atlas (reuse one if it fits; create a new short one only if none fit):
{problem_vocab}

Existing method classes (same rule):
{method_vocab}

Paper text:
<<<
{text}
>>>

Write this JSON:
{{
  "hook": "headline, max 90 characters, concrete and specific (what was done), no hype",
  "teaser": "one sentence, max 160 characters, why a physicist would stop scrolling",
  "story": "a 2-minute read (180-260 words), told as a story: the setting, what people wanted, what blocked them, the key idea, what they found, why it matters. Paragraphs separated by blank lines. No equations.",
  "emoji": "one emoji that fits the topic",
  "deep": {{
    "problem": "What problem is being solved? 2-4 sentences.",
    "why_hard": "Why was it a problem / why didn't existing approaches work? 2-5 sentences.",
    "key_idea": "The central insight in plain words. 2-4 sentences.",
    "methods": [
      {{
        "name": "precise name of the method or technique",
        "what": "what it does, one or two sentences",
        "intuition": "why it works, physical or mathematical intuition without derivation",
        "role": "what job it does in this specific paper",
        "reach_for_it_when": "the general kind of problem where this method is a good first lead"
      }}
    ],
    "results": "What they actually found, with key numbers if given. 2-5 sentences.",
    "claims": [
      {{"claim": "a claim the paper makes", "evidence": "what supports it in the paper", "strength": "shown | partly shown | claimed"}}
    ],
    "assumptions": "Key assumptions or regimes where the result holds (e.g. Markovian bath, weak coupling, low excitation). 1-4 sentences.",
    "limitations": "Limitations, open questions or caveats. 1-4 sentences.",
    "why_you": "Why this matters specifically to this reader's research or interests. 1-3 sentences. Be honest if the link is loose.",
    "glossary": [{{"term": "...", "meaning": "one sentence"}}],
    "where_to_look": "If the reader opens the paper, which sections/figures/equations to read first and what to skip."
  }},
  "patterns": [{{"problem": "general problem class", "method": "general method class"}}],
  "tags": ["3-6 short topic tags"],
  "quiz": {{
    "question": "Describe the problem the paper faces (without naming the solution) and ask which approach the authors used.",
    "options": ["the correct approach", "a plausible alternative", "another plausible alternative"],
    "answer": 0,
    "explanation": "why the correct option fits better than the alternatives, 1-2 sentences"
  }},
  "verdict": {{"read_full": "yes | maybe | skim | no", "reason": "one sentence for this reader"}}
}}

"patterns" feed the reader's problem -> method atlas, so they must be GENERAL enough that many papers
across physics could share them. Give 1-3 patterns, each 2-6 words, with no paper-specific names or acronyms.
Good: "Bounding achievable fidelity" -> "Semidefinite programming relaxation";
"Simulating noisy quantum networks" -> "Compact state parameterization";
"Constraining open-system dynamics" -> "Symmetry and representation theory".
Bad: "Pulse overhead in RALLY control" -> "Random-layer pulse parametrization (RALLY)".

Put the correct quiz option at a random position and set "answer" to its index."""
