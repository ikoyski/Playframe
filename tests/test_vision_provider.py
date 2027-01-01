import json
import unittest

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
                "choices": [{"message": {"content": json.dumps({"assessments": []})}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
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
        self.assertEqual(
            sent["messages"][0]["content"][1]["image_url"]["url"],
            "data:image/jpeg;base64,/9j/4AAQSkZJRg==",
        )
        self.assertEqual(result["result"], {"assessments": []})
        self.assertEqual(result["usage"]["prompt_tokens"], 100)

    def test_rejects_empty_configuration(self):
        with self.assertRaises(OpenRouterVisionError):
            evaluate_openrouter_vision(
                api_key="", model="qwen/qwen3.7-flash",
                prompt="Assess", images=["/9j/4AAQSkZJRg=="],
            )


if __name__ == "__main__":
    unittest.main()
