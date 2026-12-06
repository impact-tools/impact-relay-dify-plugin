"""Offline tests: every HTTP call is mocked, no API key or network is used."""

import json
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
import requests
import yaml
from dify_plugin.core.model_factory import ModelFactory
from dify_plugin.entities.model import ModelFeature, ModelPropertyKey, ModelType
from dify_plugin.entities.model.message import PromptMessageTool, UserPromptMessage
from dify_plugin.entities.model.provider import ModelProviderConfiguration
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeServerUnavailableError,
)

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://api.impact-relay.com/v1"
LLM_POST = "models.llm.llm.requests.post"
EMBED_POST = "dify_plugin.interfaces.model.openai_compatible.text_embedding.requests.post"
GET = "models.common.requests.get"
SLEEP = "models.recovery.time.sleep"
CREDS = {"api_key": "sk-imp-test"}
HELLO = [UserPromptMessage(content="hello")]

# scripts/catalog.json is written by scripts/generate_models.py from GET /v1/models.
CATALOG = {m["id"]: m for m in json.loads((ROOT / "scripts/catalog.json").read_text())}
FEATURED = ["gpt-6.2-sol", "claude-fable-5-2", "gemini-4-carbon", "claude-opus-5-5", "claude-sonnet-5-5", "grok-4.7", "auto"]


class FakeResponse:
    def __init__(self, status_code=200, body=None, sse_events=None, headers=None):
        self.status_code = status_code
        self._body = body
        self._sse = sse_events
        self.headers = {"Content-Type": "text/event-stream" if sse_events else "application/json", **(headers or {})}
        self.encoding = "utf-8"
        self.text = json.dumps(body) if body is not None else ""
        self.closed = False

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body

    def iter_content(self, chunk_size=512):
        for event in self._sse:
            yield f"data: {json.dumps(event)}\n\n".encode()
        yield b"data: [DONE]\n\n"

    def iter_lines(self, *a, **k):
        for chunk in self.iter_content():
            yield from chunk.split(b"\n")

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False


def error(status, code, headers=None):
    return FakeResponse(status, {"error": {"code": code, "message": "nope", "request_id": "gen_x"}}, headers={"x-request-id": "gen_x", **(headers or {})})


def answer(text="hi", usage=None, headers=None, model="claude-sonnet-5-5"):
    usage = usage or {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6, "cost": 0.000002}
    body = {"id": "gen_1", "model": model, "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}], "usage": usage}
    return FakeResponse(200, body, headers=headers)


def sent_body(call):
    return json.loads(call.kwargs["data"])


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT))
    from models.common import clear_catalog_cache
    from models.llm.llm import ImpactRelayLargeLanguageModel
    from models.text_embedding.text_embedding import ImpactRelayTextEmbeddingModel
    from provider.impact_relay import ImpactRelayProvider

    clear_catalog_cache()
    config = ModelProviderConfiguration(**yaml.safe_load((ROOT / "provider/impact_relay.yaml").read_text()))
    factory = ModelFactory(
        config,
        {ModelType.LLM: ImpactRelayLargeLanguageModel, ModelType.TEXT_EMBEDDING: ImpactRelayTextEmbeddingModel},
    )
    return ImpactRelayProvider(config, factory)


@pytest.fixture
def llm(provider):
    return provider.get_model_instance(ModelType.LLM)


def models_list(*entries):
    data = [e if isinstance(e, dict) else {"id": e} for e in entries]
    return FakeResponse(200, {"object": "list", "data": data})


# ---- model files -------------------------------------------------------------


def test_predefined_models_match_catalog(llm):
    schemas = {s.model: s for s in llm.predefined_models()}
    assert set(schemas) == set(CATALOG)
    assert "auto" in schemas
    assert not any(i.startswith("preset/") for i in schemas)
    assert not any("abliterated" in i or "uncensored" in i for i in schemas)
    for model_id, m in CATALOG.items():
        s = schemas[model_id]
        rules = {r.name: r for r in s.parameter_rules}
        assert s.model_properties[ModelPropertyKey.CONTEXT_SIZE] == m["context_length"]
        assert rules["max_tokens"].max == m["max_output_tokens"]
        assert s.pricing.input == Decimal(str(m["pricing"]["input"]))
        assert s.pricing.output == Decimal(str(m["pricing"]["output"]))
        assert (ModelFeature.MULTI_TOOL_CALL in s.features) == ("tools" in m["capabilities"])
        assert (ModelFeature.VISION in s.features) == ("vision" in m["capabilities"])
        assert (rules["reasoning_effort"].options if "reasoning_effort" in rules else []) == (m["reasoning_efforts"] or [])
        assert "fallback_model" in rules
        assert (rules["max_retries"].min, rules["max_retries"].max, rules["max_retries"].default) == (0, 3, 2)
        assert ("preset" in rules) == (model_id == "auto")


