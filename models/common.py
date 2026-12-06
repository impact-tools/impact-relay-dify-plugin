import hashlib
import threading
import time
from collections.abc import Mapping

import requests
from dify_plugin.errors.model import CredentialsValidateFailedError

BASE_URL = "https://api.impact-relay.com/v1"
TIMEOUT = (10, 30)

# A key's model list (models, `auto`, the account's presets) is kept in memory
# for this long, so the schema of a custom model costs one request, not one per call.
CATALOG_TTL = 300.0
_catalog_lock = threading.Lock()
_catalog_cache: dict[str, tuple[float, list[dict]]] = {}


def resolve_credentials(credentials: Mapping, **extra) -> dict:
    """Copy the credentials and pin the endpoint: users never supply a URL."""
    resolved = dict(credentials)
    resolved["endpoint_url"] = BASE_URL
    resolved.setdefault("mode", "chat")
    resolved.update(extra)
    return resolved


def list_models(api_key: str) -> list[dict]:
    """GET /v1/models: free, needs no balance, and answers 401 to a bad key.

    The list holds the language models available now, with context window,
    output limit, capabilities, reasoning levels and prices, then `auto` and
    the account's presets (`preset/<slug>`).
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
        raise CredentialsValidateFailedError("Impact Relay rejected the API key (401). Check the key in your Impact Relay account.")
    if response.status_code != 200:
        raise CredentialsValidateFailedError(
            f"Impact Relay answered {response.status_code} (request ID {response.headers.get('x-request-id', 'n/a')})."
        )
    try:
        data = response.json().get("data", [])
        return [m for m in data if isinstance(m["id"], str)]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise CredentialsValidateFailedError("Unexpected response from Impact Relay /v1/models.") from e


def list_model_ids(api_key: str) -> set[str]:
    return {m["id"] for m in list_models(api_key)}


def lookup_model(api_key: str, model: str) -> dict | None:
    """The live /v1/models entry of one model ID, or None.

    Never raises: a schema must still be built when the list can't be read.
    """
    if not api_key:
        return None
    cache_key = hashlib.sha256(api_key.encode()).hexdigest()
    now = time.monotonic()
    with _catalog_lock:
        cached = _catalog_cache.get(cache_key)
    if cached is None or now - cached[0] > CATALOG_TTL:
        try:
            cached = (now, list_models(api_key))
        except CredentialsValidateFailedError:
            return None
        with _catalog_lock:
            _catalog_cache[cache_key] = cached
    return next((m for m in cached[1] if m["id"] == model), None)


def clear_catalog_cache() -> None:
    with _catalog_lock:
        _catalog_cache.clear()
