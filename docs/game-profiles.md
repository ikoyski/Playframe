# Game profiles and identification

Playframe uses one shared analyzer and production workflow. A game profile contributes identity signatures, OCR event phrases, highlight priorities, caption guidance and hashtags; it does not create a separate game-specific pipeline.

## Built-in profiles

| ID | Game | Example evidence and priorities |
|---|---|---|
| `mlbb` | Mobile Legends: Bang Bang | Maniac/Savage, multi-kills, shutdowns, team fights, objectives and match results |
| `codm` | Call of Duty: Mobile | Headshots, multi-kills, streaks, CODM medals, mode/map screens, objectives, MVP and match results |
| `world_war_z` | World War Z | Swarms/hordes, special infected, breaches, defense, rescues and extraction |
| `left_4_dead_2` | Left 4 Dead 2 | Special infected, incapacitation, revive/rescue and safe-room cues |
| `generic` | Other or unidentified games | Neutral activity and common mission/round outcomes without game-specific claims |

These vocabularies are evidence patterns, not a promise that every mechanic or interesting moment will be found. OCR can miss or misread text. A recognized event is a candidate-discovery signal, not proof that the recorded player caused the event.

## How automatic identification works

When the requested profile is `auto`, the worker uses a two-step identification process:

1. **OCR signatures:** Tesseract text from the sampled frames is checked for explicit branding/title abbreviations and corroborated game-specific HUD signatures.
2. **Visual fallback:** if OCR cannot resolve a supported title and sampled frames exist, the selected Stage 3 vision provider is asked to classify up to five chronological frames. This uses Local Ollama when Stage 3 is Local, or the authenticated server/OpenRouter path when Stage 3 is Cloud.

A visual identification is accepted only when the result names one of the supported profiles, confidence is at least 0.90 and at least two concise visual-evidence cues are returned. A first-person view, weapon or generic FPS HUD alone is not enough. Competing OCR signatures, unsupported games, insufficient confidence, missing frames or provider errors fall back to Generic.

### CODM-specific identification cues

The CODM profile recognizes explicit `CALL OF DUTY MOBILE` and `CODM` branding, plus corroborated combinations of distinctive mobile multiplayer text. The current signatures include:
- Faction screen: `SPECIAL FORCES` together with `GUERRILLA SQUAD`.
- Mode/map lobby: `SPAWN LOCATION`, a mode (`FRONTLINE` or `TEAM DEATHMATCH`) and a map (`CROSSFIRE` or `CRASH`).
- Medal/kill-feed combination: `ONE SHOT ONE KILL` together with one of `SAVIOR`, `NORMAL KILL` or `MINOR ASSIST`.
- At least two of the established HUD terms such as `SCORESTREAK`, `OPERATOR SKILL`, `KILL CONFIRMED`, `LOADOUT` or `ARMORY`.

The visual fallback prompt also describes CODM modes, maps, faction screens and medals. These patterns were added to handle the kind of lobby, scoreboard and medal text visible in the CODM recordings; they do not make every mobile FPS identifiable as CODM.

## Choosing a profile in Studio

Studio Settings provides **Default game profile for new recordings**:
- **Auto** uses OCR signatures and selected-provider visual fallback.
- **A specific title** is useful when an intake folder is dedicated to one game or its HUD does not expose a clear identity.
- **Generic** avoids title-specific assumptions.

The selected default is stamped onto newly registered jobs. Changing the setting does not rewrite existing jobs. Reprocess creates a new job using the original job's saved profile; highlight regeneration on an existing job keeps that job's selected profile.

## Event extraction and candidate discovery

The analyzer samples frames at a normal interval of about three seconds, runs Tesseract over those samples, detects scene changes and measures one-second audio activity. OCR events and audio peaks create candidate anchors; anchors close in time are grouped into candidate windows. Nearby scene changes add context to a window, but scene changes alone do not create candidates.

Profile-specific event phrases are timestamped and deduplicated across persistent UI overlays. CODM events include nuclear/fury/merciless/unstoppable streaks, headshots, one-shot-one-kill, savior, minor assist, normal kill, multi-kills, objective and match-result cues. Other profiles define their own vocabularies.

Candidate confidence is a heuristic evidence score, not a calibrated probability. The Stage 3 POV evaluator then separately assesses whether the candidate shows useful action from the recorded player's viewpoint. Neither the profile nor the event OCR can override a POV rejection.

## Package layout

~~~text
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
~~~

Each profile module exports an immutable `PROFILE = GameProfile(...)`. The registry maps profile IDs, display names and aliases to profiles. The shared analyzer reads OCR once and passes the same samples to identity detection and event extraction.

## Adding or changing a profile

1. Add a profile module using the `GameProfile` contract.
2. Add conservative identity signatures. Avoid generic words such as `VICTORY`, `KILL`, `HEADSHOT` or `TANK` as sole identity signals.
3. Add timestamped event patterns with weights no greater than 1.0.
4. Add profile-specific highlight priorities, caption guidance and hashtag direction.
5. Register the profile and ensure IDs/aliases are unique.
6. Add representative OCR and visual-fallback tests, including unsupported-game and Generic fallback cases.
7. Keep identity evidence, event evidence and POV qualification separate.

Shared sampling, OCR execution, audio analysis, scene detection, candidate clustering, previews, review, plan validation, rendering and export verification belong to the common pipeline.
