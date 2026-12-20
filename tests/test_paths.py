import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from app.main import safe_relative_path
from fastapi import HTTPException


class SafeRelativePathTests(unittest.TestCase):
    def test_accepts_nested_posix_path(self):
        self.assertEqual(safe_relative_path("session-01/clip.mp4"), "session-01/clip.mp4")

    def test_normalizes_windows_separators(self):
        self.assertEqual(safe_relative_path(r"session-01\\clip.mp4"), "session-01/clip.mp4")

    def test_rejects_parent_traversal(self):
        with self.assertRaises(HTTPException):
            safe_relative_path("../outside.mp4")

    def test_rejects_absolute_path(self):
        with self.assertRaises(HTTPException):
            safe_relative_path("/etc/passwd")

    def test_rejects_windows_drive_path(self):
        with self.assertRaises(HTTPException):
            safe_relative_path(r"C:\\outside.mp4")

    def test_rejects_empty_path(self):
        with self.assertRaises(HTTPException):
            safe_relative_path("")


if __name__ == "__main__":
    unittest.main()
