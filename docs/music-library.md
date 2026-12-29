# Music library

Playframe reads music from the laptop worker's mounted shared folder. The host folder is the shared-storage `gameplay-channel/music` directory. Its actual host mount path is deployment-specific and belongs in private runtime settings, not this public guide.

Inside the worker container, mount it read-only at `/media/music` and set `PLAYFRAME_MUSIC_DIR=/media/music`. The control-plane setting stores the host-side path; the worker reads the container mount. Keep the server-side setting aligned with the worker's mount. Do not copy private SMB hostnames, share paths or laptop mountpoints into public docs. The server does not need the SMB share mounted.

## Track files and sidecars

Supported audio extensions: AAC, FLAC, M4A, MP3, OGG, OPUS and WAV.

Every track should have a UTF-8 JSON sidecar placed next to the audio file. The sidecar filename is the complete audio filename plus `.json`:

- `battle-theme.mp3`
- `battle-theme.mp3.json`

Example:

```json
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
```

The `rights.verified` field is an explicit operator declaration that the rights have been checked. Playframe does not independently validate a license URL or determine whether a license is legally sufficient. Only tracks with all of the following are marked eligible:

- `verified: true`
- A non-empty `license_name` and `rights_holder`
- An explicit `attribution` value (use `No attribution required` when appropriate)
- At least one supported `allowed_platforms` entry
- `commercial_use: true`

A track may be discovered and previewed while remaining ineligible. Missing or invalid sidecars do not stop the scan, but those tracks cannot be used by the editor. The worker only reads the audio and sidecar files; it never changes them.

## Catalog and previews

The laptop worker sends a catalog snapshot over its existing outbound, bearer-authenticated connection. It creates a 20-second MP3 preview in local scratch and uploads that preview to the control plane, which serves it to authenticated dashboard sessions. Full music source files remain on the shared folder and are not uploaded.

The worker skips catalog synchronization when the configured music mount is absent, rather than marking the existing catalog empty. The catalog is capped at 500 tracks per scan. The music feature in this milestone is cataloguing and review only; track selection, section placement and audio mixing are separate steps.
