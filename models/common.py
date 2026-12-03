from collections.abc import Mapping

import requests
from dify_plugin.errors.model import CredentialsValidateFailedError

BASE_URL = "https://api.impact-relay.com/v1"
TIMEOUT = (10, 30)


def resolve_credentials(credentials: Mapping, **extra) -> dict:
    """Copy the credentials and pin the endpoint: users never supply a URL."""
    resolved = dict(credentials)
    resolved["endpoint_url"] = BASE_URL
    resolved.setdefault("mode", "chat")
    resolved.update(extra)
    return resolved


def list_model_ids(api_key: str) -> set[str]:
    """GET /v1/models: free, needs no balance, and answers 401 to a bad key.

    The list holds the language models available now, then `auto` and the
    account's presets (`preset/<slug>`).
    """
    try:
        response = requests.get(
            f"{BASE_URL}/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=TIMEOUT,
        )
    except requests.RequestException as e:
        raise CredentialsValidateFailedError(f"Could not reach Impact Relay: {type(e).__name__}") from e
    if response.status_code == 401:
        raise CredentialsValidateFailedError("Impact Relay rejected the API key (401). Check it on https://impact-relay.com/api-keys.")
    if response.status_code != 200:
        raise CredentialsValidateFailedError(
            f"Impact Relay answered {response.status_code} (request ID {response.headers.get('x-request-id', 'n/a')})."
        )
    try:
        return {m["id"] for m in response.json().get("data", [])}
    except (ValueError, KeyError, TypeError) as e:
        raise CredentialsValidateFailedError("Unexpected response from Impact Relay /v1/models.") from e
