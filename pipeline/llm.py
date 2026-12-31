"""Minimal LLM client for free-tier APIs. No SDK dependencies.

Configure with environment variables:

  Google Gemini (free tier via https://aistudio.google.com/apikey):
    LLM_PROVIDER=gemini  GEMINI_API_KEY=...  [GEMINI_MODEL=gemini-2.5-flash]

  Any OpenAI-compatible endpoint (Groq, OpenRouter, GitHub Models, a local Ollama ...):
    LLM_PROVIDER=openai  OPENAI_API_KEY=...  OPENAI_BASE_URL=https://api.groq.com/openai/v1
    OPENAI_MODEL=llama-3.3-70b-versatile

If LLM_PROVIDER is unset, Gemini is used when GEMINI_API_KEY is present; otherwise
the pipeline runs without an LLM and produces abstract-only cards.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request


class LLMError(RuntimeError):
    pass


def provider() -> str:
    p = os.environ.get("LLM_PROVIDER", "").strip().lower()
    if p:
        return p
    if os.environ.get("GEMINI_API_KEY"):
        return "gemini"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return "none"


def available() -> bool:
    return provider() in ("gemini", "openai")


def model_name() -> str:
    if provider() == "gemini":
        return os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
    if provider() == "openai":
        return os.environ.get("OPENAI_MODEL", "llama-3.3-70b-versatile")
    return "none"


def _post(url: str, body: dict, headers: dict, timeout: int = 180) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _call_gemini(system: str, prompt: str, temperature: float) -> str:
    key = os.environ["GEMINI_API_KEY"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name()}:generateContent"
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    out = _post(url, body, {"x-goog-api-key": key})
    try:
        return "".join(p.get("text", "") for p in out["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as err:
        raise LLMError(f"unexpected Gemini response: {str(out)[:300]}") from err


def _call_openai(system: str, prompt: str, temperature: float) -> str:
    key = os.environ["OPENAI_API_KEY"]
    base = os.environ.get("OPENAI_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
    body = {
        "model": model_name(),
        "temperature": temperature,
        "response_format": {"type": "json_object"},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
    }
    out = _post(f"{base}/chat/completions", body, {"Authorization": f"Bearer {key}"})
    try:
        return out["choices"][0]["message"]["content"]
    except (KeyError, IndexError) as err:
        raise LLMError(f"unexpected response: {str(out)[:300]}") from err


def parse_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start : end + 1])
        raise


def complete_json(system: str, prompt: str, temperature: float = 0.4, retries: int = 4) -> dict:
    """Call the configured model and return parsed JSON. Retries on rate limits with backoff."""
    p = provider()
    if p not in ("gemini", "openai"):
        raise LLMError("no LLM configured")
    call = _call_gemini if p == "gemini" else _call_openai
    delay = 20.0
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return parse_json(call(system, prompt, temperature))
        except urllib.error.HTTPError as err:
            last = err
            detail = err.read()[:300].decode(errors="replace") if hasattr(err, "read") else ""
            if err.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(delay)
                delay *= 2
                continue
            raise LLMError(f"HTTP {err.code}: {detail}") from err
        except (json.JSONDecodeError, LLMError, TimeoutError, urllib.error.URLError) as err:
            last = err
            if attempt < retries:
                time.sleep(5)
                continue
    raise LLMError(f"LLM call failed after retries: {last}")
