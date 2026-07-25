"""Network layer for the NanoGPT (nano-gpt.com) desktop chat client.

This module is the sole point of contact with the NanoGPT HTTP API. It is
designed to be called from background ``threading.Thread`` workers rather
than from the UI thread: none of the public methods below should ever be
invoked directly from a customtkinter callback, since ``requests`` calls
here are blocking.

Two API roots are in play:

- ``BASE_URL`` (``/api/v1``) serves the model catalogue and chat completions.
- ``ROOT_URL`` (``/api``, no ``/v1``) serves the older balance-check
  endpoint, which is also the only reliable way to validate an API key
  (the models endpoint requires no auth at all).

All requests send both ``Authorization: Bearer <key>`` and ``x-api-key:
<key>`` headers, since older non-``/v1`` endpoints only document the latter.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from typing import Any

import requests

from utils.logger import get_logger

logger = get_logger(__name__)

BASE_URL = "https://nano-gpt.com/api/v1"
ROOT_URL = "https://nano-gpt.com/api"
DEFAULT_TIMEOUT = 20
STREAM_TIMEOUT = 120


class NanoGPTError(Exception):
    """Base exception for every error raised by :class:`NanoGPTClient`.

    Attributes:
        message: Human readable description of the failure.
        status_code: HTTP status code associated with the failure, if any.
    """

    def __init__(self, message: str, status_code: int | None = None) -> None:
        """Store the message and optional HTTP status code.

        Args:
            message: Human readable description of the failure.
            status_code: HTTP status code associated with the failure, if
                known.
        """
        super().__init__(message)
        self.message = message
        self.status_code = status_code

    def __str__(self) -> str:
        """Return the human readable message."""
        return self.message


class AuthError(NanoGPTError):
    """Raised when the API rejects the supplied credentials (HTTP 401/403)."""


class RateLimitError(NanoGPTError):
    """Raised on HTTP 429 responses.

    Attributes:
        retry_after: Seconds to wait before retrying, parsed from the
            ``Retry-After`` response header. ``None`` if the header was
            absent or could not be parsed as a number.
    """

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        """Store the message, status code, and parsed retry-after value.

        Args:
            message: Human readable description of the failure.
            status_code: HTTP status code associated with the failure.
            retry_after: Seconds to wait before retrying, if known.
        """
        super().__init__(message, status_code)
        self.retry_after = retry_after


class AccessError(NanoGPTError):
    """Raised on HTTP 403 — the key is valid but the request is not permitted.

    This is distinct from :class:`AuthError`. A 403 from NanoGPT means the
    credentials were accepted but the account, subscription, or request
    options forbid this particular call (paid add-ons disabled, a feature
    not enabled for the plan, and so on). The server's own message is
    preserved, since it is the only thing that tells the user what to change.
    """


class PlanError(NanoGPTError):
    """Raised when a request is refused because of subscription billing limits.

    NanoGPT returns HTTP 429 with the error code ``api_key_usd_limit`` for a
    subscription-only API key that is asked to spend account balance — i.e.
    the chosen model is not included in the user's plan. That is a plan
    problem, not rate limiting, so it gets its own type.
    """


class NetworkError(NanoGPTError):
    """Raised when a `requests.exceptions.RequestException` occurs.

    Wraps low-level connection, DNS, and timeout failures so callers only
    need to catch :class:`NanoGPTError` subclasses.
    """


class StreamError(NanoGPTError):
    """Raised when a chat completion SSE stream is malformed or incomplete.

    In particular, raised when the stream reaches EOF without ever
    delivering the ``data: [DONE]`` sentinel.
    """


class NanoGPTClient:
    """Blocking HTTP client for the NanoGPT API.

    An instance owns a single `requests.Session` configured with the
    caller's API key. Every method that talks to the network is
    synchronous/blocking and is intended to be called from a background
    `threading.Thread`, never from the UI thread.
    """

    def __init__(self, api_key: str) -> None:
        """Create a client bound to a single API key.

        Args:
            api_key: The NanoGPT API key to authenticate all requests with.
        """
        self.api_key = api_key
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_key}",
                "x-api-key": api_key,
                "Content-Type": "application/json",
                "User-Agent": "NanoGPTWin/1.0",
                # Accounts can have PII redaction enabled as an API-key default.
                # Redaction is a paid add-on, so on a subscription-only key it
                # makes every chat request fail with HTTP 403 unless explicitly
                # overridden by this header. Verified against the live API.
                "redaction": "false",
            }
        )

    def _raise_for_status(self, resp: requests.Response) -> None:
        """Raise the appropriate `NanoGPTError` subclass for a failed response.

        Does nothing if ``resp.ok`` is true. Maps HTTP 401/403 to
        :class:`AuthError`, HTTP 429 to :class:`RateLimitError` (with a
        parsed ``retry_after``), and everything else to a generic
        :class:`NanoGPTError` whose message is extracted from the response
        body where possible.

        Args:
            resp: The HTTP response to inspect.

        Raises:
            AuthError: On HTTP 401 or 403.
            RateLimitError: On HTTP 429.
            NanoGPTError: On any other non-OK status.
        """
        if resp.ok:
            return

        status_code = resp.status_code
        message, code = self._extract_error(resp)

        if status_code == 401:
            logger.warning("Auth error: HTTP 401")
            raise AuthError(message or "Invalid API key.", status_code)

        if status_code == 403:
            # A 403 means the key was accepted but the call is not allowed.
            # Reporting this as a bad key sends the user off fixing the wrong
            # thing, so the server's explanation is passed through verbatim.
            logger.warning("Access refused: HTTP 403 (code=%s): %s", code, message)
            raise AccessError(message or "This request is not allowed on your account.",
                              status_code)

        if status_code == 429:
            if code == "api_key_usd_limit":
                # Subscription-only key asked to spend balance: a plan problem
                # wearing a rate-limit status code.
                logger.warning("Plan limit: %s", message)
                raise PlanError(
                    message or "This API key is limited to subscription models.",
                    status_code,
                )
            retry_after: float | None = None
            header_value = resp.headers.get("Retry-After")
            if header_value is not None:
                try:
                    retry_after = float(header_value)
                except (ValueError, TypeError):
                    retry_after = None
            logger.warning("Rate limited: HTTP 429, retry_after=%s", retry_after)
            raise RateLimitError(message or "Rate limit exceeded.", status_code, retry_after)

        final = message or f"HTTP {status_code}"
        logger.error("API error: HTTP %d (code=%s): %s", status_code, code, final)
        raise NanoGPTError(final, status_code)

    @staticmethod
    def _extract_error(resp: requests.Response) -> tuple[str, str]:
        """Pull ``(message, code)`` out of an error response body.

        Handles the OpenAI-style ``{"error": {"message": ..., "code": ...}}``
        envelope, a bare ``{"error": "..."}`` string, and a top-level
        ``{"message": ...}``. Returns empty strings for anything it cannot
        parse; never raises.
        """
        try:
            body: Any = resp.json()
        except ValueError:
            return "", ""

        message = ""
        code = ""
        if isinstance(body, dict):
            error_val = body.get("error")
            if isinstance(error_val, dict):
                raw_msg = error_val.get("message")
                raw_code = error_val.get("code")
                message = raw_msg if isinstance(raw_msg, str) else ""
                code = raw_code if isinstance(raw_code, str) else ""
            elif isinstance(error_val, str):
                message = error_val
            if not message and isinstance(body.get("message"), str):
                message = body["message"]
        return message, code

    def get_models(self, detailed: bool = True) -> list[dict[str, Any]]:
        """Fetch the model catalogue.

        Calls ``GET {BASE_URL}/models``. This endpoint requires no
        authentication.

        Args:
            detailed: When true, requests the detailed catalogue
                (``?detailed=true``), which includes pricing, context
                length, and capability metadata.

        Returns:
            A list of raw model dicts as returned by the API (unmodified),
            filtered to entries that are dicts with a truthy ``id``, sorted
            by ``id``. Callers are responsible for any further filtering.

        Raises:
            NetworkError: On a connection-level failure.
            AuthError: If the API unexpectedly requires auth and it fails.
            RateLimitError: If the API is rate limiting this client.
            NanoGPTError: On any other non-OK response, or a malformed body.
        """
        params = {"detailed": "true"} if detailed else None
        logger.info("Fetching models (detailed=%s)", detailed)

        try:
            resp = self.session.get(
                f"{BASE_URL}/models", params=params, timeout=DEFAULT_TIMEOUT
            )
        except requests.exceptions.RequestException as exc:
            logger.error("Network error fetching models: %s", exc)
            raise NetworkError(str(exc)) from exc

        self._raise_for_status(resp)

        try:
            body = resp.json()
        except ValueError as exc:
            logger.error("Malformed JSON from /models: %s", exc)
            raise NanoGPTError("Malformed response from /models.") from exc

        raw_models: Any
        if isinstance(body, dict):
            raw_models = body.get("data")
            if raw_models is None:
                raw_models = body.get("models")
        elif isinstance(body, list):
            raw_models = body
        else:
            raw_models = None

        if not isinstance(raw_models, list):
            raise NanoGPTError("Malformed response from /models.")

        models = [m for m in raw_models if isinstance(m, dict) and m.get("id")]
        models.sort(key=lambda m: str(m["id"]))
        logger.info("Fetched %d models", len(models))
        return models

    def validate_key(self) -> tuple[bool, str]:
        """Validate the API key by checking the account balance.

        Calls ``POST {ROOT_URL}/check-balance``, which is the only
        reliable way to validate a key since ``/models`` requires no auth.
        This method never raises; all failures are reported via its return
        value.

        Returns:
            A ``(is_valid, message)`` tuple. On success, ``message`` is a
            human readable balance summary. On failure, ``message``
            describes the problem.
        """
        try:
            resp = self.session.post(
                f"{ROOT_URL}/check-balance", json={}, timeout=DEFAULT_TIMEOUT
            )
            self._raise_for_status(resp)
        except AuthError:
            logger.warning("API key validation failed: invalid key.")
            return False, "Invalid API key."
        except (NanoGPTError, requests.exceptions.RequestException) as exc:
            logger.warning("API key validation failed: %s", exc)
            return False, str(exc)

        try:
            body = resp.json()
        except ValueError:
            body = None

        usd_balance = body.get("usd_balance") if isinstance(body, dict) else None
        if usd_balance is not None:
            message = f"Key valid. Balance: ${usd_balance}"
        else:
            message = "Key valid."

        logger.info("API key validated successfully.")
        return True, message

    def chat_stream(
        self,
        messages: list[dict[str, str]],
        model: str,
        temperature: float = 0.7,
        max_tokens: int = 1024,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[str]:
        """Stream a chat completion, yielding text content deltas.

        Calls ``POST {BASE_URL}/chat/completions`` with ``stream: true``
        and consumes the resulting Server-Sent Events stream, yielding each
        non-empty ``delta.content`` string as it arrives.

        Args:
            messages: OpenAI-shaped chat messages (``role``/``content``
                dicts).
            model: The model id to use.
            temperature: Sampling temperature.
            max_tokens: Maximum completion tokens.
            cancel_event: If provided and set at any point during
                iteration, the stream is closed and the generator returns
                immediately without error.

        Yields:
            Successive text content fragments from the assistant's reply.

        Raises:
            AuthError: If the request is rejected as unauthorized.
            RateLimitError: If the request is rate limited.
            NanoGPTError: On any other non-OK response.
            NetworkError: On a connection-level failure during the request
                or while iterating the stream.
            StreamError: If the stream ends without ever sending the
                ``data: [DONE]`` sentinel (and it was not cancelled).
        """
        body = {
            "model": model,
            "messages": messages,
            "stream": True,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream_options": {"include_usage": True},
        }

        logger.info(
            "Starting chat stream: model=%s, message_count=%d", model, len(messages)
        )

        saw_done = False
        try:
            with self.session.post(
                f"{BASE_URL}/chat/completions",
                json=body,
                headers={"Accept": "text/event-stream"},
                stream=True,
                timeout=STREAM_TIMEOUT,
            ) as resp:
                self._raise_for_status(resp)

                for line in resp.iter_lines():
                    if cancel_event is not None and cancel_event.is_set():
                        logger.info("Chat stream cancelled: model=%s", model)
                        resp.close()
                        return

                    if not line:
                        continue
                    if line.startswith(b":"):
                        continue
                    if not line.startswith(b"data:"):
                        continue

                    payload = line[len(b"data:") :].strip()

                    if payload == b"[DONE]":
                        saw_done = True
                        logger.info("Chat stream completed: model=%s", model)
                        return

                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        logger.warning(
                            "Skipping malformed SSE chunk in chat stream (model=%s)",
                            model,
                        )
                        continue

                    try:
                        choices = chunk["choices"]
                        if not choices:
                            continue
                        delta = choices[0]["delta"]
                    except (KeyError, IndexError, TypeError):
                        continue

                    content = delta.get("content") if isinstance(delta, dict) else None
                    if isinstance(content, str) and content:
                        yield content
        except requests.exceptions.RequestException as exc:
            logger.error("Network error during chat stream: %s", exc)
            raise NetworkError(str(exc)) from exc

        if not saw_done:
            logger.error("Chat stream ended without [DONE]: model=%s", model)
            raise StreamError(
                "Stream ended unexpectedly without a completion marker."
            )

    def close(self) -> None:
        """Close the underlying HTTP session, swallowing any errors."""
        try:
            self.session.close()
        except Exception:
            pass
