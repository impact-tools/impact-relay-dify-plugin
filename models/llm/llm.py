from collections.abc import Generator, Mapping

from dify_plugin import OAICompatLargeLanguageModel
from dify_plugin.entities.model import AIModelEntity, ModelFeature
from dify_plugin.entities.model.llm import LLMResult
from dify_plugin.entities.model.message import PromptMessage, PromptMessageTool
from dify_plugin.errors.model import CredentialsValidateFailedError

from models.common import list_model_ids, resolve_credentials


class ImpactRelayLargeLanguageModel(OAICompatLargeLanguageModel):
    def _chat_credentials(self, model: str, credentials: Mapping) -> dict:
        resolved = resolve_credentials(credentials)
        # Predefined models declare tool support in their YAML; customizable
        # models set function_calling_type in their credential form.
        if "function_calling_type" not in resolved:
            schema = self.get_model_schema(model, resolved)
            if schema and ModelFeature.MULTI_TOOL_CALL in (schema.features or []):
                resolved["function_calling_type"] = "tool_call"
        return resolved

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
        model_parameters = dict(model_parameters)
        if stream:
            # The last chunk then carries usage, so Dify records the billed tokens.
            model_parameters["stream_options"] = {"include_usage": True}
        return super()._invoke(
            model,
            self._chat_credentials(model, credentials),
            prompt_messages,
            model_parameters,
            tools,
            stop,
            stream,
            user,
        )

    def validate_credentials(self, model: str, credentials: dict) -> None:
        # Free check: the key must be accepted and the model ID (a model,
        # `auto` or `preset/<slug>`) must be in the account's model list.
        ids = list_model_ids(credentials["api_key"])
        if model not in ids:
            raise CredentialsValidateFailedError(
                f"Model '{model}' is not in this key's model list. See https://impact-relay.com/models."
            )

    def get_customizable_model_schema(self, model: str, credentials: dict) -> AIModelEntity:
        return super().get_customizable_model_schema(model, resolve_credentials(credentials))

    def get_num_tokens(
        self,
        model: str,
        credentials: dict,
        prompt_messages: list[PromptMessage],
        tools: list[PromptMessageTool] | None = None,
    ) -> int:
        return super().get_num_tokens(model, resolve_credentials(credentials), prompt_messages, tools)