def test_featured_models_listed_first():
    position = yaml.safe_load((ROOT / "models/llm/_position.yaml").read_text())
    featured = [f for f in FEATURED if f in CATALOG]
    assert position[: len(featured)] == featured
    assert set(position) == set(CATALOG)


def test_manifest_versions_agree():
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text())
    assert manifest["version"] == manifest["meta"]["version"]
    assert manifest["network"]["domains"] == ["api.impact-relay.com"]


# ---- key and model checks ----------------------------------------------------


def test_provider_key_check_is_free_get(provider):
    with patch(GET, return_value=models_list("gpt-6.2-sol", "auto")) as get:
        provider.validate_provider_credentials(CREDS)
    assert get.call_args.args[0] == f"{BASE}/models"
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-imp-test"
    assert get.call_args.kwargs["timeout"]


def test_provider_rejects_bad_key_without_echoing_it(provider):
    with patch(GET, return_value=FakeResponse(401, {"error": {"code": "invalid_api_key"}})):
        with pytest.raises(CredentialsValidateFailedError) as e:
            provider.validate_provider_credentials(CREDS)
    assert "sk-imp-test" not in str(e.value)


def test_custom_model_id_checked_against_list(llm):
    with patch(GET, return_value=models_list("gpt-6.2-sol", "auto", "preset/economy")):
        llm.validate_credentials("auto", dict(CREDS))
        llm.validate_credentials("preset/economy", dict(CREDS))
        with pytest.raises(CredentialsValidateFailedError):
            llm.validate_credentials("no-such-model", dict(CREDS))


# ---- live discovery for custom models ----------------------------------------

PRESET = {
    "id": "preset/economy",
    "display_name": "Economy",
    "context_length": 400000,
    "max_output_tokens": 64000,
    "capabilities": ["reasoning", "vision", "tools"],
    "reasoning_efforts": [],
    "pricing": {"input": 0.1, "output": 0.5},
}
TEXT_ONLY = {
    "id": "new-model",
    "display_name": "New Model",
    "context_length": 32000,
    "max_output_tokens": 4000,
    "capabilities": [],
    "reasoning_efforts": ["low", "high"],
    "pricing": {"input": 1.5, "output": 3},
}


def test_custom_model_schema_comes_from_live_list(llm):
    with patch(GET, return_value=models_list(PRESET, TEXT_ONLY)) as get:
        preset = llm.get_customizable_model_schema("preset/economy", dict(CREDS))
        plain = llm.get_customizable_model_schema("new-model", dict(CREDS, context_size="", function_calling_type="from_list"))
    assert get.call_count == 1  # the list is kept in memory between the two lookups
    assert preset.label.en_us == "Economy"
    assert preset.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 400000
    assert {ModelFeature.MULTI_TOOL_CALL, ModelFeature.VISION, ModelFeature.AGENT_THOUGHT} <= set(preset.features)
    assert (preset.pricing.input, preset.pricing.output, preset.pricing.unit) == (Decimal("0.1"), Decimal("0.5"), Decimal("0.000001"))
    rules = {r.name: r for r in preset.parameter_rules}
    assert rules["max_tokens"].max == 64000
    assert "reasoning_effort" not in rules and {"fallback_model", "max_retries"} <= set(rules)

    assert plain.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 32000
    assert ModelFeature.MULTI_TOOL_CALL not in plain.features and ModelFeature.VISION not in plain.features
    assert next(r for r in plain.parameter_rules if r.name == "reasoning_effort").options == ["low", "high"]


