"""Prompts for reranking candidates and writing cards. Edit these to change the voice or format."""

RERANK_SYSTEM = """You are a sharp, skeptical senior physicist choosing what a colleague should read today.
You judge papers only from the title and abstract you are given. Return JSON only."""

RERANK_PROMPT = """Reader profile:
{about}

Papers the reader marked as highly relevant to their work ("seed papers"). Candidates that cite
them or work on the same questions are usually very relevant:
{seeds}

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

Some candidates carry "cites_reader_seed_papers" or "by_person_reader_follows"; treat these as strong
hints of relevance, but still judge substance honestly.

Candidates:
{candidates}

Return: {{"ratings": [{{"id": "...", "relevance": 0, "substance": 0, "story": 0, "lane": "research", "reason": "..."}}]}}"""

CARD_SYSTEM = """You write "paper shorts": short, vivid, faithful explainers of physics papers for a PhD
researcher in quantum information and sensing. You are a great science writer AND a careful referee.

Grounding rules (a program checks these; anything that fails is deleted from the card):
- Every factual statement must come from the provided paper text. Paraphrase and explain in simpler
  words, but never add facts, numbers, comparisons or claims that the text does not contain.
- Each factual part has a "quotes" list: 1-3 sentences or phrases copied EXACTLY from the paper text
  (character for character, at least 6 words each, no "..." and no edits) that support it.
- Numbers must appear in the paper exactly as you write them (rounding is allowed).
- If the paper does not say something, leave that field as an empty string. Do not guess.
- General physics knowledge that is not in the paper goes ONLY in "background", which is shown to the
  reader as general context, not as a claim of the paper.
- No hype: no "revolutionary", "breakthrough" or "solves" unless the paper literally says so.
- No equations in the story. In deep sections, light notation is fine if every symbol is explained.
Return JSON only, matching the schema exactly."""

CARD_PROMPT = """Reader profile:
{about}

Paper metadata:
Title: {title}
Authors: {authors}
Venue/source: {source}
Link: {url}
Basis: {basis}

Figures in the paper (index: caption):
{figures}

Existing problem classes in the reader's method atlas (reuse one if it fits; create a new short one only if none fit):
{problem_vocab}

Existing method classes (same rule):
{method_vocab}

Paper text:
<<<
{text}
>>>

Write this JSON. Every "quotes" entry must be copied exactly from the paper text above.
{{
  "hook": "headline, max 90 characters, concrete and specific (what was done), no hype",
  "teaser": "one sentence, max 160 characters, why a physicist would stop scrolling",
  "hook_quotes": ["exact quote supporting the headline and teaser"],
  "story": [
    {{"text": "paragraph 1: the setting and what people wanted", "quotes": ["exact quote"]}},
    {{"text": "paragraph 2: what blocked them", "quotes": ["exact quote"]}},
    {{"text": "paragraph 3: the key idea and what they did", "quotes": ["exact quote"]}},
    {{"text": "paragraph 4: what they found and why it matters", "quotes": ["exact quote"]}}
  ],
  "emoji": "one emoji that fits the topic",
  "deep": {{
    "problem": {{"text": "What problem is being solved? 2-4 sentences.", "quotes": ["..."]}},
    "why_hard": {{"text": "Why was it a problem, according to the paper? 2-5 sentences.", "quotes": ["..."]}},
    "key_idea": {{"text": "The central insight in plain words. 2-4 sentences.", "quotes": ["..."]}},
    "methods": [
      {{
        "name": "precise name of the method or technique as used in the paper",
        "what": "what it does in this paper, one or two sentences",
        "role": "what job it does in this specific paper",
        "intuition": "why it works, explained simply (explanation is allowed here)",
        "reach_for_it_when": "the general kind of problem where this method is a good first lead (a general pattern)",
        "quotes": ["exact quote where the paper uses or describes this method"]
      }}
    ],
    "results": {{"text": "What they actually found, with key numbers if given. 2-5 sentences.", "quotes": ["..."]}},
    "claims": [
      {{"claim": "a claim the paper makes", "evidence": "what supports it in the paper", "strength": "shown | partly shown | claimed", "quote": "exact quote of the claim"}}
    ],
    "assumptions": {{"text": "Assumptions or regimes where the result holds, as stated in the paper.", "quotes": ["..."]}},
    "limitations": {{"text": "Limitations or open questions the paper states.", "quotes": ["..."]}},
    "background": "Optional: 1-3 sentences of general context from your own knowledge that helps a reader outside the subfield. Clearly general, never about this paper's results. Empty string if not needed.",
    "why_you": "Your opinion: why this matters to this reader's research. 1-3 sentences. Be honest if the link is loose.",
    "glossary": [{{"term": "...", "meaning": "one sentence"}}],
    "where_to_look": "Which sections or figures of the paper to read first and what to skip."
  }},
  "patterns": [{{"problem": "general problem class", "method": "general method class"}}],
  "tags": ["3-6 short topic tags"],
  "quiz": {{
    "question": "Describe the problem the paper faces (without naming the solution) and ask which approach the authors used.",
    "options": ["the correct approach", "a plausible alternative", "another plausible alternative"],
    "answer": 0,
    "explanation": "why the correct option fits better than the alternatives, 1-2 sentences"
  }},
  "verdict": {{"read_full": "yes | maybe | skim | no", "reason": "your opinion, one sentence for this reader"}}
}}

"patterns" feed the reader's problem -> method atlas, so they must be GENERAL enough that many papers
across physics could share them. Give 1-3 patterns, each 2-6 words, with no paper-specific names or acronyms.
Good: "Bounding achievable fidelity" -> "Semidefinite programming relaxation";
"Simulating noisy quantum networks" -> "Compact state parameterization";
"Constraining open-system dynamics" -> "Symmetry and representation theory".
Bad: "Pulse overhead in RALLY control" -> "Random-layer pulse parametrization (RALLY)".

The quiz's correct option must be a method from "methods". Put it at a random position and set "answer" to its index."""

CARD_SHORT_PROMPT_NOTE = """
IMPORTANT: only the abstract is available, not the full paper. Write ONLY "hook", "teaser",
"hook_quotes", "story" (2-3 short paragraphs, each with quotes from the abstract), "emoji", "tags"
and "patterns". Set "deep" to null and "quiz" and "verdict" to null. Do not describe methods,
assumptions or limitations that the abstract does not state."""

CARD_RETRY_NOTE = """

Your previous answer had quotes that do NOT appear in the paper text, so those parts were deleted:
{bad}
Copy quotes exactly, character for character, from the paper text. If you can't find a supporting
sentence for something, leave that part out instead of guessing."""
