"""Optional second opinion for ambiguous LinkedIn openings.

The deterministic filter in `sync_jobs.py` handles the clear cases. This module
is only called for employers that land in the "review" band: no whitelist hit,
no LinkedIn verification badge, or a soft red flag in the description.

Free-tier provider fallback order (first configured provider wins):

    Groq -> Cerebras -> Google Gemini -> OpenRouter -> Mistral ->
    GitHub Models -> Together AI -> Hugging Face -> local Ollama

Gemini is deliberately not first: it is the provider that rate-limits most
often in this workspace. Groq and Cerebras are the fastest free tiers, and
OpenRouter has several `:free` models. Every provider is optional; if none is
configured, `classify()` returns None and the deterministic verdict stands.

Keys are read from `.env` (never from the extension, never logged).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

try:
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent.parent / ".env", encoding="utf-8-sig")
except Exception:  # pragma: no cover - dotenv is a project dependency
    pass

ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = ROOT / "logs" / "linkedin_llm.log"

SYSTEM = (
    "You are a conservative job-listing fraud filter for an India-based "
    "entry-level data/business analyst. You reject training institutes, "
    "fee-based placement schemes and fake consultancies. You keep legitimate "
    "MNCs, banks, product companies and verified Indian unicorns. Return only "
    "valid JSON, no prose."
)

PROVIDERS: dict[str, dict[str, Any]] = {
    "nvidia": {
        "label": "NVIDIA NIM",
        "style": "openai",
        "url": "https://integrate.api.nvidia.com/v1/chat/completions",
        "model_env": "NVIDIA_FAST_MODEL",
        "model": "nvidia/nemotron-3.5-lightning-30b-a3b",
        "key_env": "NVIDIA_API_KEY",
        "signup": "https://build.nvidia.com/",
    },
    "groq": {
        "label": "Groq",
        "style": "openai",
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "model_env": "GROQ_MODEL",
        "model": "llama-3.3-70b-versatile",
        "key_env": "GROQ_API_KEY",
        "signup": "https://console.groq.com/keys",
    },
    "cerebras": {
        "label": "Cerebras",
        "style": "openai",
        "url": "https://api.cerebras.ai/v1/chat/completions",
        "model_env": "CEREBRAS_MODEL",
        "model": "llama-3.3-70b",
        "key_env": "CEREBRAS_API_KEY",
        "signup": "https://cloud.cerebras.ai/",
    },
    "gemini": {
        "label": "Google Gemini",
        "style": "gemini",
        "url": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        "model_env": "GEMINI_MODEL",
        "model": "gemini-2.0-flash",
        "key_env": "GEMINI_API_KEY",
        "alt_key_env": "GOOGLE_API_KEY",
        "signup": "https://aistudio.google.com/apikey",
    },
    "openrouter": {
        "label": "OpenRouter",
        "style": "openai",
        "url": "https://openrouter.ai/api/v1/chat/completions",
        "model_env": "OPENROUTER_MODEL",
        "model": "meta-llama/llama-3.3-70b-instruct:free",
        "key_env": "OPENROUTER_API_KEY",
        "signup": "https://openrouter.ai/keys",
    },
    "mistral": {
        "label": "Mistral",
        "style": "openai",
        "url": "https://api.mistral.ai/v1/chat/completions",
        "model_env": "MISTRAL_MODEL",
        "model": "mistral-small-latest",
        "key_env": "MISTRAL_API_KEY",
        "signup": "https://console.mistral.ai/api-keys/",
    },
    "github": {
        "label": "GitHub Models",
        "style": "openai",
        "url": "https://models.inference.ai.azure.com/chat/completions",
        "model_env": "GITHUB_MODELS_MODEL",
        "model": "gpt-4o-mini",
        "key_env": "GITHUB_MODELS_TOKEN",
        "alt_key_env": "GITHUB_TOKEN",
        "signup": "https://github.com/settings/tokens",
    },
    "together": {
        "label": "Together AI",
        "style": "openai",
        "url": "https://api.together.xyz/v1/chat/completions",
        "model_env": "TOGETHER_MODEL",
        "model": "meta-llama/Llama-3.3-70B-Instruct-Turbo-Free",
        "key_env": "TOGETHER_API_KEY",
        "signup": "https://api.together.xyz/settings/api-keys",
    },
    "huggingface": {
        "label": "Hugging Face",
        "style": "openai",
        "url": "https://router.huggingface.co/v1/chat/completions",
        "model_env": "HF_MODEL",
        "model": "meta-llama/Llama-3.3-70B-Instruct",
        "key_env": "HF_TOKEN",
        "signup": "https://huggingface.co/settings/tokens",
    },
    "ollama": {
        "label": "Ollama (local)",
        "style": "ollama",
        "url": "{host}/api/generate",
        "model_env": "OLLAMA_MODEL",
        "model": "llama3.1:8b",
        "key_env": "",
        "signup": "https://ollama.com/download",
    },
}

DEFAULT_ORDER = "nvidia,groq,cerebras,gemini,openrouter,mistral,github,together,huggingface,ollama"
TRUST_LABELS = {
    "verified mnc",
    "established product co.",
    "established product company",
    "verified indian unicorn",
    "verified employer",
    "trusted employer",
    "unverified employer",
    "suspicious",
}

_JSON_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)


def _env(name: str, default: str = "") -> str:
    return (os.getenv(name, default) or "").strip().strip('"').strip("'")


def _key_for(provider: dict[str, Any]) -> str:
    key = _env(provider.get("key_env", "")) if provider.get("key_env") else ""
    if not key and provider.get("alt_key_env"):
        key = _env(provider["alt_key_env"])
    return key


def _model_for(provider: dict[str, Any]) -> str:
    env_name = provider.get("model_env", "")
    return _env(env_name, provider.get("model", "")) if env_name else provider.get("model", "")


def provider_order() -> list[str]:
    raw = _env("LINKEDIN_LLM_ORDER", "")
    if raw:
        order = [p.strip().lower() for p in raw.split(",") if p.strip()]
        return [p for p in order if p in PROVIDERS] or DEFAULT_ORDER.split(",")
    order = DEFAULT_ORDER.split(",")
    # The user's working NVIDIA key is the best free option in this workspace.
    if _env("NVIDIA_API_KEY") and "nvidia" not in order:
        order.insert(0, "nvidia")
    return order


def provider_status() -> list[dict[str, Any]]:
    """Safe to show in the popup: no key material, only configured/not."""
    out = []
    for pid in provider_order():
        p = PROVIDERS[pid]
        key = _key_for(p)
        out.append(
            {
                "id": pid,
                "label": p["label"],
                "model": _model_for(p),
                "configured": bool(key) or p["style"] == "ollama",
                "kind": "local" if p["style"] == "ollama" else "free-tier",
                "signup": p.get("signup", ""),
            }
        )
    return out


def _log(message: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {message}\n")
    except Exception:
        pass


def _parse_json(raw: str) -> dict[str, Any] | None:
    for candidate in (raw, *_JSON_FENCE.findall(raw or "")):
        try:
            value = json.loads(candidate)
            if isinstance(value, dict):
                return value
        except (json.JSONDecodeError, TypeError):
            continue
    start, end = (raw or "").find("{"), (raw or "").rfind("}")
    if 0 <= start < end:
        try:
            value = json.loads(raw[start : end + 1])
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _prompt(job: dict[str, Any]) -> str:
    payload = {
        "title": (job.get("title") or "")[:250],
        "company": (job.get("company") or "")[:200],
        "location": (job.get("location") or "")[:200],
        "work_mode": (job.get("work_mode") or "")[:50],
        "easy_apply": bool(job.get("easy_apply")),
        "company_verified": bool(job.get("company_verified")),
        "employee_count": job.get("employee_count") or 0,
        "followers": job.get("followers") or 0,
        "industry": (job.get("industry") or "")[:150],
        "description": (job.get("description") or "")[:3500],
    }
    return (
        "Classify this LinkedIn job listing.\n\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n\n"
        "Return JSON with exactly these keys:\n"
        '{"verdict":"keep|review|reject",'
        '"trust":"Verified MNC|Established Product Co.|Verified Indian Unicorn|'
        'Verified Employer|Unverified Employer|Suspicious",'
        '"confidence":0-100,"reasons":["short reason"],"red_flags":["short flag"]}\n\n'
        "Rules:\n"
        "- Reject training/placement institutes, 'training cum placement', "
        "'pay after placement', registration/security deposits, fee-based "
        "certification, unpaid internships, commission-only or MLM roles.\n"
        "- Keep well-known MNCs, Fortune 500s, banks, consulting firms, "
        "established product companies and verified Indian unicorns.\n"
        "- An unknown employer with no LinkedIn verification badge and fewer "
        "than 500 employees should be 'review' or 'reject', not 'keep'.\n"
        "- Do not reject a real EdTech product company only because of its "
        "industry (Coursera, Udemy, upGrad, Unacademy, PhysicsWallah, etc.).\n"
        "- Be conservative: a false 'keep' wastes the user's time."
    )


def _strip_thinking(raw: str) -> str:
    text = str(raw or "")
    text = re.sub(r"<think\b[^>]*>.*?</think\s*>", "", text, flags=re.S | re.I)
    if re.search(r"</think\s*>", text, re.I):
        text = text[re.search(r"</think\s*>", text, re.I).end():]
    if re.search(r"<think\b[^>]*>", text, re.I):
        after = text[re.search(r"<think\b[^>]*>", text, re.I).end():]
        hint = re.search(r'\{\s*"(?:verdict|trust)"', after)
        text = after[hint.start():] if hint else ""
    return text.strip()


def _post_openai(pid: str, p: dict[str, Any], key: str, prompt: str, timeout: float) -> str:
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    if pid == "openrouter":
        headers["HTTP-Referer"] = "http://127.0.0.1:8765/"
        headers["X-Title"] = "Jobhunt LinkedIn Opening Harvester"
    if pid == "nvidia":
        # NVIDIA NIM endpoint - uses same OpenAI-compatible format
        # but with specific handling for Nemotron models
        body: dict[str, Any] = {
            "model": _model_for(p),
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 500,
        }
        # Disable thinking for Nemotron 3.5/Ultra models
        if re.search(r"nemotron-3\.5-(?:lightning|super-vl|bolt)|nemotron-3-ultra", body["model"]):
            body["chat_template_kwargs"] = {"enable_thinking": False}
    else:
        body: dict[str, Any] = {
            "model": _model_for(p),
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 500,
            "response_format": {"type": "json_object"},
        }
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(p["url"], headers=headers, json=body)
        # NVIDIA retry without chat_template_kwargs on 400/422
        if pid == "nvidia" and resp.status_code in (400, 422) and "chat_template_kwargs" in body:
            body.pop("chat_template_kwargs", None)
            resp = client.post(p["url"], headers=headers, json=body)
        # Generic retry without response_format on 400/404/422
        if resp.status_code in (400, 404, 422) and "response_format" in body:
            body.pop("response_format", None)
            resp = client.post(p["url"], headers=headers, json=body)
        resp.raise_for_status()
        data = resp.json()
    message = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    # NVIDIA may return reasoning_content instead of content
    if not _strip_thinking(message):
        reason = ((data.get("choices") or [{}])[0].get("message") or {}).get("reasoning_content")
        message = _strip_thinking(str(reason or ""))
    return _strip_thinking(message)


def _post_gemini(p: dict[str, Any], key: str, prompt: str, timeout: float) -> str:
    url = p["url"].format(model=_model_for(p)) + f"?key={key}"
    body = {
        "contents": [{"parts": [{"text": f"{SYSTEM}\n\n{prompt}"}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "maxOutputTokens": 500,
        },
    }
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(url, json=body)
        resp.raise_for_status()
        data = resp.json()
    return str(
        ((data.get("candidates") or [{}])[0].get("content", {}).get("parts") or [{}])[0].get("text")
        or ""
    )


def _post_ollama(p: dict[str, Any], prompt: str, timeout: float) -> str:
    host = _env("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    body = {
        "model": _model_for(p),
        "prompt": prompt,
        "system": SYSTEM,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.1, "num_predict": 500},
    }
    with httpx.Client(timeout=timeout) as client:
        resp = client.post(p["url"].format(host=host), json=body)
        resp.raise_for_status()
        data = resp.json()
    return str(data.get("response") or "")


def _normalise_verdict(parsed: dict[str, Any], pid: str, model: str) -> dict[str, Any] | None:
    verdict = str(parsed.get("verdict") or "").strip().lower()
    if verdict not in {"keep", "review", "reject"}:
        return None
    trust = str(parsed.get("trust") or "").strip()
    if trust.lower() not in TRUST_LABELS:
        trust = "Unverified Employer" if verdict != "reject" else "Suspicious"
    try:
        confidence = max(0, min(100, int(parsed.get("confidence") or 0)))
    except (TypeError, ValueError):
        confidence = 0
    reasons = parsed.get("reasons") if isinstance(parsed.get("reasons"), list) else []
    flags = parsed.get("red_flags") if isinstance(parsed.get("red_flags"), list) else []
    return {
        "verdict": verdict,
        "trust": trust,
        "confidence": confidence,
        "reasons": [str(x)[:220] for x in reasons[:6]],
        "red_flags": [str(x)[:220] for x in flags[:6]],
        "provider": pid,
        "model": model,
    }


def classify(job: dict[str, Any], timeout: float | None = None) -> dict[str, Any] | None:
    """Return the first valid provider verdict, or None if all fail."""
    timeout = timeout or float(_env("LINKEDIN_LLM_TIMEOUT", "25") or 25)
    prompt = _prompt(job)
    errors: list[str] = []
    for pid in provider_order():
        p = PROVIDERS[pid]
        key = _key_for(p)
        if p["style"] != "ollama" and not key:
            continue
        try:
            if p["style"] in ("openai", "nvidia"):
                raw = _post_openai(pid, p, key, prompt, timeout)
            elif p["style"] == "gemini":
                raw = _post_gemini(p, key, prompt, timeout)
            else:
                raw = _post_ollama(p, prompt, timeout)
            parsed = _parse_json(raw)
            if not parsed:
                errors.append(f"{pid}: unparseable response")
                continue
            result = _normalise_verdict(parsed, pid, _model_for(p))
            if result:
                _log(f"{pid} -> {result['verdict']} ({result['trust']})")
                return result
            errors.append(f"{pid}: invalid verdict")
        except Exception as exc:  # noqa: BLE001 - provider failure is expected
            errors.append(f"{pid}: {type(exc).__name__}: {str(exc)[:160]}")
            continue
    if errors:
        _log("all providers failed: " + " | ".join(errors))
    return None