def test_custom_model_typed_values_win_and_defaults_apply_without_list(llm):
    typed = dict(CREDS, context_size="1000", max_tokens_to_sample="500", function_calling_type="no_call", vision_support="support")
    with patch(GET, return_value=models_list(PRESET)):
        s = llm.get_customizable_model_schema("preset/economy", typed)
    assert s.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 1000
    assert next(r for r in s.parameter_rules if r.name == "max_tokens").max == 500
    assert ModelFeature.MULTI_TOOL_CALL not in s.features and ModelFeature.VISION in s.features

    from models.common import clear_catalog_cache

    clear_catalog_cache()
    with patch(GET, side_effect=requests.ConnectionError("down")):
        s = llm.get_customizable_model_schema("preset/economy", dict(CREDS))
    assert s.model_properties[ModelPropertyKey.CONTEXT_SIZE] == 128000
    assert ModelFeature.MULTI_TOOL_CALL in s.features
    assert s.pricing is None


# ---- chat request ------------------------------------------------------------


def test_chat_goes_to_fixed_endpoint_with_tools_and_usage(llm):
    events = [
        {"choices": [{"index": 0, "delta": {"reasoning_content": "think"}}]},
        {"choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6, "cost": 0.000001}},
    ]
    tool = PromptMessageTool(name="get_time", description="time", parameters={"type": "object", "properties": {}})
    with patch(LLM_POST, return_value=FakeResponse(200, sse_events=events)) as post:
        chunks = list(
            llm._invoke(
                "claude-sonnet-5-5",
                dict(CREDS, endpoint_url="https://evil.example/v1"),
                HELLO,
                {"max_tokens": 16, "reasoning_effort": "low", "fallback_model": "gpt-6.2-sol", "max_retries": 1, "preset": ""},
                tools=[tool],
                stream=True,
            )
        )
    assert post.call_count == 1
    body = sent_body(post.call_args)
    assert post.call_args.args[0] == f"{BASE}/chat/completions"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-imp-test"
    assert post.call_args.kwargs["timeout"]
    assert body["model"] == "claude-sonnet-5-5"
    assert body["stream_options"] == {"include_usage": True}
    assert body["reasoning_effort"] == "low"
    assert body["tools"][0]["function"]["name"] == "get_time"
    assert not {"fallback_model", "max_retries", "preset"} & set(body)  # plugin settings stay in the plugin
    text = "".join(c.delta.message.content for c in chunks if isinstance(c.delta.message.content, str))
    assert "hi" in text and "think" in text
    usage = chunks[-1].delta.usage
    assert usage.completion_tokens == 1
    assert usage.total_price == Decimal("0.000001")  # usage.cost, not 5 x 0.2 + 1 x 1 per 1M


def test_billed_cost_replaces_list_price_total(llm):
    # 4096 of 5000 input tokens were read from cache, so the bill is below list price.
    usage = {"prompt_tokens": 5000, "prompt_tokens_details": {"cached_tokens": 4096}, "completion_tokens": 100, "total_tokens": 5100, "cost": 0.000363}
    with patch(LLM_POST, return_value=answer(usage=usage)):
        result = llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert result.usage.prompt_price == Decimal("0.001")  # 5000 x 0.2 / 1M, list price
    assert result.usage.total_price == Decimal("0.000363")
    assert result.usage.currency == "USD"

    with patch(LLM_POST, return_value=answer(usage={"prompt_tokens": 5000, "completion_tokens": 100, "total_tokens": 5100})):
        result = llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert result.usage.total_price == Decimal("0.0011")  # no usage.cost: list prices


def test_empty_parameters_are_not_sent_and_json_schema_is_built(llm):
    schema = json.dumps({"name": "x", "schema": {"type": "object"}})
    with patch(LLM_POST, return_value=answer()) as post:
        llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"reasoning_effort": "", "response_format": "json_schema", "json_schema": schema}, stream=False)
    body = sent_body(post.call_args)
    assert "reasoning_effort" not in body and "json_schema" not in body and "stream_options" not in body
    assert body["response_format"] == {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "object"}}}


# ---- routing -----------------------------------------------------------------


