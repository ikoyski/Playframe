# POV-aware footage intelligence

## Purpose

A game-wide event is not automatically a good highlight for the recorded player. Mobile Legends can display a Savage announcement or play an announcer cue while the captured hero is walking in another lane. Playframe therefore treats OCR and audio as event-discovery signals, not proof of player participation.

This milestone adds a local vision review to each detected candidate. The vision model evaluates the visible gameplay POV independently of the HUD and event announcement.

## Processing

1. The existing worker probes the source and samples frames locally.
2. OCR, audio activity and nearby scene changes continue to create candidate windows.
3. For each candidate, the worker selects up to five chronological frames for POV assessment and the sampled frame nearest the candidate peak for OCR enrichment.
4. The worker sends the two model requests concurrently to the configured local Ollama service: GLM-OCR reads the peak-near frame, while MiniCPM-V assesses the candidate frames. Neither sends footage through OpenRouter.
5. GLM-OCR returns supplemental text evidence; MiniCPM-V classifies the main playable scene and returns a bounded POV assessment.
6. The worker merges the independent results into each candidate. OCR text never changes the POV verdict or qualifies a candidate.
7. The dashboard shows original event-signal confidence, the POV assessment, kill attribution and the separate GLM-OCR text.

For every game profile, MiniCPM also returns a separate player-elimination attribution. A player kill is confirmed only when the general POV verdict is qualified, the model reports direct combat, kill confidence is at least 0.85, and the deterministic score breakdown meets the player-action, enemy-interaction and visible-outcome thresholds. A player assist uses its own, slightly broader component thresholds. The attribution applies to opposing players and hostile NPCs, not only MOBA heroes. A global banner or kill-feed entry alone can never confirm a player kill.

The original recording remains on the worker. Only compact candidate metadata is sent to OpenRouter for creative planning.

## Classifications and decisions

| Classification | Meaning | Default decision |
|---|---|---|
| direct_combat | The recorded player's hero visibly participates in combat | Qualified when confidence is at least 0.65 and score at least 65 |
| relevant_setup | A meaningful visible ambush setup, pursuit, escape or objective engagement | Qualified when confidence is at least 0.65 and score at least 65 |
| relevant_observation | A relevant nearby fight/objective is visible, but player participation is uncertain | Needs review |
| inactive_traversal | Ordinary walking, rotation, farming or inactivity without meaningful engagement | Rejected when confidence is at least 0.65 |
| unrelated_global_event | HUD/audio suggests an event, but the captured POV is unrelated | Rejected when confidence is at least 0.65 |
| unclear | The sampled frames do not provide enough evidence | Needs review |

Kill attribution is separate from the general POV classification:

| Kill attribution | Meaning | Kill-selection decision |
|---|---|---|
| player_kill | The controlled character visibly causes an opposing player or hostile entity to be eliminated | Highest selection priority; confirmed only with strong POV, interaction, outcome and confidence evidence |
| player_assist | The controlled character visibly contributes to an elimination finished by a teammate | Second selection priority |
| player_combat_no_kill | The controlled character fights or engages enemies, but no elimination is shown | Remains eligible as a supporting POV highlight |
| teammate_kill | A teammate secures an elimination without visible contribution from the recorded player | Never credited as the recorded player's kill; only independently relevant POV action may remain eligible |
| unrelated_global_kill | HUD/audio reports an elimination unrelated to the recorded POV | Rejected as unrelated global activity |
| unclear | The sampled sequence cannot establish attribution | Needs review; never auto-selected as a kill |

The model must establish continuity between the controlled player's visible engagement and the hostile entity's outcome. It must not count objective progress, resource gathering, environmental destruction or non-hostile objects as enemy eliminations. The normalized kill_verdict is confirmed_player_kill, confirmed_player_assist, excluded or needs_review. A missing or weak model response is never treated as a confirmed kill.

Every game profile uses the same `pov_outcome_priority` selection policy. The server-side policy is isolated in `server/app/selection_policy.py`, which owns the canonical tier definitions, stable ranking key and priority-mode summary. The Creative Director sends candidates in this order: confirmed POV-player kills first, confirmed POV-player assists second, then other qualified POV highlights. Within a tier, stronger POV scores and evidence rank first.

The model is instructed to use higher-priority candidates before lower-priority ones, and deterministic plan validation rejects a plan that skips an available kill for an assist or skips an available assist for an ordinary highlight. The policy does not force a kill-only edit: supporting moments remain eligible after the higher-priority tiers have been considered, so the edit can still tell a coherent story and meet the configured runtime when confirmed eliminations are limited or absent. Autonomous validation continues to reject POV-unqualified or unrelated global-event candidates. Teammate-only kills and global announcements are never credited to the recorded player.

The POV score uses a deterministic weighted aggregate of five vision-assessed components:

