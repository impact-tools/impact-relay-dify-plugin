"""Retries and model fallback for one chat request, done by the plugin.

Only failures that arrive as an HTTP status (or a failed connection) before any
part of the answer are recovered here. Once a response is 200 the plugin hands
it to Dify and never replays it, so a stream that breaks midway is not retried.

Which statuses are worth another try follows https://impact-relay.com/docs/api/errors:

- 500, 502, 504: retry.
- 429, and 503 `server_is_overloaded`: retry after `Retry-After`.
- 404 `model_not_found` (unknown or temporarily unavailable model) and
  503 `upstream_unavailable`: the same model won't answer; go to the fallback model.
- 400, 401, 402, 413: the request, the key or the balance is the problem; stop.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
FALLBACK_ONLY_STATUSES = frozenset({404})
MAX_RETRIES_LIMIT = 3
DEFAULT_MAX_RETRIES = 2
# The longest the plugin sleeps between attempts of one request, all waits together.
WAIT_BUDGET_SECONDS = 20.0
BACKOFF_SECONDS = (0.5, 1.0, 2.0)
CONNECT_ERRORS = (requests.exceptions.ConnectionError, requests.exceptions.ConnectTimeout)


@dataclass
class Attempt:
    model: str
    status: int | None  # None: the connection failed
    code: str | None = None
    request_id: str | None = None
    waited: float = 0.0


@dataclass
class Outcome:
    response: requests.Response | None
    model: str
    attempts: list[Attempt] = field(default_factory=list)
    error: Exception | None = None


def clamp_retries(value) -> int:
    try:
        return max(0, min(MAX_RETRIES_LIMIT, int(value)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_RETRIES


def retry_after_seconds(value: str | None, now: datetime | None = None) -> float | None:
    """`Retry-After` as seconds: a number of seconds or an HTTP date."""
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def error_code(response: requests.Response) -> str | None:
    try:
        error = response.json().get("error")
        return error.get("code") if isinstance(error, dict) else None
    except (ValueError, AttributeError):
        return None


def send_with_recovery(
    send: Callable[[str], requests.Response],
    model: str,
    fallback_model: str | None = None,
    max_retries: int = DEFAULT_MAX_RETRIES,
    sleep: Callable[[float], None] | None = None,
) -> Outcome:
    """Call `send(model)` until a response is 200 or nothing is left to try.

    Each model gets one attempt plus up to `max_retries` retries; the fallback
    model, when set and different, is tried after the first model gives up.
    The outcome holds the last response (the caller reports its error when it
    isn't 200) or the last connection error, and every attempt made.
    """
    sleep = sleep or time.sleep
    models = [model]
    if fallback_model and fallback_model != model:
        models.append(fallback_model)
    outcome = Outcome(response=None, model=model)
    budget = WAIT_BUDGET_SECONDS

    for current in models:
        outcome.model = current
        for attempt in range(max_retries + 1):
            outcome.error = None
            try:
                response = send(current)
            except CONNECT_ERRORS as e:
                if outcome.response is not None:
                    outcome.response.close()
                outcome.response, outcome.error = None, e
                status, code, request_id, wait = None, None, None, None
            else:
                if outcome.response is not None:
                    outcome.response.close()
                outcome.response = response
                status = response.status_code
                if status == 200:
                    outcome.attempts.append(Attempt(current, status, request_id=response.headers.get("x-request-id")))
                    return outcome
                code = error_code(response)
                request_id = response.headers.get("x-request-id")
                wait = retry_after_seconds(response.headers.get("Retry-After"))

            record = Attempt(current, status, code, request_id)
            outcome.attempts.append(record)

            if status is not None and status not in RETRY_STATUSES and status not in FALLBACK_ONLY_STATUSES:
                return outcome  # 400, 401, 402, 413...: no model would answer differently
            same_model_may_answer = status is None or (status in RETRY_STATUSES and code != "upstream_unavailable")
            if not same_model_may_answer or attempt == max_retries:
                break
            if wait is None:
                wait = BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)]
            if wait > budget:
                break  # the server asks for a longer wait than the plugin holds a request for
            sleep(wait)
            budget -= wait
            record.waited = wait
    return outcome
