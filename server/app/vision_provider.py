from __future__ import annotations

import json
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"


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
    """Send a bounded batch of private JPEG frames to OpenRouter and return JSON.

    Images are held in memory only. This function does not persist or log frame data.
    """
    if not api_key.strip():
        raise OpenRouterVisionError("OpenRouter API key is not configured")
    if not model.strip():
        raise OpenRouterVisionError("OpenRouter vision model is not configured")
    if not prompt.strip() or not images:
        raise OpenRouterVisionError("A prompt and at least one image are required")

    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    content.extend(
        {
            "type": "image_url",
            "image_url": {"url": "data:image/jpeg;base64," + image},
        }
        for image in images
    )
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.1,
        "max_tokens": 1800,
        "response_format": {"type": "json_object"},
    }
    request = Request(
        OPENROUTER_CHAT_URL,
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
    try:
        with send(request, timeout=timeout) as response:
            response_payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace").strip()
        raise OpenRouterVisionError(
            f"HTTP {exc.code}: {detail[:500] or 'provider rejected the request'}"
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise OpenRouterVisionError(f"request failed: {type(exc).__name__}: {exc}") from exc
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OpenRouterVisionError("provider returned an unreadable response") from exc

    try:
        message = response_payload["choices"][0]["message"]
        raw_content = message.get("content")
    except (KeyError, IndexError, TypeError) as exc:
        raise OpenRouterVisionError("provider returned no completion content") from exc

    if isinstance(raw_content, list):
        raw_content = "".join(
            str(part.get("text", ""))
            for part in raw_content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    if not isinstance(raw_content, str) or not raw_content.strip():
        raise OpenRouterVisionError("provider returned an empty completion")
    try:
        result = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        raise OpenRouterVisionError(
            f"provider returned invalid JSON at line {exc.lineno}, column {exc.colno}"
        ) from exc
    if not isinstance(result, dict):
        raise OpenRouterVisionError("provider JSON response must be an object")

    usage = response_payload.get("usage", {})
    return {
        "result": result,
        "model": str(response_payload.get("model") or model)[:160],
        "usage": usage if isinstance(usage, dict) else {},
    }
