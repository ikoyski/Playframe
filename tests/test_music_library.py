import asyncio
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "worker"))

from fastapi import HTTPException
from starlette.requests import Request

from app import main
from playframe_worker import music_library


class MusicCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = main.DB_PATH
        self.original_preview_root = main.PREVIEW_ROOT
        main.DB_PATH = Path(self.temp_dir.name) / "playframe.db"
        main.PREVIEW_ROOT = Path(self.temp_dir.name) / "previews"
        main.initialize_database()
        self.worker_id = "sam-laptop-renderer"

    def tearDown(self):
        main.DB_PATH = self.original_db_path
        main.PREVIEW_ROOT = self.original_preview_root
        self.temp_dir.cleanup()

    def track_payload(self, relative_path="battle-theme.mp3", **overrides):
        track_id = hashlib.sha256(relative_path.casefold().encode("utf-8")).hexdigest()[:32]
        track = {
            "track_id": track_id,
            "relative_path": relative_path,
            "file_size": 1024,
            "mtime_ns": 123456,
            "title": "Battle Theme",
            "artist": "Example Artist",
            "genre": "Electronic",
            "mood": ["energetic"],
            "bpm": 128,
            "rights_verified": True,
            "license_name": "Commercial synchronization license",
            "rights_holder": "Example Artist",
            "license_url": "https://example.com/license",
            "attribution": "Music: Battle Theme by Example Artist",
            "allowed_platforms": ["tiktok", "youtube_shorts"],
            "commercial_use": True,
            "metadata_error": None,
            "preview_sha256": hashlib.sha256(b"preview bytes").hexdigest(),
            "preview_error": None,
        }
        track.update(overrides)
        return track

    def sync(self, tracks):
        return main.update_music_catalog(main.WorkerMusicCatalogUpdate(
            worker_id=self.worker_id,
            library_folder="/media/music",
            tracks=tracks,
        ))

    def test_verified_complete_rights_make_track_eligible(self):
        result = self.sync([self.track_payload()])
        self.assertEqual(result["track_count"], 1)
        self.assertEqual(len(result["preview_uploads_needed"]), 1)
        with main.connect_db() as db:
            catalog = main.read_music_catalog(db)
        self.assertEqual(catalog["eligible"], 1)
        self.assertTrue(catalog["tracks"][0]["eligible"])
        self.assertEqual(catalog["tracks"][0]["license_name"], "Commercial synchronization license")

    def test_incomplete_or_noncommercial_rights_are_not_eligible(self):
        track = self.track_payload(commercial_use=False)
        self.sync([track])
        with main.connect_db() as db:
            catalog = main.read_music_catalog(db)
        self.assertEqual(catalog["eligible"], 0)
        self.assertFalse(catalog["tracks"][0]["eligible"])

    def test_track_identifier_must_match_safe_relative_path(self):
        track = self.track_payload(relative_path="../outside.mp3")
        with self.assertRaises(HTTPException) as raised:
            self.sync([track])
        self.assertEqual(raised.exception.status_code, 422)

    def test_removed_tracks_disappear_from_active_catalog(self):
        track = self.track_payload()
        self.sync([track])
        self.sync([])
        with main.connect_db() as db:
            catalog = main.read_music_catalog(db)
        self.assertEqual(catalog["total"], 0)

    def test_preview_upload_checks_digest_and_is_served_after_verification(self):
        track = self.track_payload()
        self.sync([track])
        body = b"ID3" + b"sample preview" * 100
        digest = hashlib.sha256(body).hexdigest()
        track["preview_sha256"] = digest
        self.sync([track])
        scope = {
            "type": "http",
            "method": "POST",
            "path": f"/api/music/{track['track_id']}/preview",
            "headers": [
                (b"content-type", b"audio/mpeg"),
                (b"x-preview-sha256", digest.encode("ascii")),
            ],
        }

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        request = Request(scope, receive)
        result = asyncio.run(main.upload_music_preview(track["track_id"], request))
        self.assertTrue(result["preview_ready"])
        self.assertTrue((main.PREVIEW_ROOT / "music" / f"{track['track_id']}.mp3").is_file())
        with main.connect_db() as db:
            catalog = main.read_music_catalog(db)
        self.assertEqual(catalog["preview_ready"], 1)
        audio_response = main.get_music_preview(track["track_id"])
        self.assertEqual(audio_response.media_type, "audio/mpeg")
        self.assertEqual(audio_response.headers["content-disposition"], "inline")

    def test_preview_upload_rejects_checksum_mismatch(self):
        track = self.track_payload()
        self.sync([track])
        body = b"not the expected digest"
        scope = {
            "type": "http",
            "method": "POST",
            "path": f"/api/music/{track['track_id']}/preview",
            "headers": [
                (b"content-type", b"audio/mpeg"),
                (b"x-preview-sha256", b"0" * 64),
            ],
        }

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        with self.assertRaises(HTTPException) as raised:
            asyncio.run(main.upload_music_preview(track["track_id"], Request(scope, receive)))
        self.assertEqual(raised.exception.status_code, 422)


class MusicLibraryScannerTests(unittest.TestCase):
    def test_missing_sidecar_is_unverified(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "track.mp3"
            audio.write_bytes(b"audio")
            metadata = music_library.read_track_metadata(audio)
        self.assertFalse(metadata["rights_verified"])
        self.assertIn("Missing metadata", metadata["metadata_error"])

    def test_complete_sidecar_is_read_without_inventing_rights(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "track.mp3"
            audio.write_bytes(b"audio")
            sidecar = Path(str(audio) + ".json")
            sidecar.write_text(json.dumps({
                "schema_version": 1,
                "title": "Battle Theme",
                "artist": "Example Artist",
                "mood": ["energetic"],
                "bpm": 128,
                "rights": {
                    "verified": True,
                    "license_name": "Commercial license",
                    "rights_holder": "Example Artist",
                    "attribution": "Music by Example Artist",
                    "allowed_platforms": ["tiktok"],
                    "commercial_use": True,
                },
            }), encoding="utf-8")
            metadata = music_library.read_track_metadata(audio)
        self.assertTrue(metadata["rights_verified"])
        self.assertEqual(metadata["allowed_platforms"], ["tiktok"])
        self.assertIsNone(metadata["metadata_error"])

    def test_blank_sidecar_title_falls_back_to_audio_filename(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            audio = Path(temp_dir) / "boss-fight.mp3"
            audio.write_bytes(b"audio")
            Path(str(audio) + ".json").write_text(json.dumps({
                "schema_version": 1,
                "title": "   ",
                "artist": "",
                "rights": {},
            }), encoding="utf-8")
            metadata = music_library.read_track_metadata(audio)
        self.assertEqual(metadata["title"], "boss-fight")
        self.assertEqual(metadata["artist"], "Unknown artist")

    def test_scanner_creates_preview_and_uses_relative_track_identity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir) / "music"
            root.mkdir()
            audio = root / "track.mp3"
            audio.write_bytes(b"audio source")
            scratch = Path(temp_dir) / "scratch"

            def fake_ffmpeg(command, **kwargs):
                Path(command[-1]).write_bytes(b"ID3" + b"x" * 1024)

            with patch.object(music_library.subprocess, "run", side_effect=fake_ffmpeg):
                tracks = music_library.build_music_catalog(root, scratch)
            preview_exists = Path(tracks[0]["preview_path"]).is_file()

        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0]["relative_path"], "track.mp3")
        self.assertTrue(preview_exists)
        self.assertEqual(len(tracks[0]["preview_sha256"]), 64)


if __name__ == "__main__":
    unittest.main()
