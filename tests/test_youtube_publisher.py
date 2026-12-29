import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))

from playframe_worker.youtube_publisher import upload_video_resumable


class FakeResponse:
    def __init__(self, status_code, *, headers=None, payload=None, text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self.payload = payload or {}
        self.text = text

    def json(self):
        return self.payload


class YouTubeResumableUploadTests(unittest.TestCase):
    def test_initializes_session_persists_url_and_uploads_video(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "short.mp4"
            path.write_bytes(b"playframe-video")
            client = Mock()
            session_url = "https://www.googleapis.com/upload/youtube/v3/videos?upload_id=test"
            client.post.return_value = FakeResponse(
                200, headers={"Location": session_url}
            )
            client.put.return_value = FakeResponse(
                201, payload={"id": "youtube-video-id"}
            )
            saved_sessions = []
            progress = []
            result = upload_video_resumable(
                file_path=path,
                access_token="short-lived-token",
                metadata={"snippet": {"title": "Test Short"}, "status": {"privacyStatus": "private"}},
                on_session=saved_sessions.append,
                on_progress=lambda percent, message: progress.append((percent, message)),
                session=client,
            )
        self.assertEqual(result["id"], "youtube-video-id")
        self.assertEqual(saved_sessions, [session_url])
        client.post.assert_called_once()
        client.put.assert_called_once()
        self.assertEqual(client.put.call_args.kwargs["headers"]["Content-Range"], "bytes 0-14/15")
        self.assertEqual(progress[-1][0], 100)

    def test_resumes_existing_upload_from_server_reported_range(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "short.mp4"
            path.write_bytes(b"x" * 512)
            client = Mock()
            client.put.side_effect = [
                FakeResponse(308, headers={"Range": "bytes=0-255"}),
                FakeResponse(201, payload={"id": "resumed-video-id"}),
            ]
            result = upload_video_resumable(
                file_path=path,
                access_token="short-lived-token",
                metadata={"snippet": {"title": "Test Short"}, "status": {"privacyStatus": "private"}},
                session_url="https://www.googleapis.com/upload/youtube/v3/videos?upload_id=resume",
                on_session=Mock(),
                session=client,
            )
        self.assertEqual(result["id"], "resumed-video-id")
        self.assertEqual(client.put.call_count, 2)
        self.assertEqual(
            client.put.call_args_list[1].kwargs["headers"]["Content-Range"],
            "bytes 256-511/512",
        )


if __name__ == "__main__":
    unittest.main()
