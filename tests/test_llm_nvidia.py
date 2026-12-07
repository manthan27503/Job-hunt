"""Offline tests for the NVIDIA NIM client. No network: every request is mocked."""

import json

import httpx
import pytest

from collectors.base import redact
from intelligence.llm import (
    DEFAULT_DEEP_MODELS,
    DEFAULT_FAST_MODELS,
    LLMClient,
    Ollama,
    resolve_model,
    strip_thinking,
)


def _answer(content: str = '{"score": 71}', reasoning: str = "", status: int = 200):
    body = {"choices": [{"message": {"content": content}}]}
    if reasoning:
        body["choices"][0]["message"]["reasoning_content"] = reasoning
    return httpx.Response(status, json=body)


def _client(settings, handler, **overrides):
    settings.llm_enabled = True
    settings.nvidia_api_key = overrides.pop("key", "nvapi-test-key-123456")
    settings.nvidia_api_url = "https://nim.test/v1/chat/completions"
    settings.nvidia_timeout = 5
    settings.nvidia_fast_model = overrides.pop("fast", DEFAULT_FAST_MODELS[0])
    settings.nvidia_deep_model = overrides.pop("deep", DEFAULT_DEEP_MODELS[0])
    settings.llm_cache_file = overrides.pop(
        "cache_file", settings.data_dir / "cache" / "llm_test_cache.json"
    )
    for key, value in overrides.items():
        setattr(settings, key, value)
    return LLMClient(settings, transport=httpx.MockTransport(handler))


def test_json_request_disables_thinking(settings):
    bodies = []
    headers = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        headers.append(dict(request.headers))
        return _answer()

    llm = _client(settings, handler)
    assert llm.generate_json("Rate this job", system="Be blunt", job_id="j1") == {"score": 71}

    body = bodies[0]
    assert body["model"] == DEFAULT_FAST_MODELS[0]
    assert body["max_tokens"] == 4096
    assert body["temperature"] == 0.1
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["messages"][0] == {"role": "system", "content": "Be blunt"}
    assert body["messages"][1] == {"role": "user", "content": "Rate this job"}
    assert headers[0]["authorization"] == "Bearer nvapi-test-key-123456"
    assert llm.calls == 1


def test_retries_without_thinking_kwargs_on_422(settings):
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "chat_template_kwargs" in body:
            return httpx.Response(422, json={"detail": "unknown field"})
        return _answer()

    llm = _client(settings, handler)
    assert llm.generate_json("Rate this job") == {"score": 71}
    assert len(bodies) == 2
    assert "chat_template_kwargs" not in bodies[1]
    assert llm.calls == 2


def test_strips_think_blocks_and_uses_reasoning_content(settings):
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["messages"][-1]["content"] == "thinking":
            return _answer("<think>weighing options</think>{\"score\": 77}")
        return _answer("", reasoning="<think>weighing</think>{\"score\": 88}")

    llm = _client(settings, handler)
    assert llm.generate_json("thinking") == {"score": 77}
    assert llm.generate_json("reasoning-only") == {"score": 88}


def test_fails_over_to_next_model_on_503(settings):
    models = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        models.append(model)
        if model == DEFAULT_FAST_MODELS[0]:
            return httpx.Response(503, json={"error": "high demand"})
        return _answer()

    llm = _client(settings, handler)
    assert llm.generate_json("Rate this job") == {"score": 71}
    assert models == [DEFAULT_FAST_MODELS[0], DEFAULT_FAST_MODELS[1]]


def test_401_stops_every_further_call(settings):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(401, json={"error": "invalid key"})

    llm = _client(settings, handler)
    assert llm.generate_json("first") is None
    assert len(seen) == 1
    assert llm.available() is False
    assert llm.status()["stopped"] is True
    # No second HTTP request, even for a different job.
    assert llm.generate_json("second") is None
    assert len(seen) == 1


def test_disk_cache_avoids_a_second_request(settings):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _answer()

    llm = _client(settings, handler)
    assert llm.generate_json("Rate", job_id="j1", prompt_version="v1") == {"score": 71}
    assert llm.generate_json("Rate", job_id="j1", prompt_version="v1") == {"score": 71}
    assert len(seen) == 1
    assert llm.cache_hits == 1
    assert settings.llm_cache_file.exists()

    assert llm.generate_json("Rate", job_id="j2", prompt_version="v1") == {"score": 71}
    assert len(seen) == 2


def test_call_budget_stops_extra_calls(settings):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _answer()

    llm = _client(settings, handler, llm_max_calls_per_run=1)
    assert llm.generate_json("one", job_id="j1") == {"score": 71}
    assert llm.generate_json("two", job_id="j2") is None
    assert len(seen) == 1


def test_deep_tier_uses_deep_model_and_prose_budget(settings):
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _answer("Dear hiring manager,")

    llm = _client(settings, handler)
    assert llm.generate("Write a note", task="deep") == "Dear hiring manager,"
    assert bodies[0]["model"] == DEFAULT_DEEP_MODELS[0]
    assert bodies[0]["max_tokens"] == 8192
    assert bodies[0]["temperature"] == 0.35
    assert "chat_template_kwargs" not in bodies[0]


def test_status_never_contains_the_key(settings):
    key = "nvapi-super-secret-987654"

    def handler(request: httpx.Request) -> httpx.Response:
        return _answer()

    llm = _client(settings, handler, key=key)
    status = json.dumps(llm.status())
    assert key not in status
    assert llm.status()["key_set"] is True
    assert key not in redact(f"Authorization: Bearer {key}")


def test_backward_compatible_alias_and_retired_models():
    assert Ollama is LLMClient
    assert resolve_model("nvidia/nemotron-3-nano-30b-a3b") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert resolve_model("nemotron-3.5-lightning-30b-a3b") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert strip_thinking("<think>x</think>{\"ok\": true}") == '{"ok": true}'


def test_missing_key_degrades_without_network(settings):
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("no request should be made without a key")

    llm = _client(settings, handler, key="")
    assert llm.available() is False
    assert llm.generate_json("x") is None
    assert llm.calls == 0


def test_a_timing_out_model_is_disabled_for_the_run(settings):
    models = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        models.append(model)
        if model == DEFAULT_FAST_MODELS[0]:
            raise httpx.ReadTimeout("slow model", request=request)
        return _answer()

    llm = _client(settings, handler)
    for index in range(4):
        assert llm.generate_json("Rate", job_id=f"j{index}") == {"score": 71}

    assert models.count(DEFAULT_FAST_MODELS[0]) == 3
    assert models[-1] == DEFAULT_FAST_MODELS[1]
    assert DEFAULT_FAST_MODELS[0] in llm.status()["disabled_models"]

