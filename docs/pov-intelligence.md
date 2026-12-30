# POV-aware footage intelligence

## Purpose

A game-wide event is not automatically a good highlight for the recorded player. Mobile Legends can display a Savage announcement or play an announcer cue while the captured hero is walking in another lane. Playframe therefore treats OCR and audio as event-discovery signals, not proof of player participation.

This milestone adds a local vision review to each detected candidate. The vision model evaluates the visible gameplay POV independently of the HUD and event announcement.

## Processing

1. The existing worker probes the source and samples frames locally.
2. OCR, audio activity and nearby scene changes continue to create candidate windows.
3. For each candidate, the worker selects up to five sampled frames in chronological order.
4. The worker sends those frames to the configured local Ollama vision endpoint. It does not send frames to OpenRouter.
5. The vision model classifies what the main playable scene shows and returns a bounded POV assessment.
6. Candidate reports store the classification, verdict, score, confidence, explanation and visible evidence.
7. The dashboard shows both the original event-signal confidence and the separate POV assessment.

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
    PLAYFRAME_POV_VISION_MODEL=minicpm-v4.6
    PLAYFRAME_POV_MAX_CANDIDATES=12
    PLAYFRAME_POV_VISION_TIMEOUT_SECONDS=60

The URL above is an example for a worker container that can reach the laptop's Ollama service through host.docker.internal. Use the endpoint that is reachable from the actual worker container. The model value must exactly match an installed Ollama vision-capable model; change the example if the installed model has a different tag.

The worker sends images only to the configured endpoint. Configure a trusted local Ollama service; do not point this setting at a hosted inference API if the footage is intended to remain local. If the endpoint/model is unset or unavailable, candidates are marked unverified. Assisted review remains available, while autonomous planning is blocked from using those candidates.

PLAYFRAME_POV_MAX_CANDIDATES is clamped to 1–30. The default of 12 limits inference work per recording; candidates outside the limit remain unverified. PLAYFRAME_POV_VISION_TIMEOUT_SECONDS is clamped to 10–240 seconds.

## Current limitations

- Candidate discovery in this milestone is still anchored by existing OCR and audio events. It validates whether those moments are relevant to the recorded POV; it does not yet independently discover every interesting POV moment that has no HUD or audio cue.
- The evaluator uses the analyzer's existing sparse frame samples (normally one frame every three seconds), so very brief action may be missed.
- The prompt instructs the vision model to ignore the minimap, kill feed and global event banners, but it does not perform a game-specific pixel crop or guarantee perfect HUD separation.
- relevant_observation is intentionally not auto-qualified because the player's participation may be unclear.
- Model quality varies. Review explanations and source previews, especially while calibrating the local model and thresholds.

## Acceptance checks for MLBB

Use recordings containing both a global event and unrelated POV footage, plus recordings where the player participates in action without a large announcer cue.

- A Savage/Maniac banner while the hero is walking elsewhere should be classified as unrelated_global_event or inactive_traversal and rejected when the model is confident.
- A visible player-hero engagement should be classified as direct_combat.
- An ally fighting at the edge of the scene while the camera-following player hero is only walking must not qualify as direct_combat.
- A visible, meaningful pursuit, escape, ambush setup or objective engagement may be relevant_setup.
- Ambiguous frames should remain needs_review, not be force-approved.
- In autonomous mode, only qualified candidates may reach creative planning.
- In assisted mode, the dashboard must explain why a candidate is qualified, rejected or unverified.