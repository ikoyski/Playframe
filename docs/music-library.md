# Music library

Playframe uses a worker-mounted music folder. The worker reads source audio and rights sidecars from shared storage, creates short previews in local scratch and sends the catalog plus preview audio to Studio. The full music files remain in the shared folder.

## Mounts and settings

Mount the host music folder read-only at `/media/music` in the worker container. Set Studio's **Music library folder** setting to the corresponding path as configured for the installation; that is an informational/control-plane setting used to describe the library location. The server does not need the SMB share mounted.

The worker's `PLAYFRAME_MUSIC_DIR` is fixed by Compose to `/media/music`. Keep the source folder read-only. Do not place private share paths or host mountpoints in public configuration examples.

## Supported audio files

The catalog recognizes:
- AAC
- FLAC
- M4A
- MP3
- OGG
- OPUS
- WAV

The scan is capped at 500 tracks. Symlinks and zero-byte files are skipped.

## Rights sidecar

Each audio file should have a UTF-8 JSON sidecar whose filename is the complete audio filename plus `.json`:

~~~text
battle-theme.mp3
battle-theme.mp3.json
~~~

Example:

~~~json
{
  "schema_version": 1,
  "title": "Battle Theme",
  "artist": "Example Artist",
  "genre": "Electronic",
  "mood": ["energetic", "intense"],
  "bpm": 128,
  "rights": {
    "verified": true,
    "license_name": "Commercial synchronization license",
    "rights_holder": "Example Artist",
    "license_url": "https://example.com/license/battle-theme",
    "attribution": "Music: Battle Theme by Example Artist",
    "allowed_platforms": ["tiktok", "youtube_shorts"],
    "commercial_use": true
  }
}
~~~

A track is eligible only when all required rights declarations are present:
- `rights.verified` is exactly `true`.
- `rights.license_name` is non-empty.
- `rights.rights_holder` is non-empty.
- `rights.attribution` is non-empty. Use `No attribution required` where that is genuinely what the licence requires.
- `rights.allowed_platforms` includes at least one supported value: `tiktok` and/or `youtube_shorts`.
- `rights.commercial_use` is exactly `true`.

The `license_url` is catalog metadata; a URL by itself does not prove that rights have been verified. Playframe does not validate the licence's legal sufficiency or independently confirm the sidecar declarations. The operator is responsible for checking the actual rights.

Missing or invalid sidecars do not stop discovery. Such tracks can appear in the catalog but are marked ineligible and must not be selected for a render.

## Catalog and previews

The worker:
1. Scans the mounted folder.
2. Reads each sidecar and checks the file identity.
3. Creates a 20-second MP3 preview in `/scratch/music-previews`.
4. Calculates a SHA-256 digest for the preview.
5. Uploads the preview to Studio using the worker-authenticated API.

The preview upload is limited to 8 MiB and must match the submitted SHA-256. Studio exposes catalog metadata and preview audio only through authenticated dashboard sessions. The full source track stays on shared storage and is read-only to the worker.

If the music mount is missing, the worker skips synchronization rather than replacing the existing catalog with an empty one. Catalog synchronization occurs during the worker's normal loop.

## Autonomous music selection and rendering

When music is enabled in **Autonomous** production mode, Studio selects up to three active, eligible, preview-ready tracks that cover every selected output platform. It ranks tracks by overlap between declared mood terms and the generated creative-plan text, with a deterministic per-job tie-break. Selected tracks are split across the planned runtime in consecutive equal-duration sections.

The render plan stores each selected track's path, file size, modification time, rights metadata, source offset and segment times. Immediately before rendering, the worker:
- Resolves the path beneath the configured music library root.
- Checks the file size and modification time against the catalog.
- Re-reads the sidecar and verifies that the required rights fields have not changed.
- Confirms the licence covers every output platform selected for the render.

The renderer mixes the selected segments with the original gameplay audio and ducks game audio beneath music. If music is enabled in autonomous mode but no rights-eligible track with a ready preview covers every selected platform, autonomous preparation stops safely rather than silently using an unverified track.

Music rights are operator-supplied declarations; an eligible status is not legal advice or a guarantee of platform acceptance.