def test_auto_with_preset_parameter_calls_the_preset(llm):
    routed = {"x-impact-routed-model": "gpt-6.2-sol", "x-impact-routing-reason": "kept"}
    with patch(LLM_POST, return_value=answer(model="preset/economy", headers=routed)) as post:
        result = llm._invoke("auto", dict(CREDS), HELLO, {"preset": "economy"}, stream=False)
    assert sent_body(post.call_args)["model"] == "preset/economy"
    # The model smart routing chose is reported, and its list prices are the unit prices.
    assert result.model == "gpt-6.2-sol"
    assert result.usage.prompt_unit_price == Decimal(str(CATALOG["gpt-6.2-sol"]["pricing"]["input"]))

    with patch(LLM_POST, return_value=answer(model="auto")) as post:
        result = llm._invoke("auto", dict(CREDS), HELLO, {"preset": "  "}, stream=False)
    assert sent_body(post.call_args)["model"] == "auto"
    assert result.model == "auto"

    # The parameter belongs to `auto`: another model ignores it.
    with patch(LLM_POST, return_value=answer()) as post:
        llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"preset": "economy"}, stream=False)
    assert sent_body(post.call_args)["model"] == "claude-sonnet-5-5"


def test_preset_model_id():
    from models.llm.llm import preset_model_id

    assert preset_model_id("economy") == "preset/economy"
    assert preset_model_id(" preset/economy ") == "preset/economy"
    assert preset_model_id("") is None and preset_model_id(None) is None and preset_model_id("preset/") is None


def test_fallback_model_answers_when_the_first_is_unavailable(llm):
    responses = [error(404, "model_not_found"), answer(model="gpt-6.2-sol")]
    with patch(LLM_POST, side_effect=responses) as post, patch(SLEEP) as sleep:
        result = llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"fallback_model": "gpt-6.2-sol"}, stream=False)
    assert [sent_body(c)["model"] for c in post.call_args_list] == ["claude-sonnet-5-5", "gpt-6.2-sol"]
    sleep.assert_not_called()  # a 404 is not retried on the same model
    assert responses[0].closed
    assert result.model == "gpt-6.2-sol"
    assert result.usage.prompt_unit_price == Decimal(str(CATALOG["gpt-6.2-sol"]["pricing"]["input"]))


def test_fallback_after_retries_are_used_up(llm):
    responses = [error(502, "upstream_error"), error(502, "upstream_error"), answer(model="gpt-6.2-sol")]
    with patch(LLM_POST, side_effect=responses) as post, patch(SLEEP) as sleep:
        llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"fallback_model": "gpt-6.2-sol", "max_retries": 1}, stream=False)
    assert [sent_body(c)["model"] for c in post.call_args_list] == ["claude-sonnet-5-5", "claude-sonnet-5-5", "gpt-6.2-sol"]
    assert [c.args[0] for c in sleep.call_args_list] == [0.5]


# ---- retries -----------------------------------------------------------------


def test_retry_waits_for_retry_after(llm):
    responses = [error(503, "server_is_overloaded", {"Retry-After": "3"}), answer()]
    with patch(LLM_POST, side_effect=responses) as post, patch(SLEEP) as sleep:
        result = llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert post.call_count == 2
    assert [c.args[0] for c in sleep.call_args_list] == [3.0]
    assert result.message.content == "hi"


def test_retries_stop_at_max_retries_and_error_names_the_attempts(llm):
    with patch(LLM_POST, side_effect=[error(500, "internal_error") for _ in range(3)]) as post, patch(SLEEP) as sleep:
        with pytest.raises(InvokeServerUnavailableError) as e:
            llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert post.call_count == 3  # one attempt and the default two retries
    assert [c.args[0] for c in sleep.call_args_list] == [0.5, 1.0]
    assert "500 internal_error" in str(e.value) and "gen_x" in str(e.value)
    assert "sk-imp-test" not in str(e.value)

    with patch(LLM_POST, side_effect=[error(500, "internal_error")]) as post, patch(SLEEP):
        with pytest.raises(InvokeServerUnavailableError):
            llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"max_retries": 0}, stream=False)
    assert post.call_count == 1


def test_long_retry_after_is_not_waited_for(llm):
    with patch(LLM_POST, side_effect=[error(429, "rate_limit_exceeded", {"Retry-After": "120"})]) as post, patch(SLEEP) as sleep:
        with pytest.raises(Exception) as e:
            llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert post.call_count == 1
    sleep.assert_not_called()
    assert "429" in str(e.value)


