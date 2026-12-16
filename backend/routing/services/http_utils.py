"""Shared HTTP retry, exponential backoff, and upstream error formatting utilities."""

import logging
from collections.abc import Callable, Sequence
from typing import Any

import httpx

RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})

_STATUS_REASON_FALLBACKS: dict[int, str] = {
    429: "Too Many Requests",
    502: "Bad Gateway",
    503: "Service Unavailable",
    504: "Gateway Timeout",
}


class UpstreamRequestError(Exception):
    """Internal error carrying formatted upstream HTTP details and transience flag."""

    def __init__(self, message: str, *, is_transient: bool = False) -> None:
        super().__init__(message)
        self.is_transient = is_transient


def format_upstream_http_detail(
    response: Any,
    message_keys: Sequence[str] = ("message", "reason", "error", "detail"),
) -> tuple[int | None, str]:
    """Extract exact HTTP status code, reason phrase, and upstream error message."""
    raw_status = getattr(response, "status_code", None)
    status_code = raw_status if type(raw_status) is int else None

    raw_phrase = getattr(response, "reason_phrase", None)
    reason_phrase = (
        raw_phrase.strip()
        if isinstance(raw_phrase, str) and raw_phrase.strip()
        else _STATUS_REASON_FALLBACKS.get(status_code or -1, "")
    )

    upstream_reason = ""
    try:
        err_payload = response.json()
    except Exception:
        err_payload = None

    if isinstance(err_payload, dict):
        for key in message_keys:
            val = err_payload.get(key)
            if isinstance(val, str) and val.strip():
                upstream_reason = val.strip()
                break
        if not upstream_reason and isinstance(err_payload.get("code"), str):
            upstream_reason = err_payload["code"].strip()

    if not upstream_reason:
        raw_text = getattr(response, "text", None)
        if isinstance(raw_text, str):
            snippet = " ".join(raw_text.strip().split())
            if snippet and not snippet.lstrip().startswith("<"):
                upstream_reason = snippet[:200]

    status_part = f"HTTP {status_code}" if status_code is not None else "HTTP error"
    if reason_phrase:
        status_part = f"{status_part} {reason_phrase}"
    if upstream_reason:
        return status_code, f"{status_part} - {upstream_reason}"
    return status_code, status_part


def fetch_json_with_retry(
    request_fn: Callable[[], Any],
    *,
    service_label: str,
    url: str,
    timeout_seconds: float,
    max_attempts: int,
    backoff_base_seconds: float,
    sleep_fn: Callable[[float], Any],
    logger: logging.Logger,
    message_keys: Sequence[str] = ("message", "reason", "error", "detail"),
    should_retry_http_error: Callable[[int | None, str, Any], bool] | None = None,
) -> Any:
    """Execute an HTTP GET call and parse JSON with backoff on transient failures."""
    attempts = max(1, max_attempts)

    for attempt in range(attempts):
        try:
            response = request_fn()
            response.raise_for_status()
            raw_status = getattr(response, "status_code", None)
            if type(raw_status) is int and raw_status >= 400:
                request = getattr(response, "request", None) or httpx.Request("GET", url)
                raise httpx.HTTPStatusError(
                    f"HTTP {raw_status}",
                    request=request,
                    response=response,
                )
            return response.json()
        except httpx.TimeoutException as exc:
            if attempt < attempts - 1:
                delay = backoff_base_seconds * (2**attempt)
                logger.warning(
                    "%s request timed out (%s) (attempt %d/%d); retrying in %.1fs.",
                    service_label,
                    exc,
                    attempt + 1,
                    attempts,
                    delay,
                )
                sleep_fn(delay)
                continue
            detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            raise UpstreamRequestError(
                f"{service_label} timed out after {attempts} attempts "
                f"({timeout_seconds:.1f}s timeout): {detail}",
                is_transient=True,
            ) from exc
        except httpx.HTTPStatusError as exc:
            status_code, detail = format_upstream_http_detail(
                exc.response, message_keys=message_keys
            )
            is_retryable_status = status_code in RETRYABLE_STATUS_CODES
            allow_retry = is_retryable_status and (
                should_retry_http_error is None
                or should_retry_http_error(status_code, detail, exc.response)
            )
            if allow_retry:
                if attempt < attempts - 1:
                    delay = backoff_base_seconds * (2**attempt)
                    logger.warning(
                        "%s returned %s (attempt %d/%d); retrying in %.1fs.",
                        service_label,
                        detail,
                        attempt + 1,
                        attempts,
                        delay,
                    )
                    sleep_fn(delay)
                    continue
                raise UpstreamRequestError(
                    f"{service_label} failed after {attempts} attempts: {detail}",
                    is_transient=True,
                ) from exc
            raise UpstreamRequestError(
                f"{service_label} failed: {detail}",
                is_transient=is_retryable_status,
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            detail = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
            raise UpstreamRequestError(
                f"Failed to query {service_label}: {detail}",
                is_transient=False,
            ) from exc

    raise UpstreamRequestError(
        f"{service_label} failed after exhausting retries.",
        is_transient=True,
    )
