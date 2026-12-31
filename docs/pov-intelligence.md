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

For MLBB, MiniCPM also returns a separate enemy-hero kill attribution. A player kill is confirmed only when the general POV verdict is qualified, the model reports direct combat, kill confidence is at least 0.85, and the deterministic score breakdown meets the player-action, enemy-interaction and visible-outcome thresholds. A player assist uses its own, slightly broader component thresholds. A global banner or kill-feed entry alone can never confirm a player kill.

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
| player_kill | The controlled hero's visible engagement leads to an enemy-hero elimination | Confirmed only with strong POV, interaction, outcome and kill-confidence evidence |
| player_assist | The controlled hero visibly contributes to a kill finished by an ally | Secondary fallback only when no player kill is confirmed |
| player_combat_no_kill | The controlled hero fights, but no enemy-hero elimination is shown | Excluded from kill-only selection |
| teammate_kill | An ally secures an elimination without visible POV-hero contribution | Excluded |
| unrelated_global_kill | HUD/audio reports a kill unrelated to the recorded POV | Excluded |
| unclear | The sampled sequence cannot establish attribution | Needs review; never auto-selected as a kill |

The model must establish continuity between the POV hero's visible engagement and the enemy-hero outcome. It must not count jungle monsters, minions, turrets or objectives as enemy-hero kills. The normalized kill_verdict is confirmed_player_kill, confirmed_player_assist, excluded or needs_review. A missing or weak model response is never treated as a confirmed kill.

When the resolved profile is MLBB, the planner applies the mlbb_pov_kills selection policy: it supplies confirmed player-kill candidates only when at least one exists; otherwise, it supplies confirmed assists as a fallback. Teammate kills, ordinary combat, global announcements and uncertain candidates are not used as filler. A kill-focused edit may be shorter than the configured 45- or 60-second target when the available confirmed footage is limited. The target is a maximum, not a minimum. Other game profiles retain the general POV-relevant selection policy.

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

## Acceptance checks for MLBB

Use recordings containing both a global event and unrelated POV footage, plus recordings where the player participates in action without a large announcer cue.

- A Savage/Maniac banner while the hero is walking elsewhere should be classified as unrelated_global_event or inactive_traversal and rejected when the model is confident.
- A Balmond POV using a skill against a jungle monster while allied Claude kills enemy Hanabi should be assessed as Balmond's local jungle combat; the separate global kill must not be attributed to Balmond.
- A visible player-hero engagement should be classified as direct_combat.
- An ally fighting at the edge of the scene while the camera-following player hero is only walking must not qualify as direct_combat.
- A visible, meaningful pursuit, escape, ambush setup or objective engagement may be relevant_setup.
- Ambiguous frames should remain needs_review, not be force-approved.
- In autonomous mode, only qualified candidates may reach creative planning.
- In assisted mode, the dashboard must explain why a candidate is qualified, rejected or unverified.