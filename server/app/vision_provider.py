from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


LOG = logging.getLogger(__name__)
OPENROUTER_RESPONSES_URL = "https://openrouter.ai/api/v1/responses"
MAX_ATTEMPTS = 3
RETRYABLE_HTTP_STATUS = {408, 425, 429, 500, 502, 503, 504}


def _retry_delay(exc: HTTPError, attempt: int) -> float:
    """Use Retry-After when supplied, otherwise a short bounded backoff."""
    retry_after = exc.headers.get("Retry-After") if exc.headers else None
    if retry_after:
        try:
            return min(8.0, max(0.0, float(retry_after)))
        except (TypeError, ValueError):
            pass
    return min(4.0, 1.0 * (2 ** (attempt - 1)))


class OpenRouterVisionError(RuntimeError):
    """A Stage 3 OpenRouter vision request failed or returned invalid JSON."""


def evaluate_openrouter_vision(
    *,
    api_key: str,
    model: str,
    prompt: str,
    images: list[str],
    opener: Callable[..., Any] | None = None,
    timeout: int = 150,
) -> dict[str, Any]:
    """Send a bounded batch of private JPEG frames to OpenRouter Responses API.

    Images are held in memory only. This function does not persist or log frame data.
    """
    if not api_key.strip():
        raise OpenRouterVisionError("OpenRouter API key is not configured")
    if not model.strip():
        raise OpenRouterVisionError("OpenRouter vision model is not configured")
    if not prompt.strip() or not images:
        raise OpenRouterVisionError("A prompt and at least one image are required")

    content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
    content.extend(
        {
            "type": "input_image",
            "image_url": "data:image/jpeg;base64," + image,
            "detail": "auto",
        }
        for image in images
    )
    payload = {
        "model": model,
        "input": [{"role": "user", "content": content}],
        # This is a structured classification task, not a reasoning task. Disable
        # reasoning tokens so the response budget is reserved for the required JSON.
        "reasoning": {"enabled": False},
        "max_output_tokens": 4096,
        "temperature": 0.1,
        "text": {"format": {"type": "json_object"}},
        "stream": False,
    }
    request = Request(
        OPENROUTER_RESPONSES_URL,
        data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "HTTP-Referer": "https://pages.ikoyski.top/Playframe/",
            "X-OpenRouter-Title": "Playframe Stage 3 Vision",
        },
        method="POST",
    )
    send = opener or urlopen
    response_payload: Any = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with send(request, timeout=timeout) as response:
                response_payload = json.loads(response.read().decode("utf-8"))
            break
        except HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace").strip()
            if exc.code in RETRYABLE_HTTP_STATUS and attempt < MAX_ATTEMPTS:
                delay = _retry_delay(exc, attempt)
                LOG.warning(
                    "OpenRouter Stage 3 returned HTTP %s (attempt %s/%s); retrying in %.1fs",
                    exc.code,
                    attempt,
                    MAX_ATTEMPTS,
                    delay,
                )
                time.sleep(delay)
                continue
            raise OpenRouterVisionError(
                f"HTTP {exc.code} after {attempt} attempt(s): "
                f"{detail[:500] or 'provider rejected the request'}"
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            if attempt < MAX_ATTEMPTS:
                delay = min(4.0, 1.0 * (2 ** (attempt - 1)))
                LOG.warning(
                    "OpenRouter Stage 3 request failed (%s, attempt %s/%s); retrying in %.1fs",
                    type(exc).__name__,
                    attempt,
                    MAX_ATTEMPTS,
                    delay,
                )
                time.sleep(delay)
                continue
            raise OpenRouterVisionError(
                f"request failed after {attempt} attempts: {type(exc).__name__}: {exc}"
            ) from exc
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenRouterVisionError("provider returned an unreadable response") from exc

    if not isinstance(response_payload, dict):
        raise OpenRouterVisionError("provider returned an invalid response object")
    status = response_payload.get("status")
    if status not in {None, "completed"}:
        incomplete = response_payload.get("incomplete_details")
        incomplete_reason = (
            incomplete.get("reason") if isinstance(incomplete, dict) else None
        )
        error = response_payload.get("error")
        error_message = (
            error.get("message")[:240]
            if isinstance(error, dict) and isinstance(error.get("message"), str)
            else None
        )
        error_type = response_payload.get("error_type")
        details = [f"status={status}"]
        if incomplete_reason:
            details.append(f"reason={incomplete_reason}")
        if error_type:
            details.append(f"error_type={str(error_type)[:80]}")
        if error_message:
            details.append(f"error={error_message}")
        raise OpenRouterVisionError(
            "provider response did not complete (" + ", ".join(details) + ")"
        )

    output = response_payload.get("output")
    if not isinstance(output, list):
        raise OpenRouterVisionError("provider response contained no output items")
    raw_content = ""
    for item in reversed(output):
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        parts = item.get("content")
        if not isinstance(parts, list):
            continue
        raw_content = "".join(
            str(part.get("text", ""))
            for part in parts
            if isinstance(part, dict) and part.get("type") == "output_text"
        )
        if raw_content:
            break
    if not raw_content.strip():
        raise OpenRouterVisionError("provider returned no output_text content")
    try:
        result = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        raise OpenRouterVisionError(
            f"provider returned invalid JSON at line {exc.lineno}, column {exc.colno}"
        ) from exc
    if not isinstance(result, dict):
        raise OpenRouterVisionError("provider JSON response must be an object")

    raw_usage = response_payload.get("usage", {})
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    normalized_usage = {
        **usage,
        "prompt_tokens": usage.get("input_tokens", usage.get("prompt_tokens", "unknown")),
        "completion_tokens": usage.get("output_tokens", usage.get("completion_tokens", "unknown")),
    }
    return {
        "result": result,
        "model": str(response_payload.get("model") or model)[:160],
        "usage": normalized_usage,
    }
