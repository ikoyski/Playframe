import io
import json
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from app.vision_provider import OpenRouterVisionError, evaluate_openrouter_vision


class FakeResponse:
    def __init__(self, body):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.body


class OpenRouterVisionTests(unittest.TestCase):
    def test_sends_images_and_parses_structured_json(self):
        captured = {}

        def opener(request, timeout):
            captured["request"] = request
            captured["timeout"] = timeout
            return FakeResponse({
                "model": "qwen/qwen3.7-flash",
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps({"assessments": []})}],
                }],
                "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
            })

        result = evaluate_openrouter_vision(
            api_key="test-key",
            model="qwen/qwen3.7-flash",
            prompt="Assess the frames",
            images=["/9j/4AAQSkZJRg=="],
            opener=opener,
        )
        sent = json.loads(captured["request"].data.decode("utf-8"))
        self.assertEqual(sent["model"], "qwen/qwen3.7-flash")
        self.assertEqual(sent["input"][0]["content"][1]["type"], "input_image")
        self.assertEqual(
            sent["input"][0]["content"][1]["image_url"],
            "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
        )
        self.assertEqual(sent["text"]["format"]["type"], "json_object")
        self.assertEqual(sent["reasoning"], {"enabled": False})
        self.assertEqual(sent["max_output_tokens"], 4096)
        self.assertEqual(result["result"], {"assessments": []})
        self.assertEqual(result["usage"]["prompt_tokens"], 100)
        self.assertEqual(result["usage"]["completion_tokens"], 20)

    def test_incomplete_response_reports_output_limit_reason(self):
        def opener(request, timeout):
            return FakeResponse({
                "model": "deepseek/deepseek-v4.1-flash-1214",
                "status": "incomplete",
                "incomplete_details": {"reason": "max_output_tokens"},
                "output": [],
                "usage": {"input_tokens": 500, "output_tokens": 1800},
            })

        with self.assertRaisesRegex(
            OpenRouterVisionError,
            r"status=incomplete, reason=max_output_tokens",
        ):
            evaluate_openrouter_vision(
                api_key="test-key",
                model="deepseek/deepseek-v4.1-flash-1214",
                prompt="Assess the frames",
                images=["/9j/4AAQSkZJRg=="],
                opener=opener,
            )

    def test_retries_transient_502_then_succeeds(self):
        attempts = []

        def opener(request, timeout):
            attempts.append((request, timeout))
            if len(attempts) < 3:
                raise HTTPError(
                    request.full_url,
                    502,
                    "Bad Gateway",
                    {},
                    io.BytesIO(b"upstream temporarily unavailable"),
                )
            return FakeResponse({
                "model": "qwen/qwen3.7-flash",
                "status": "completed",
                "output": [{
                    "type": "message",
                    "content": [{
                        "type": "output_text",
                        "text": json.dumps({"assessments": []}),
                    }],
                }],
            })

        with patch("app.vision_provider.time.sleep") as sleep:
            result = evaluate_openrouter_vision(
                api_key="test-key",
                model="qwen/qwen3.7-flash",
                prompt="Assess the frames",
                images=["/9j/4AAQSkZJRg=="],
                opener=opener,
            )

        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(result["result"], {"assessments": []})

    def test_does_not_retry_non_transient_provider_errors(self):
        attempts = []

        def opener(request, timeout):
            attempts.append(request)
            raise HTTPError(
                request.full_url,
                401,
                "Unauthorized",
                {},
                io.BytesIO(b"invalid API key"),
            )

        with patch("app.vision_provider.time.sleep") as sleep:
            with self.assertRaisesRegex(OpenRouterVisionError, "HTTP 401 after 1 attempt"):
                evaluate_openrouter_vision(
                    api_key="test-key",
                    model="qwen/qwen3.7-flash",
                    prompt="Assess the frames",
                    images=["/9j/4AAQSkZJRg=="],
                    opener=opener,
                )

        self.assertEqual(len(attempts), 1)
        sleep.assert_not_called()

    def test_rejects_empty_configuration(self):
        with self.assertRaises(OpenRouterVisionError):
            evaluate_openrouter_vision(
                api_key="", model="qwen/qwen3.7-flash",
                prompt="Assess", images=["/9j/4AAQSkZJRg=="],
            )


if __name__ == "__main__":
    unittest.main()
