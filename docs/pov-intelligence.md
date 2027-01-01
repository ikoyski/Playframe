# POV-aware footage intelligence

## Why POV qualification is separate from event detection

A global HUD banner, kill feed or announcer cue can describe an event elsewhere in the match. It does not prove that the camera-following player participated. Playframe therefore separates three questions:

1. **What might be interesting?** Tesseract OCR events and audio activity create timestamped candidate anchors; nearby scene changes add context.
2. **Which game is shown?** The profile detector uses sampled OCR, then selected-provider visual fallback when needed.
3. **Is this candidate relevant to the recorded player's POV?** Stage 3 vision assesses the actual playable scene independently of global HUD/audio cues.

GLM-OCR enrichment does not override the POV model's decision.

## Processing order

1. The worker probes the staged media and extracts sparse frames locally (normally one frame every three seconds, up to 360 frames).
2. Tesseract reads sampled UI text. Scene-change timestamps and one-second audio activity measurements are calculated locally.
3. OCR event phrases and audio peaks are clustered into at most 30 candidate windows. Scene changes alone do not create candidates.
4. GLM-OCR runs locally first. It reads one peak-near frame for selected candidates, up to the configured OCR limit (default 12), and adds supplemental text.
5. Stage 3 POV vision then evaluates candidates using either Local Ollama or the server's Cloud/OpenRouter proxy. The two model stages are sequential, not concurrent.
6. The report stores the game profile, candidate evidence, OCR enrichment, POV classification, score breakdown, verdict, rationale, visible evidence and separate kill/assist attribution.

## Qualification decisions

The vision model returns a classification, five component scores, confidence and evidence. The worker calculates the aggregate score deterministically:

| Component | Weight |
|---|---:|
| Player-controlled character action | 35% |
| Enemy interaction and engagement | 25% |
| Visible outcome | 20% |
| Meaningful gameplay context | 15% |
| Continuity across the sampled sequence | 5% |

The model's confidence is not a statistically calibrated probability. It is used as a bounded guardrail together with the deterministic aggregate.

| Classification | Meaning | Qualification behavior |
|---|---|---|
| `direct_combat` | The recorded player visibly participates in combat | Qualified when confidence ≥ 0.65 and score ≥ 65 |
| `relevant_setup` | Meaningful pursuit, escape, rescue, defense, objective engagement or setup | Qualified when confidence ≥ 0.65 and score ≥ 65 |
| `relevant_observation` | A nearby fight/objective is visible, but player participation is uncertain | Needs review |
| `inactive_traversal` | Ordinary movement, looting, farming, waiting or inactivity without meaningful engagement | Rejected when confidence ≥ 0.65 |
| `unrelated_global_event` | Global UI indicates an event but the recorded POV is unrelated | Rejected when confidence ≥ 0.65 |
| `unclear` | The sampled frames do not provide enough evidence | Needs review |

Every candidate retains its event-discovery confidence separately from the POV assessment. A high OCR/audio score cannot override a POV rejection. Candidates outside an evaluation limit, without usable frames or with a failed model response remain unverified.

## Kill and assist attribution

Kill attribution is separate from the general POV verdict and applies to opposing players and hostile NPCs.

| Attribution | Meaning |
|---|---|
| `player_kill` | The controlled player visibly causes an enemy/hostile entity to be eliminated |
| `player_assist` | The controlled player visibly contributes to an elimination finished by an ally |
| `player_combat_no_kill` | The recorded player visibly engages an enemy but no elimination is shown |
| `teammate_kill` | A teammate/ally secures an elimination without visible contribution from the recorded player |
| `unrelated_global_kill` | A global announcement/feed reports an elimination unrelated to the visible POV |
| `unclear` | The sampled sequence cannot establish attribution |

A confirmed player kill requires:
- Kill confidence ≥ 0.85.
- General POV verdict is `qualified`.
- Classification is `direct_combat`.
- Player-action component ≥ 75.
- Enemy-interaction component ≥ 65.
- Visible-outcome component ≥ 70.

A confirmed assist uses the same kill-confidence and general POV requirements, with player-action ≥ 65, enemy-interaction ≥ 60 and visible-outcome ≥ 55. MLBB support heroes have an additional rule: the controlled support hero must be identified with high confidence and a visible support contribution must be shown in the same on-screen fight. An off-screen kill feed or banner is never enough.

The deterministic cross-game selection policy is: confirmed player kills first, confirmed player assists second, then other qualified POV highlights. Teammate-only and unrelated global events are never credited as the recorded player's kill.

## Assisted and autonomous planning

**Assisted mode**
- Confident POV rejections are excluded.
- Qualified candidates are preferred.
- Needs-review and unverified candidates may remain in the draft evidence, but the draft is not machine-approved.
- Every proposed clip needs a ready source-cut preview and explicit user acknowledgement before human approval.
- Render remains a separate explicit action and is controlled by the server render gate.

**Autonomous mode**
- Only candidates with an evaluated `qualified` verdict are eligible.
- The server independently rechecks qualification, score, confidence, classification, candidate IDs, source ranges and runtime before machine approval.
- If no qualified footage remains, the system stops safely rather than weakening the threshold.
- A valid machine-approved plan waits if the server render gate is disabled; it is queued only when rendering is enabled.

## Local and Cloud evaluation limits

| Provider | Candidate limit | Frames per candidate | Behavior outside the limit |
|---|---:|---:|---|
| Local Ollama | Default 12; configurable 1–30 | Up to 5 | Remaining candidates stay unverified |
| Cloud/OpenRouter | Default 4; configurable 1–4 | Up to 3 | Remaining candidates stay unverified |

Cloud mode batches selected candidates into one POV request. If OCR cannot identify the game, it may also make one separate game-detection request using up to five sampled frames. Cloud limits exist to bound request size/cost; they are not a guarantee that every candidate in a recording has been evaluated.

## Limitations and calibration

- Candidate discovery is still anchored by OCR events and audio activity. Playframe does not yet discover every interesting POV moment without a trigger.
- Sparse samples can miss a brief attack, hit, assist or elimination between frames.
- Small vision models can misclassify action. Confidence values are not calibrated probabilities.
- Global UI may be visible in samples even when the actual decisive action occurs between sampled frames.
- Game identification, event detection and POV qualification are separate. A correct `codm` profile does not guarantee an evaluated candidate will qualify.

When calibrating a game, inspect the original source and the candidate's visible evidence. Do not lower thresholds solely to increase the number of clips. Add representative labeled tests and adjust the decision policy only when there is evidence that it improves both precision and useful coverage.
