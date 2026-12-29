# Game profiles

Playframe uses one shared media-analysis and production pipeline with modular game profiles. A profile contributes game identification signatures, OCR event vocabulary, highlight priorities, caption guidance and hashtag direction. Profiles are evidence providers; they do not run separate media pipelines.

## Built-in profiles

| Profile ID | Game | Initial event and highlight vocabulary |
|---|---|---|
| mlbb | Mobile Legends: Bang Bang | Maniac/Savage announcements, multi-kills, shutdowns, match results and MOBA objectives |
| codm | Call of Duty: Mobile | Headshots, multi-kills, streak announcements, kill-confirmed/objective cues, MVP and match results |
| world_war_z | World War Z | Swarm/horde cues, special-infected references, breaches, defense, teammate-down and extraction cues |
| left_4_dead_2 | Left 4 Dead 2 | Special-infected names, incapacitations, revives, rescues and safe-room cues |
| generic | Other or unidentified games | Common mission/round outcomes plus generic audio and scene-activity evidence without game-specific claims |

These are initial OCR/heuristic profiles, not a promise that every gameplay mechanic is visually recognized. OCR can miss or misread UI text. A profile event is candidate evidence, not proof that a highlight occurred; candidates remain reviewable and source-cut ranges are validated before rendering.

## Identification and selection

The Studio setting **Default game profile for new recordings** supports:

- **Auto-detect** (default): the worker searches sampled OCR text for explicit game branding or an unambiguous title abbreviation. A match selects that profile. If OCR does not expose an identifying signature, the job uses Generic.
- **A specific profile**: use this when the intake folder is dedicated to one title, or when a game title is not visible in its gameplay HUD. The selected default is stamped onto newly registered jobs.
- **Generic gameplay**: skip title-specific assumptions.

Changing this setting affects only recordings registered after the change. Existing jobs and reprocessing runs retain their saved profile, so their analysis context does not silently change.

Auto-detection is intentionally conservative. It currently relies on visible OCR signatures; it is not a trained frame classifier. A game may therefore use Generic when its title branding is absent from sampled frames. In that case, select its profile explicitly in Studio settings before the next intake.

## Package layout

    worker/playframe_worker/game_profiles/
      base.py
      registry.py
      detector.py
      profiles/
        mlbb.py
        codm.py
        world_war_z.py
        left_4_dead_2.py
        generic.py

Each game module exports an immutable PROFILE value using the GameProfile contract in base.py. The registry maps profile IDs, display names and aliases to those values. The detector resolves the requested profile and the OCR event extractor applies only that profile's event patterns.

The analyzer reads OCR samples once, then shares those samples between identification and event extraction. The report stores the resolved profile, detection method/confidence/reason, timestamped profile events, candidate evidence and bounded creative guidance. It does not store or send full OCR frame text to the creative provider.

The Creative Director receives the resolved game name, profile priorities, caption guidance, hashtag direction and compact candidate evidence. It must still describe only the supplied evidence; it must not invent characters, weapons, skills, dialogue, outcomes or mechanics.

## Adding a profile

1. Add profiles/<game_id>.py and export PROFILE = GameProfile(...).
2. Define conservative identification patterns using visible title branding or another truly distinctive UI signature. Do not use generic terms such as VICTORY, KILL or TANK as an identity signature.
3. Add event patterns that are specific enough to be useful, with evidence weights no greater than 1.0.
4. Supply concise highlight priorities, caption guidance and hashtag direction.
5. Import and add the profile in registry.py; ensure its ID and aliases are unique.
6. Add representative OCR fixtures and tests for identification, manual selection, event extraction, and Generic fallback.
7. Update the Studio profile selector, documentation and public website only when the profile is actually implemented and tested.

Keep profile code declarative. Shared sampling, OCR execution, audio measurement, scene detection, candidate clustering, preview, review, render validation and export verification belong to the common pipeline.

## Evidence and limitations

- Identification uses OCR-visible signatures. No branding match means Generic, unless the operator selected a profile.
- OCR event phrases are timestamped and deduplicated across persistent overlays.
- Audio peaks can provide generic activity evidence. Scene changes add context to nearby candidates; scene changes alone do not create highlights.
- Candidate confidence is a heuristic evidence score, not a calibrated probability.
- The original recording remains untouched and local. The Creative Director receives compact candidate metadata, not raw video, frames or audio.
