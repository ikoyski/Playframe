import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))

from fastapi import HTTPException
from app import main


class ProductionSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.original_db_path = main.DB_PATH
        main.DB_PATH = Path(self.temp_dir.name) / "savageeditor.db"
        main.initialize_database()

    def tearDown(self):
        main.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_existing_install_defaults_to_assisted_with_music_enabled(self):
        with main.connect_db() as db:
            settings = main.read_settings(db)
        self.assertEqual(settings["production_mode"], "assisted")
        self.assertTrue(settings["music_enabled"])
        self.assertEqual(settings["music_library_folder"], "/mnt/shared-pve/gameplay-channel/music")
        self.assertEqual(settings["music_selection_count"], 3)

    def test_empty_storage_paths_migrate_from_server_environment_defaults(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE settings SET value_json=? WHERE key='raw_folder'",
                ('""',),
            )
            db.execute(
                "UPDATE settings SET value_json=? WHERE key='output_folder'",
                ('""',),
            )

        main.initialize_database()
        with main.connect_db() as db:
            settings = main.read_settings(db)

        self.assertEqual(settings["raw_folder"], main.RAW_FOLDER)
        self.assertEqual(settings["output_folder"], main.OUTPUT_FOLDER)
        self.assertTrue(settings["raw_folder"].strip())
        self.assertTrue(settings["output_folder"].strip())

    def test_migrates_old_music_placeholder_but_preserves_custom_path(self):
        with main.connect_db() as db:
            db.execute(
                "UPDATE settings SET value_json=? WHERE key='music_library_folder'",
                ('"/media/music"',),
            )
        main.initialize_database()
        with main.connect_db() as db:
            settings = main.read_settings(db)
        self.assertEqual(
            settings["music_library_folder"],
            "/mnt/shared-pve/gameplay-channel/music",
        )

        main.update_settings(main.SettingsUpdate(
            music_library_folder="/custom/music/location",
        ))
        main.initialize_database()
        with main.connect_db() as db:
            settings = main.read_settings(db)
        self.assertEqual(settings["music_library_folder"], "/custom/music/location")

    def test_production_and_music_settings_persist(self):
        result = main.update_settings(main.SettingsUpdate(
            production_mode="autonomous",
            music_enabled=False,
            music_library_folder="/mnt/shared-pve/gameplay-channel/music",
            music_selection_count=2,
        ))
        self.assertEqual(result["production_mode"], "autonomous")
        self.assertFalse(result["music_enabled"])
        self.assertEqual(result["music_library_folder"], "/mnt/shared-pve/gameplay-channel/music")
        self.assertEqual(result["music_selection_count"], 2)

    def test_music_library_folder_cannot_be_blank(self):
        with self.assertRaises(HTTPException) as raised:
            main.update_settings(main.SettingsUpdate(music_library_folder="   "))
        self.assertEqual(raised.exception.status_code, 422)

    def test_music_selection_count_is_limited_to_one_through_three(self):
        with self.assertRaises(ValueError):
            main.SettingsUpdate(music_selection_count=4)


if __name__ == "__main__":
    unittest.main()
