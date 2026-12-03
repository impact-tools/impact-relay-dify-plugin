from collections.abc import Mapping

from dify_plugin import ModelProvider

from models.common import list_model_ids


class ImpactRelayProvider(ModelProvider):
    def validate_provider_credentials(self, credentials: Mapping) -> None:
        # Listing models is free and checks the key without a paid chat request.
        list_model_ids(credentials["api_key"])
