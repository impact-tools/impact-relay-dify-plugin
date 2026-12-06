from dify_plugin.entities.model import AIModelEntity, EmbeddingInputType
from dify_plugin.entities.model.text_embedding import TextEmbeddingResult
from dify_plugin.interfaces.model.openai_compatible.text_embedding import OAICompatEmbeddingModel

from models.common import resolve_credentials


class ImpactRelayTextEmbeddingModel(OAICompatEmbeddingModel):
    """POST /v1/embeddings on the fixed Impact Relay endpoint."""

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: str | None = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT,
    ) -> TextEmbeddingResult:
        return super()._invoke(model, resolve_credentials(credentials), texts, user, input_type)

    def validate_credentials(self, model: str, credentials: dict) -> None:
        # Embeds the word "ping": embeddings are free and need no balance.
        super().validate_credentials(model, resolve_credentials(credentials))

    def get_customizable_model_schema(self, model: str, credentials: dict) -> AIModelEntity:
        resolved = resolve_credentials(credentials)
        if not str(resolved.get("context_size") or "").strip():
            resolved["context_size"] = "8192"
        return super().get_customizable_model_schema(model, resolved)