| Component | Weight |
|---|---:|
| Player-controlled hero action | 35% |
| Enemy interaction and engagement | 25% |
| Visible combat outcome | 20% |
| Meaningful gameplay context | 15% |
| Continuity across the clip | 5% |

The model returns component scores from 0 to 100; the worker calculates the weighted aggregate rather than trusting a model-generated total. A vision-model score is not treated as a calibrated probability. Rejection is conservative: low-confidence classifications remain in needs_review or unverified.

## Planning policy

- Assisted mode: confidently rejected candidates are removed from creative-planning evidence. Qualified candidates are preferred. Candidates that are unverified or need review remain available, but the plan must call out that source review is needed. Existing source-preview and human-approval gates remain in force.
- Autonomous mode: only candidates with POV verdict qualified are eligible. If no qualified candidates remain, Playframe does not ask the Creative Director to build a plan. It reports that local POV evaluation or assisted review is needed.
- A candidate cannot be made eligible by a high OCR/audio confidence score when its POV verdict is reject.
- Existing analysis reports without POV assessments are treated as unverified. They must be re-analyzed before they can be used by autonomous planning.

## Local Ollama configuration

Set these variables in the worker's private runtime configuration, not in Git:

    PLAYFRAME_POV_VISION_URL=http://host.docker.internal:11434/api/generate
    PLAYFRAME_POV_VISION_MODEL=openbmb/minicpm-v4.7:1b
    PLAYFRAME_POV_MAX_CANDIDATES=12
    PLAYFRAME_POV_VISION_TIMEOUT_SECONDS=60
    PLAYFRAME_OCR_VISION_URL=http://host.docker.internal:11434/api/generate
    PLAYFRAME_OCR_VISION_MODEL=glm-ocr:q8_0
    PLAYFRAME_OCR_VISION_MAX_CANDIDATES=12
    PLAYFRAME_OCR_VISION_TIMEOUT_SECONDS=60

Both URLs may point to the same trusted local Ollama `/api/generate` endpoint. If `PLAYFRAME_OCR_VISION_URL` is omitted, the OCR evaluator reuses `PLAYFRAME_POV_VISION_URL`. GLM-OCR enrichment remains disabled unless `PLAYFRAME_OCR_VISION_MODEL` is set. Set the exact tags installed on the laptop; the tested tags are documented in [Laptop inference models](local-models.md).

The worker sends images only to the configured local endpoint. Do not point either setting at a hosted inference API if the footage is intended to remain local. If the POV endpoint/model is unset or unavailable, candidates remain unverified and autonomous planning cannot use them. If GLM-OCR is unavailable, the existing Tesseract discovery results are retained and POV assessment continues independently.

`PLAYFRAME_POV_MAX_CANDIDATES` and `PLAYFRAME_OCR_VISION_MAX_CANDIDATES` are each clamped to 1–30, with defaults of 12. POV and OCR timeouts are clamped to 10–240 seconds.

## Current limitations

- Candidate discovery in this milestone is still anchored by existing OCR and audio events. It validates whether those moments are relevant to the recorded POV; it does not yet independently discover every interesting POV moment that has no HUD or audio cue.
- The evaluator uses the analyzer's existing sparse frame samples (normally one frame every three seconds), so very brief action may be missed. A kill or assist may remain unconfirmed when the decisive interaction or outcome falls between samples.
- MiniCPM-V 4.7 1B is a small vision model; kill attribution is deliberately conservative and must be checked against source previews during calibration. The confidence thresholds are guardrails, not a claim that the model's confidence is statistically calibrated.
- The prompt instructs the POV model to ignore the minimap, kill feed and global event banners, but it does not perform a game-specific pixel crop or guarantee perfect HUD separation.
- GLM-OCR enriches only candidates already discovered by the Tesseract/audio stage, using one peak-near frame per candidate. It does not scan every frame, independently discover events, or determine which portrait belongs to each side of a kill notification.
- relevant_observation is intentionally not auto-qualified because the player's participation may be unclear.
- Model quality varies. Review explanations and source previews, especially while calibrating the local model and thresholds.

## Cross-game acceptance checks

Test each supported genre, including MLBB and CODM multiplayer footage plus World War Z and Left 4 Dead 2 PvE footage.

- A global kill banner or teammate kill while the recorded player is elsewhere must not be attributed to the POV player.
- A visible enemy/hostile-NPC elimination caused by the controlled player should receive the highest selection priority.
- A visible assist where the controlled player contributes and a teammate finishes the enemy should receive the second priority.
- Ordinary combat without a confirmed elimination, objectives, rescues, survival and other qualified moments remain eligible as supporting highlights.
- If no player kill or assist is confirmed, the planner should still produce an edit from other qualified POV moments.
- Ambiguous frames should remain needs_review, not be force-approved.
- In autonomous mode, only qualified candidates may reach creative planning.
- In assisted mode, the dashboard must explain why a candidate is qualified, rejected or unverified.
