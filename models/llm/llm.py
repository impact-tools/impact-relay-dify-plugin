import json
from collections.abc import Generator, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

import requests
from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities import I18nObject
from dify_plugin.entities.model import (
    AIModelEntity,
    ModelFeature,
    ModelPropertyKey,
    ParameterRule,
    ParameterType,
    PriceConfig,
)
from dify_plugin.entities.model.llm import LLMResult, LLMUsage
from dify_plugin.entities.model.message import (
    AssistantPromptMessage,
    PromptMessage,
    PromptMessageFunction,
    PromptMessageTool,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from pydantic import TypeAdapter

from models.common import BASE_URL, list_model_ids, lookup_model, resolve_credentials
from models.recovery import DEFAULT_MAX_RETRIES, MAX_RETRIES_LIMIT, Outcome, clamp_retries, send_with_recovery

CHAT_URL = f"{BASE_URL}/chat/completions"
# Connect timeout, and the read timeout main.py gives a request (MAX_REQUEST_TIMEOUT).
CHAT_TIMEOUT = (10, 300)
AUTO = "auto"
PRESET_PREFIX = "preset/"

# Parameters the plugin acts on itself; they are never sent to the API.
PLUGIN_PARAMETERS = ("fallback_model", "max_retries", "preset")

DEFAULT_CONTEXT_SIZE = 128000
DEFAULT_MAX_OUTPUT = 8192
FROM_LIST = "from_list"


def _filled(value) -> bool:
    return value is not None and str(value).strip() != ""


def preset_model_id(preset) -> str | None:
    """`my-preset` or `preset/my-preset` -> `preset/my-preset`; empty -> None."""
    slug = str(preset or "").strip()
    if slug.startswith(PRESET_PREFIX):
        slug = slug[len(PRESET_PREFIX) :]
    return f"{PRESET_PREFIX}{slug}" if slug else None


def recovery_rules() -> list[ParameterRule]:
    """The fallback and retry settings every Impact Relay model takes."""
    return [
        ParameterRule(
            name="fallback_model",
            label=I18nObject(en_US="Fallback model"),
            type=ParameterType.STRING,
            help=I18nObject(
                en_US="A model ID, auto or preset/<slug>. The plugin sends the request to it when this model fails "
                "with 404, 429 or 5xx, or can't be reached, before any part of the answer has arrived. "
                "Left empty, no other model is tried."
            ),
            required=False,
        ),
        ParameterRule(
            name="max_retries",
            label=I18nObject(en_US="Max retries"),
            type=ParameterType.INT,
            help=I18nObject(
                en_US="How many times the plugin sends the request again to the same model after 429, 500, 502, 503, "
                "504 or a failed connection. It waits for Retry-After, or 0.5, 1 and 2 seconds, up to 20 seconds in all."
            ),
            required=False,
            default=DEFAULT_MAX_RETRIES,
            min=0,
            max=MAX_RETRIES_LIMIT,
        ),
    ]


class ImpactRelayLargeLanguageModel(OAICompatLargeLanguageModel):
    def _chat_credentials(self, model: str, credentials: Mapping) -> dict:
        """Pin the endpoint and take tool support from the model's schema."""
        resolved = resolve_credentials(credentials)
        schema = self.get_model_schema(model, resolved)
        features = (schema.features if schema else None) or []
        resolved["function_calling_type"] = "tool_call" if ModelFeature.MULTI_TOOL_CALL in features else "no_call"
        return resolved

    # ---- request -----------------------------------------------------------

    def _request_body(
        self,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        parameters: dict,
        tools: list[PromptMessageTool] | None,
        stop: list[str] | None,
        stream: bool,
        user: str | None,
    ) -> dict:
        """The Chat Completions body, without `model`: that is set per attempt."""
        parameters = {k: v for k, v in parameters.items() if _filled(v)}
        response_format = parameters.pop("response_format", None)
        json_schema = parameters.pop("json_schema", None)
        if response_format == "json_schema":
            if not json_schema:
                raise ValueError("Must define JSON Schema when the response format is json_schema")
            try:
                schema = TypeAdapter(dict[str, Any]).validate_json(json_schema)
            except Exception as e:
                raise ValueError(f"not correct json_schema format: {json_schema}") from e
            parameters["response_format"] = {"type": "json_schema", "json_schema": schema}
        elif response_format:
            parameters["response_format"] = {"type": response_format}

        body: dict = {"stream": stream, **parameters}
        if stream:
            # The last chunk then carries usage and usage.cost.
            body["stream_options"] = {"include_usage": True}
        body["messages"] = [self._convert_prompt_message_to_dict(m, credentials) for m in prompt_messages]
        if tools:
            body.setdefault("tool_choice", "auto")
            body["tools"] = [PromptMessageFunction(function=tool).model_dump() for tool in tools]
        if stop:
            body["stop"] = stop
        if user:
            body["user"] = user
        return body

    def _invoke(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        model_parameters: dict,
        tools: list[PromptMessageTool] | None = None,
        stop: list[str] | None = None,
        stream: bool = True,
        user: str | None = None,
    ) -> LLMResult | Generator:
        resolved = self._chat_credentials(model, credentials)
        parameters = dict(model_parameters)
        fallback_model = str(parameters.pop("fallback_model", None) or "").strip() or None
        max_retries = clamp_retries(parameters.pop("max_retries", DEFAULT_MAX_RETRIES))
        preset = parameters.pop("preset", None)

        # `auto` with a preset chosen in its parameters is a request to that preset.
        target = (preset_model_id(preset) if model == AUTO else None) or model

        if resolved["function_calling_type"] != "tool_call":
            tools = None
        body = self._request_body(resolved, prompt_messages, parameters, tools, stop, stream, user)
        headers = {
            "Content-Type": "application/json",
            "Accept-Charset": "utf-8",
            "Authorization": f"Bearer {resolved['api_key']}",
        }

        def send(model_id: str) -> requests.Response:
            payload = json.dumps({"model": model_id, **body}, ensure_ascii=False, allow_nan=False)
            return requests.post(
                CHAT_URL,
                headers=headers,
                data=payload.encode("utf-8", "backslashreplace"),
                timeout=CHAT_TIMEOUT,
                stream=stream,
            )

        outcome = send_with_recovery(send, target, fallback_model, max_retries)
        response = outcome.response
        if response is None or response.status_code != 200:
            raise self._invoke_error(outcome)
        if response.encoding is None or response.encoding == "ISO-8859-1":
            response.encoding = "utf-8"

        # The model that answered: the one smart routing chose for `auto` or a
        # preset, otherwise the model (or fallback model) the request went to.
        # Usage is priced with this model's schema.
        served = response.headers.get("x-impact-routed-model") or outcome.model

        if stream:
            return self._handle_generate_stream_response(served, resolved, response, prompt_messages, tools=tools)
        with response:
            result = self._handle_generate_response(served, resolved, response, prompt_messages, tools=tools)
        result.model = served
        return result

    @staticmethod
    def _invoke_error(outcome: Outcome) -> InvokeError:
        """The last failure, with what the plugin tried. The key is never in it."""
        tried = ", ".join(f"{a.model}: {a.status or 'no connection'}" for a in outcome.attempts)
        response = outcome.response
        if response is None:
            return InvokeConnectionError(f"Could not reach Impact Relay ({type(outcome.error).__name__}). Tried {tried}.")
        with response:
            status = response.status_code
            try:
                error = response.json().get("error") or {}
            except (ValueError, AttributeError):
                error = {}
        detail = f"{error.get('code', 'error')}: {error.get('message', '')}".strip() if isinstance(error, dict) else "error"
        request_id = response.headers.get("x-request-id", "n/a")
        message = f"Impact Relay answered {status} {detail} (request ID {request_id}). Tried {tried}."
        if status == 401:
            return InvokeAuthorizationError(message)
        if status == 429:
            return InvokeRateLimitError(message)
        if status >= 500:
            return InvokeServerUnavailableError(message)
        return InvokeBadRequestError(message)

    # ---- usage -------------------------------------------------------------

    def _get_response_usage(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        message: AssistantPromptMessage,
        usage: dict | None,
        tools: list[PromptMessageTool] | None = None,
    ) -> LLMUsage:
        """Token counts from the response; the total price is the billed `usage.cost`.

        The prompt and completion prices stay the list prices of the model that
        answered times its tokens. Their sum can differ from the total: cached
        input is billed lower, web search and image descriptions are billed extra.
        """
        result = super()._get_response_usage(model, credentials, prompt_messages, message, usage, tools)
        cost = (usage or {}).get("cost")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
            try:
                result.total_price = Decimal(str(cost)).quantize(Decimal("0.0000001"))
                result.currency = "USD"
            except InvalidOperation:
                pass
        return result

    # ---- model setup -------------------------------------------------------

    def validate_credentials(self, model: str, credentials: dict) -> None:
        # Free check: the key must be accepted and the model ID (a model,
        # `auto` or `preset/<slug>`) must be in the account's model list.
        ids = list_model_ids(credentials["api_key"])
        if model not in ids:
            raise CredentialsValidateFailedError(f"Model '{model}' is not in this key's model list (GET /v1/models).")

    def get_customizable_model_schema(self, model: str, credentials: dict) -> AIModelEntity:
        """The schema of a model added by ID, read from the key's live model list.

        Context window, output limit, tool and image support, reasoning levels
        and prices come from GET /v1/models (kept for five minutes). A value the
        user typed in the model's form wins; without the list, defaults apply.
        """
        resolved = resolve_credentials(credentials)
        live = lookup_model(resolved.get("api_key", ""), model) or {}
        capabilities = live.get("capabilities") or []
        pricing = live.get("pricing") or {}

        def setting(key: str, live_value, default):
            typed = resolved.get(key)
            if _filled(typed) and typed != FROM_LIST:
                return typed
            return live_value if live_value is not None else default

        context_size = int(setting("context_size", live.get("context_length"), DEFAULT_CONTEXT_SIZE))
        max_output = int(setting("max_tokens_to_sample", live.get("max_output_tokens"), DEFAULT_MAX_OUTPUT))
        tool_call = setting(
            "function_calling_type", ("tool_call" if "tools" in capabilities else "no_call") if live else None, "tool_call"
        )
        vision = setting("vision_support", ("support" if "vision" in capabilities else "not_support") if live else None, "not_support")

        features = []
        if "reasoning" in capabilities:
            features.append(ModelFeature.AGENT_THOUGHT)
        if tool_call == "tool_call":
            features += [ModelFeature.TOOL_CALL, ModelFeature.MULTI_TOOL_CALL, ModelFeature.STREAM_TOOL_CALL]
        if vision == "support":
            features.append(ModelFeature.VISION)
        features.append(ModelFeature.STRUCTURED_OUTPUT)

        rules = [
            ParameterRule.model_validate({"name": "temperature", "use_template": "temperature"}),
            ParameterRule.model_validate({"name": "top_p", "use_template": "top_p"}),
            ParameterRule.model_validate(
                {"name": "max_tokens", "use_template": "max_tokens", "default": min(8192, max_output), "min": 1, "max": max_output}
            ),
        ]
        efforts = [e for e in (live.get("reasoning_efforts") or []) if isinstance(e, str)]
        if efforts:
            rules.append(
                ParameterRule(
                    name="reasoning_effort",
                    label=I18nObject(en_US="Reasoning effort"),
                    type=ParameterType.STRING,
                    help=I18nObject(en_US="How much the model reasons before it answers. Left empty, the model's own default applies."),
                    required=False,
                    options=efforts,
                )
            )
        rules.append(
            ParameterRule(
                name="response_format",
                label=I18nObject(en_US="Response format"),
                type=ParameterType.STRING,
                help=I18nObject(en_US="text, any JSON object, or JSON that follows the schema below."),
                required=False,
                options=["text", "json_object", "json_schema"],
            )
        )
        rules.append(ParameterRule.model_validate({"name": "json_schema", "use_template": "json_schema"}))
        rules += recovery_rules()

        price = None
        if "input" in pricing and "output" in pricing:
            try:
                price = PriceConfig(
                    input=Decimal(str(pricing["input"])),
                    output=Decimal(str(pricing["output"])),
                    unit=Decimal("0.000001"),
                    currency="USD",
                )
            except InvalidOperation:
                price = None

        entity = super().get_customizable_model_schema(
            model,
            {
                **resolved,
                "context_size": str(context_size),
                "max_tokens_to_sample": str(max_output),
                "function_calling_type": "no_call",
                "vision_support": "not_support",
            },
        )
        entity.label = I18nObject(en_US=str(live.get("display_name") or model))
        entity.features = features
        entity.model_properties[ModelPropertyKey.CONTEXT_SIZE] = context_size
        entity.parameter_rules = rules
        entity.pricing = price
        return entity

    def get_num_tokens(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        tools: list[PromptMessageTool] | None = None,
    ) -> int:
        return super().get_num_tokens(model, resolve_credentials(credentials), prompt_messages, tools)