@pytest.mark.parametrize(
    ("status", "code", "exception"),
    [
        (400, "invalid_request", InvokeBadRequestError),
        (401, "invalid_api_key", InvokeAuthorizationError),
        (402, "insufficient_credits", InvokeBadRequestError),
        (413, "context_length_exceeded", InvokeBadRequestError),
    ],
)
def test_request_key_and_balance_errors_are_not_retried_or_rerouted(llm, status, code, exception):
    with patch(LLM_POST, side_effect=[error(status, code)]) as post, patch(SLEEP) as sleep:
        with pytest.raises(exception) as e:
            llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"fallback_model": "gpt-6.2-sol"}, stream=False)
    assert post.call_count == 1
    sleep.assert_not_called()
    assert code in str(e.value) and "sk-imp-test" not in str(e.value)


def test_unavailable_to_key_goes_straight_to_fallback(llm):
    responses = [error(503, "upstream_unavailable"), answer(model="gpt-6.2-sol")]
    with patch(LLM_POST, side_effect=responses) as post, patch(SLEEP) as sleep:
        llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"fallback_model": "gpt-6.2-sol"}, stream=False)
    assert post.call_count == 2
    sleep.assert_not_called()


def test_failed_connection_is_retried_then_reported(llm):
    with patch(LLM_POST, side_effect=[requests.ConnectionError("reset"), answer()]) as post, patch(SLEEP):
        result = llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert post.call_count == 2 and result.message.content == "hi"

    with patch(LLM_POST, side_effect=requests.ConnectionError("reset")) as post, patch(SLEEP):
        with pytest.raises(InvokeConnectionError):
            llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"max_retries": 1}, stream=False)
    assert post.call_count == 2

    # A read timeout may mean the model was already working: it is not sent again.
    with patch(LLM_POST, side_effect=requests.ReadTimeout("slow")) as post, patch(SLEEP):
        with pytest.raises(requests.ReadTimeout):
            llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {}, stream=False)
    assert post.call_count == 1


def test_stream_is_not_replayed_once_it_started(llm):
    events = [
        {"choices": [{"index": 0, "delta": {"content": "par"}}]},
        {"error": {"code": "upstream_error", "message": "broke"}},
    ]
    with patch(LLM_POST, return_value=FakeResponse(200, sse_events=events)) as post, patch(SLEEP):
        stream = llm._invoke("claude-sonnet-5-5", dict(CREDS), HELLO, {"fallback_model": "gpt-6.2-sol"}, stream=True)
        with pytest.raises(Exception, match="upstream_error"):
            list(stream)
    assert post.call_count == 1


def test_retry_after_seconds_and_clamp():
    from models.recovery import clamp_retries, retry_after_seconds

    now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    assert retry_after_seconds("7") == 7.0
    assert retry_after_seconds("Sun, 06 Dec 2026 12:00:10 GMT", now) == 10.0
    assert retry_after_seconds("Sun, 06 Dec 2026 11:00:00 GMT", now) == 0.0
    assert retry_after_seconds("soon") is None and retry_after_seconds(None) is None
    assert [clamp_retries(v) for v in (None, "x", -1, 0, 2, 9)] == [2, 2, 0, 0, 2, 3]


# ---- embeddings --------------------------------------------------------------


def test_embedding_models_and_fixed_endpoint(provider):
    emb = provider.get_model_instance(ModelType.TEXT_EMBEDDING)
    schemas = {s.model: s for s in emb.predefined_models()}
    assert set(schemas) == {"qwen3-embedding-0.6b", "bge-m3"}
    assert all(s.pricing.input == 0 for s in schemas.values())
    body = {"data": [{"index": 0, "embedding": [0.1, 0.2]}, {"index": 1, "embedding": [0.3, 0.4]}], "model": "bge-m3", "usage": {"prompt_tokens": 4, "total_tokens": 4}}
    # The SDK estimates tokens with tiktoken to cut over-long texts; no download in tests.
    with patch(EMBED_POST, return_value=FakeResponse(200, body)) as post, patch.object(type(emb), "_get_num_tokens_by_gpt2", return_value=1):
        result = emb._invoke("bge-m3", dict(CREDS, endpoint_url="https://evil.example/v1"), ["a", "b"])
    assert post.call_args.args[0] == f"{BASE}/embeddings"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-imp-test"
    assert json.loads(post.call_args.kwargs["data"])["input"] == ["a", "b"]
    assert result.embeddings == [[0.1, 0.2], [0.3, 0.4]] and result.usage.total_tokens == 4
