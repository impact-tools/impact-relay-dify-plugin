"""Offline tests: every HTTP call is mocked, no API key or network is used."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from dify_plugin.core.model_factory import ModelFactory
from dify_plugin.entities.model import ModelFeature, ModelPropertyKey, ModelType
from dify_plugin.entities.model.message import PromptMessageTool, UserPromptMessage
from dify_plugin.entities.model.provider import ModelProviderConfiguration
from dify_plugin.errors.model import CredentialsValidateFailedError

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://api.impact-relay.com/v1"
LLM_POST = "dify_plugin.interfaces.model.openai_compatible.llm.requests.post"
GET = "models.common.requests.get"
CREDS = {"api_key": "sk-imp-test"}

# scripts/catalog.json is written by scripts/generate_models.py from GET /v1/models.
CATALOG = {m["id"]: m for m in json.loads((ROOT / "scripts/catalog.json").read_text())}
FEATURED = ["gpt-6.2-sol", "claude-fable-5-2", "gemini-4-carbon", "claude-opus-5-5", "claude-sonnet-5-5", "grok-4.7"]


class FakeResponse:
    def __init__(self, status_code=200, body=None, sse_events=None):
        self.status_code = status_code
        self._body = body
        self._sse = sse_events
        self.headers = {"Content-Type": "text/event-stream" if sse_events else "application/json"}
        self.encoding = "utf-8"
        self.text = json.dumps(body) if body is not None else ""

    def json(self):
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
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.syspath_prepend(str(ROOT))
    from models.llm.llm import ImpactRelayLargeLanguageModel
    from provider.impact_relay import ImpactRelayProvider

    config = ModelProviderConfiguration(**yaml.safe_load((ROOT / "provider/impact_relay.yaml").read_text()))
    factory = ModelFactory(config, {ModelType.LLM: ImpactRelayLargeLanguageModel})
    return ImpactRelayProvider(config, factory)


def models_list(*ids):
    return FakeResponse(200, {"object": "list", "data": [{"id": i} for i in ids]})


def test_predefined_models_match_catalog(provider):
    from decimal import Decimal

    llm = provider.get_model_instance(ModelType.LLM)
    schemas = {s.model: s for s in llm.predefined_models()}
    assert set(schemas) == set(CATALOG)
    assert not any(i == "auto" or i.startswith("preset/") for i in schemas)
    assert not any("abliterated" in i or "uncensored" in i for i in schemas)
    for model_id, m in CATALOG.items():
        s = schemas[model_id]
        assert s.model_properties[ModelPropertyKey.CONTEXT_SIZE] == m["context_length"]
        max_rule = next(r for r in s.parameter_rules if r.name == "max_tokens")
        assert max_rule.max == m["max_output_tokens"]
        assert s.pricing.input == Decimal(str(m["pricing"]["input"]))
        assert s.pricing.output == Decimal(str(m["pricing"]["output"]))
        assert (ModelFeature.MULTI_TOOL_CALL in s.features) == ("tools" in m["capabilities"])
        assert (ModelFeature.VISION in s.features) == ("vision" in m["capabilities"])
        effort = [r for r in s.parameter_rules if r.name == "reasoning_effort"]
        assert (effort[0].options if effort else []) == (m["reasoning_efforts"] or [])


def test_featured_models_listed_first():
    position = yaml.safe_load((ROOT / "models/llm/_position.yaml").read_text())
    featured = [f for f in FEATURED if f in CATALOG]
    assert position[: len(featured)] == featured
    assert set(position) == set(CATALOG)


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


def test_custom_model_id_checked_against_list(provider):
    llm = provider.get_model_instance(ModelType.LLM)
    with patch(GET, return_value=models_list("gpt-6.2-sol", "auto", "preset/economy")):
        llm.validate_credentials("auto", dict(CREDS))
        llm.validate_credentials("preset/economy", dict(CREDS))
        with pytest.raises(CredentialsValidateFailedError):
            llm.validate_credentials("no-such-model", dict(CREDS))


def test_chat_goes_to_fixed_endpoint_with_tools_and_usage(provider):
    llm = provider.get_model_instance(ModelType.LLM)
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
                [UserPromptMessage(content="hello")],
                {"max_tokens": 16, "reasoning_effort": "low"},
                tools=[tool],
                stream=True,
            )
        )
    url = post.call_args.args[0]
    kwargs = post.call_args.kwargs
    body = kwargs["json"] if "json" in kwargs else json.loads(kwargs["data"])
    assert url == f"{BASE}/chat/completions"
    assert post.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-imp-test"
    assert body["model"] == "claude-sonnet-5-5"
    assert body["stream_options"] == {"include_usage": True}
    assert body["reasoning_effort"] == "low"
    assert body["tools"][0]["function"]["name"] == "get_time"
    text = "".join(c.delta.message.content for c in chunks if isinstance(c.delta.message.content, str))
    assert "hi" in text and "think" in text
    assert chunks[-1].delta.usage.completion_tokens == 1
