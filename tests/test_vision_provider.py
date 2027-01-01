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
        self.assertEqual(result["result"], {"assessments": []})
        self.assertEqual(result["usage"]["prompt_tokens"], 100)
        self.assertEqual(result["usage"]["completion_tokens"], 20)

    def test_rejects_empty_configuration(self):
        with self.assertRaises(OpenRouterVisionError):
            evaluate_openrouter_vision(
                api_key="", model="qwen/qwen3.7-flash",
                prompt="Assess", images=["/9j/4AAQSkZJRg=="],
            )


if __name__ == "__main__":
    unittest.main()
