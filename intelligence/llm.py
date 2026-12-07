"""LLM client for the job hunt, backed by NVIDIA NIM.

NIM serves an OpenAI-compatible chat endpoint, so the whole module is one
small HTTP client: no SDK, no local model server, no 5GB download.

Two model tiers:

  fast  scoring, routing, extraction. Cheap and quick.
  deep  cover letters, resume gap filling, post-run diagnosis.

Every call fails soft. If the key is missing, the key is rejected, the
service is rate limited or the network is down, callers get None and the
agent carries on with rules. A job search tool that stops working when a
free API has a bad minute is not a tool you will keep using.

Safety:
  * the key is registered with collectors.base so it is redacted from logs
  * 401/403 stop all further calls for the run (never retried per job)
  * 429/5xx/404 fail over to the next model in the tier
  * results are cached on disk by (job_id, text hash, prompt version)
  * a per-run call budget stops runaway spend
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

import httpx

from collectors.base import redact, register_secret
from config import Settings

_log = logging.getLogger("jobhunt")

PROMPT_VERSION = "2026-11-30.v1"

NVIDIA_URL = "https://integrate.api.nvidia.com/v1/chat/completions"

# Tiers follow ai-agent-extension/background.js. The first model is primary,
# the rest are failover candidates in order.
# Fast tier: Super-VL first (multimodal, good for quick extraction), then Lightning as immediate fallback, bolt last.
DEFAULT_FAST_MODELS = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-3.5-bolt-e4b",
)
# Deep tier: Super-VL first, Lightning as the immediate failover, Ultra last.
# The order is the same as the fast tier so one model leads the whole run;
# Ultra stays available for heavy reasoning once the first two fail.
DEFAULT_DEEP_MODELS = (
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nemotron-3-ultra-550b-a55b",
)

# Model IDs retired by NVIDIA. A stale .env or saved setting is mapped
# forward instead of failing every call with a 404.
RETIRED_MODEL_MAP = {
    "nvidia/nemotron-3-nano-30b-a3b": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "nvidia/nvidia-nemotron-nano-9b-v2": "nvidia/nemotron-3.5-bolt-e4b",
    "nvidia/llama-3.3-nemotron-super-49b-v1.5": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3-super-120b-a12b": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    # Never existed: Super-VL is 120b, not 550b.
    "nvidia/nemotron-3.5-super-vl-550b-a55b": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3.5-super-550b-a55b": "nvidia/nemotron-3.5-super-vl-120b-a12b",
}

_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S)
_THINK_BLOCK = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.S | re.I)
_THINK_OPEN = re.compile(r"<think\b[^>]*>", re.I)
_THINK_CLOSE = re.compile(r"</think\s*>", re.I)

# These statuses mean "this model is unavailable, try the next one".
_FAILOVER_STATUS = {400, 404, 410, 422, 429, 503}


def resolve_model(name: str) -> str:
    """Map a retired model id forward and add the provider prefix if missing."""
    value = (name or "").strip()
    if not value:
        return value
    value = RETIRED_MODEL_MAP.get(value, value)
    if "/" not in value:
        value = f"nvidia/{value}"
    return value


def _model_list(primary: str, defaults: tuple[str, ...]) -> list[str]:
    """Primary first, then defaults, de-duplicated after resolving retired ids."""
    out: list[str] = []
    for raw in (primary, *defaults):
        model = resolve_model(raw)
        if model and model not in out:
            out.append(model)
    return out


def strip_thinking(raw: str) -> str:
    """Remove <think> blocks some Nemotron models emit before JSON.

    Handles closed blocks, an unterminated opening block, and the case where
    the useful JSON appears after the last closing tag.
    """
    text = str(raw or "")
    text = _THINK_BLOCK.sub("", text)
    if _THINK_CLOSE.search(text):
        text = text[_THINK_CLOSE.search(text).end():]
    if _THINK_OPEN.search(text):
        after = text[_THINK_OPEN.search(text).end():]
        hint = re.search(r'\{\s*"(?:score|jobs|subject|body|candidates|verdict|summary)"', after)
        text = after[hint.start():] if hint else ""
    return text.strip()


def _parse_json(raw: str) -> dict | None:
    """Parse JSON from a model answer: clean, fenced, after thinking, brace scan."""
    cleaned = strip_thinking(raw)
    for candidate in (cleaned, *(m for m in _FENCE.findall(cleaned))):
        try:
            val = json.loads(candidate)
            if isinstance(val, dict):
                return val
        except (json.JSONDecodeError, TypeError):
            continue
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if 0 <= start < end:
        try:
            val = json.loads(cleaned[start:end + 1])
            return val if isinstance(val, dict) else None
        except json.JSONDecodeError:
            return None
    return None


class LLMClient:
    """NVIDIA NIM client with fast/deep tiers, failover and a disk cache."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.enabled = bool(getattr(settings, "llm_enabled", True))
        self.api_key = (getattr(settings, "nvidia_api_key", "") or "").strip()
        if self.api_key:
            register_secret(self.api_key)
        self.url = (getattr(settings, "nvidia_api_url", "") or NVIDIA_URL).strip()
        self.timeout = float(getattr(settings, "nvidia_timeout", 90) or 90)

        env_fast = (getattr(settings, "nvidia_fast_model", "") or "").strip()
        env_deep = (getattr(settings, "nvidia_deep_model", "") or "").strip()
        self.fast_models = _model_list(env_fast, DEFAULT_FAST_MODELS)
        self.deep_models = _model_list(env_deep, DEFAULT_DEEP_MODELS)
        # Backward-compatible single-model attributes.
        self.model = self.fast_models[0] if self.fast_models else ""
        self.deep_model = self.deep_models[0] if self.deep_models else ""

        self.max_calls = max(0, int(getattr(settings, "llm_max_calls_per_run", 150) or 0))
        self.calls = 0
        self.cache_hits = 0
        self._available: bool | None = None
        self._stopped = False
        self._warned_budget = False
        self._model_failures: dict[str, int] = {}
        self._dead_models: set[str] = set()
        self._lock = threading.Lock()
        self._transport = transport
        self._cache_path = Path(
            getattr(settings, "llm_cache_file", None)
            or (Path(settings.data_dir) / "cache" / "llm_cache.json")
        )
        self._cache: dict[str, str] | None = None

    # -- status ------------------------------------------------------------

    def available(self) -> bool:
        """True when a key is configured and the service has not rejected it.

        Deliberately does no network I/O: a health check before every job
        would waste the very budget this client is trying to protect. The
        first real call discovers a bad key, and 401/403 stop further calls.
        """
        if not self.enabled or not self.api_key or self._stopped:
            self._available = False
            return False
        self._available = True
        return True

    def model_for(self, task: str) -> str:
        return self.deep_model if task == "deep" else self.model

    # -- cache -------------------------------------------------------------

    def _load_cache(self) -> dict[str, str]:
        if self._cache is not None:
            return self._cache
        self._cache = {}
        if not bool(getattr(self.settings, "llm_cache_enabled", True)):
            return self._cache
        try:
            raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
            entries = raw.get("entries") if isinstance(raw, dict) else None
            if isinstance(entries, dict):
                self._cache = {str(k): str(v) for k, v in entries.items()}
        except (OSError, json.JSONDecodeError):
            pass
        return self._cache

    def _save_cache(self) -> None:
        if not bool(getattr(self.settings, "llm_cache_enabled", True)):
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "entries": self._cache or {}}
            tmp = self._cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._cache_path)
        except OSError:
            pass

    @staticmethod
    def _cache_key(job_id: str, text_hash: str, prompt_version: str) -> str:
        return f"{job_id or '-'}|{text_hash}|{prompt_version}"

    # -- generation --------------------------------------------------------

    def generate(
        self,
        prompt: str,
        system: str = "",
        json_mode: bool = False,
        task: str = "fast",
        job_id: str = "",
        prompt_version: str = PROMPT_VERSION,
        cache_key: str | None = None,
    ) -> str | None:
        """Return the model's answer, or None. Never raises."""
        if not self.available():
            return None
        if self.max_calls and self.calls >= self.max_calls:
            if not self._warned_budget:
                _log.warning(
                    "LLM call budget reached (%s); continuing on rules only", self.max_calls
                )
                self._warned_budget = True
            return None

        text_hash = hashlib.sha256(f"{system}\n{prompt}".encode("utf-8")).hexdigest()[:20]
        if cache_key:
            key = f"{cache_key}|{text_hash}|{prompt_version}"
        elif job_id:
            key = self._cache_key(job_id, text_hash, prompt_version)
        else:
            key = ""
        if key:
            cached = self._load_cache().get(key)
            if cached:
                self.cache_hits += 1
                return cached

        models = self.deep_models if task == "deep" else self.fast_models
        for model in models:
            if model in self._dead_models:
                continue
            text = self._ask_once(model, prompt, system, json_mode)
            if text is None:
                if self._stopped:
                    return None
                continue
            self._model_failures[model] = 0
            if key:
                self._load_cache()[key] = text
                self._save_cache()
            return text
        return None

    def _note_model_failure(self, model: str, reason: str) -> None:
        """Stop trying a model that keeps timing out or failing for this run."""
        failure = self._model_failures.get(model, 0) + 1
        self._model_failures[model] = failure
        if failure >= 3 and model not in self._dead_models:
            self._dead_models.add(model)
            _log.warning(
                "NVIDIA %s disabled for this run after %s failures (%s)",
                model,
                failure,
                redact(reason)[:120],
            )

    def generate_json(
        self,
        prompt: str,
        system: str = "",
        task: str = "fast",
        job_id: str = "",
        prompt_version: str = PROMPT_VERSION,
        cache_key: str | None = None,
    ) -> dict | None:
        raw = self.generate(
            prompt,
            system=system,
            json_mode=True,
            task=task,
            job_id=job_id,
            prompt_version=prompt_version,
            cache_key=cache_key,
        )
        return _parse_json(raw) if raw else None

    # -- one HTTP attempt --------------------------------------------------

    def _ask_once(self, model: str, prompt: str, system: str, json_mode: bool) -> str | None:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": 0.1 if json_mode else 0.35,
            "max_tokens": 4096 if json_mode else 8192,
            "stream": False,
        }
        thinking = bool(json_mode and re.search(
            r"nemotron-3\.5-(?:lightning|super-vl)|nemotron-3-ultra", model
        ))
        if thinking:
            body["chat_template_kwargs"] = {"enable_thinking": False}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

        with self._lock:
            self.calls += 1

        try:
            data, status = self._post(body, headers)
            # Some NIM deployments reject chat_template_kwargs; retry plainly.
            if status in (400, 422) and "chat_template_kwargs" in body:
                body.pop("chat_template_kwargs", None)
                with self._lock:
                    self.calls += 1
                data, status = self._post(body, headers)
        except Exception as exc:  # noqa: BLE001 - network failure is expected
            _log.warning("NVIDIA %s request failed: %s", model, redact(str(exc))[:200])
            self._note_model_failure(model, str(exc))
            return None

        if status in (401, 403):
            # Do not retry other models: the key or account is the problem.
            self._stopped = True
            _log.error(
                "NVIDIA rejected the API key (HTTP %s); LLM features disabled for this run",
                status,
            )
            return None

        if status != 200:
            if status in _FAILOVER_STATUS or status >= 500 or "high demand" in str(data).lower():
                _log.warning("NVIDIA %s unavailable (HTTP %s), trying next model", model, status)
                self._note_model_failure(model, f"HTTP {status}")
                return None
            _log.warning("NVIDIA %s failed (HTTP %s): %s", model, status, redact(str(data))[:200])
            self._note_model_failure(model, f"HTTP {status}")
            return None

        message = (((data or {}).get("choices") or [{}])[0] or {}).get("message") or {}
        content = strip_thinking(str(message.get("content") or ""))
        if not content and json_mode:
            content = strip_thinking(str(message.get("reasoning_content") or ""))
        if not content:
            _log.warning("NVIDIA %s returned an empty answer, trying next model", model)
            self._note_model_failure(model, "empty answer")
            return None
        return content

    def _post(self, body: dict, headers: dict) -> tuple[dict, int]:
        kwargs: dict = {"timeout": self.timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        with httpx.Client(**kwargs) as client:
            resp = client.post(self.url, headers=headers, json=body)
        try:
            data = resp.json()
        except (json.JSONDecodeError, ValueError):
            data = {"error": resp.text[:500]}
        return data if isinstance(data, dict) else {"data": data}, resp.status_code

    # -- diagnostics -------------------------------------------------------

    def status(self) -> dict:
        """Safe summary for `jobhunt doctor`; never includes the key."""
        return {
            "enabled": self.enabled,
            "key_set": bool(self.api_key),
            "url": self.url,
            "fast_models": list(self.fast_models),
            "deep_models": list(self.deep_models),
            "max_calls": self.max_calls,
            "calls": self.calls,
            "cache_hits": self.cache_hits,
            "cache_path": str(self._cache_path),
            "stopped": self._stopped,
            "disabled_models": sorted(self._dead_models),
        }

    def ping(self) -> bool:
        """Cheap availability check used by doctor. Costs one tiny call."""
        if not self.available():
            return False
        raw = self.generate("Reply with the single word: ok", task="fast", prompt_version="ping")
        return bool(raw)


# Old name kept so every existing import and constructor call keeps working.
Ollama = LLMClient


TARGET_SYSTEM = (
    "You find the official careers website of a company. You are given a company name "
    "and sometimes a job title. Answer with JSON only, no prose, no markdown fence. "
    "Never invent a domain you are not confident about: if you do not know the company's "
    "own domain, return an empty careers_url."
)

TARGET_PROMPT = """Company: {company}
Job title: {role}
Location: {location}

Return this JSON:
{{"careers_url": "<the company's official careers page URL>", "search_url": "<the same page with a search box, if one exists>", "confidence": "high|medium|low"}}

Rules:
- careers_url must be on the company's own domain (or its official job board such as workday, greenhouse, lever, ashby, smartrecruiters).
- Never return a job aggregator such as linkedin.com, naukri.com, indeed.com, jooble.org, glassdoor, adzuna, monsterindia, shine, cutshort, internshala or wellfound.
- If the company is a large known employer, give its real careers page.
- If you are not sure of the domain, return an empty careers_url rather than guessing."""


def llm_suggest_target(job, settings=None, client=None) -> dict | None:
    """Ask the model for a company's official careers domain.

    Last resort for the fallback-link feature: it is only reached when no
    local file already knows the employer. Returns None on any failure, so a
    missing key or a rate-limited model never breaks a run.
    """
    if client is None:
        try:
            client = LLMClient(settings)
        except Exception:  # noqa: BLE001 - the model is optional
            return None
    if not getattr(client, "available", lambda: False)():
        return None

    company = str(getattr(job, "company", "") or "").strip()
    if not company:
        return None

    prompt = TARGET_PROMPT.format(
        company=company,
        role=str(getattr(job, "role", "") or "not stated"),
        location=str(getattr(job, "location", "") or "not stated"),
    )
    try:
        data = client.generate_json(
            prompt,
            system=TARGET_SYSTEM,
            task="fast",
            cache_key=f"fallback-target|{company.lower()}",
            prompt_version="fallback_target.v1",
        )
    except Exception:  # noqa: BLE001 - never let the model break a run
        return None
    if not isinstance(data, dict):
        return None
    careers = str(data.get("careers_url") or "").strip()
    search = str(data.get("search_url") or "").strip()
    if not careers and not search:
        return None
    return {
        "careers_url": careers,
        "search_url": search,
        "confidence": str(data.get("confidence") or "").strip().lower(),
    }


__all__ = [
    "LLMClient", "Ollama", "strip_thinking", "resolve_model", "_parse_json",
    "llm_suggest_target", "DEFAULT_FAST_MODELS", "DEFAULT_DEEP_MODELS",
]
