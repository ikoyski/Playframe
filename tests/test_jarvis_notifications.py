import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app import main


class FakeResponse:
    status = 202

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def getcode(self):
        return self.status


class JarvisNotificationOutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db = main.DB_PATH
        main.DB_PATH = Path(self.temp_dir.name) / "savageeditor.db"
        main.initialize_database()

    def tearDown(self):
        main.DB_PATH = self.original_db
        self.temp_dir.cleanup()

    def enqueue(self):
        return main.enqueue_jarvis_notification(
            event_id="savageeditor:job-123:render-456:completed",
            status="completed",
            title="SavageEditor export ready",
            text="Your SavageEditor export is ready.",
            job_id="a" * 24,
            render_id="b" * 32,
            output_file="a" * 24 + "/" + "b" * 32 + "/export.mp4",
        )

    def test_notification_requires_both_url_and_secret(self):
        with patch.dict("os.environ", {"JARVIS_WEBHOOK_URL": "https://jarvis.example/events"}, clear=True):
            self.assertFalse(main.jarvis_webhook_configured())
            self.assertFalse(self.enqueue())
        with main.connect_db() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM notification_outbox").fetchone()["n"]
        self.assertEqual(count, 0)

    def test_outbox_sends_authenticated_event_and_marks_it_delivered(self):
        environment = {
            "JARVIS_WEBHOOK_URL": "https://jarvis.example/api/savage-editor/events",
            "JARVIS_WEBHOOK_SECRET": "test-webhook-secret",
        }
        with patch.dict("os.environ", environment):
            self.assertTrue(self.enqueue())
            with patch.object(main, "urlopen", return_value=FakeResponse()) as send:
                self.assertEqual(main.dispatch_jarvis_notifications_once(), 1)

        request = send.call_args.args[0]
        self.assertEqual(request.full_url, environment["JARVIS_WEBHOOK_URL"])
        self.assertEqual(request.get_header("Authorization"), "Bearer test-webhook-secret")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["event_id"], "savageeditor:job-123:render-456:completed")
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["output_file"], "a" * 24 + "/" + "b" * 32 + "/export.mp4")

        with main.connect_db() as db:
            row = db.execute(
                "SELECT * FROM notification_outbox WHERE event_id=?",
                (payload["event_id"],),
            ).fetchone()
        self.assertEqual(row["status"], "delivered")
        self.assertEqual(row["attempts"], 1)
        self.assertIsNone(row["last_error"])

    def test_delivery_failure_is_retried_with_the_same_event_id(self):
        environment = {
            "JARVIS_WEBHOOK_URL": "https://jarvis.example/api/savage-editor/events",
            "JARVIS_WEBHOOK_SECRET": "test-webhook-secret",
        }
        with patch.dict("os.environ", environment):
            self.enqueue()
            with patch.object(main, "urlopen", side_effect=OSError("connection refused")) as send:
                self.assertEqual(main.dispatch_jarvis_notifications_once(), 0)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(main.dispatch_jarvis_notifications_once(), 0)
                self.assertEqual(send.call_count, 1)

        with main.connect_db() as db:
            row = db.execute(
                "SELECT * FROM notification_outbox WHERE event_id=?",
                ("savageeditor:job-123:render-456:completed",),
            ).fetchone()
        self.assertEqual(row["status"], "retry")
        self.assertEqual(row["attempts"], 1)
        self.assertIn("OSError", row["last_error"])


if __name__ == "__main__":
    unittest.main()
