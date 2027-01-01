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

import base64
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


DEFAULT_GEMINI_MODEL = "gemini-flash-latest"  # alias that Google keeps pointed at the current Flash model
DEFAULT_GEMINI_LITE_MODEL = "gemini-flash-lite-latest"
# Two tiers: "main" (Flash) picks papers and writes cards; "lite" (Flash-Lite, far higher free
# limits) does mechanical jobs such as choosing a cover figure.
_resolved: dict[str, str] = {}
_current_tier = "main"


def _env(name: str, default: str) -> str:
    # GitHub Actions passes unset variables as empty strings, so treat "" as unset.
    return (os.environ.get(name) or "").strip() or default


def model_name(tier: str | None = None) -> str:
    tier = tier or _current_tier
    if provider() == "gemini":
        if tier == "lite":
            return _resolved.get("lite") or _env("GEMINI_LITE_MODEL", DEFAULT_GEMINI_LITE_MODEL)
        return _resolved.get("main") or _env("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    if provider() == "openai":
        return _env("OPENAI_MODEL", "llama-3.3-70b-versatile")
    return "none"


def _pick_available_gemini_model(tier: str = "main") -> str | None:
    """Ask the API which models this key can use and pick a Flash model. Used when the configured one 404s."""
    req = urllib.request.Request(
        "https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
        headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            models = json.loads(resp.read()).get("models", [])
    except Exception:
        return None
    names = [
        m["name"].split("/", 1)[-1] for m in models
        if "generateContent" in m.get("supportedGenerationMethods", [])
    ]
    want_lite = tier == "lite"
    for prefer in (("flash-lite-latest", "flash-lite") if want_lite else ("flash-latest", "flash")):
        cands = sorted((n for n in names if prefer in n and (("lite" in n) == want_lite) and "image" not in n
                        and "tts" not in n and "live" not in n), reverse=True)
        if cands:
            return cands[0]
    return None


def _post(url: str, body: dict, headers: dict, timeout: int = 180) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def _call_gemini(system: str, prompt: str, temperature: float, images: list | None = None) -> str:
    key = os.environ["GEMINI_API_KEY"]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name()}:generateContent"
    parts: list[dict] = []
    for label, mime, data in images or []:
        parts.append({"text": label})
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}})
    parts.append({"text": prompt})
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
    }
    out = _post(url, body, {"x-goog-api-key": key})
    try:
        return "".join(p.get("text", "") for p in out["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError) as err:
        raise LLMError(f"unexpected Gemini response: {str(out)[:300]}") from err


def _call_openai(system: str, prompt: str, temperature: float, images: list | None = None) -> str:
    # Images are ignored here: many free OpenAI-compatible models are text-only.
    key = os.environ["OPENAI_API_KEY"]
    base = _env("OPENAI_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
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


def supports_images() -> bool:
    return provider() == "gemini"


def complete_json(system: str, prompt: str, temperature: float = 0.4, retries: int = 4,
                  images: list | None = None, tier: str = "main") -> dict:
    """Call the configured model and return parsed JSON. Retries on rate limits with backoff.
    images: optional list of (label, mime_type, bytes), sent before the prompt (Gemini only)."""
    global _current_tier
    p = provider()
    if p not in ("gemini", "openai"):
        raise LLMError("no LLM configured")
    _current_tier = tier
    try:
        return _complete(p, system, prompt, temperature, retries, images, tier)
    finally:
        _current_tier = "main"


def _complete(p, system, prompt, temperature, retries, images, tier) -> dict:
    call = _call_gemini if p == "gemini" else _call_openai
    delay = 20.0
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return parse_json(call(system, prompt, temperature, images))
        except urllib.error.HTTPError as err:
            last = err
            detail = err.read()[:300].decode(errors="replace") if hasattr(err, "read") else ""
            if err.code == 404 and p == "gemini" and tier not in _resolved:
                fallback = _pick_available_gemini_model(tier)
                if fallback and fallback != model_name(tier):
                    print(f"model {model_name(tier)!r} not found; switching to {fallback!r}", flush=True)
                    _resolved[tier] = fallback
                    continue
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
