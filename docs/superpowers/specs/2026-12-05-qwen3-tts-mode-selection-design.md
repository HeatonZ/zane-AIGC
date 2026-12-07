# Qwen3-TTS Scene Mode Selection

## Intent

Extend the existing published voice generation scene so a user can choose a Qwen3-TTS mode, including automatic selection, without adding a second scene.

## Design

The scene exposes `mode` (`auto`, `custom_voice`, `voice_design`, `voice_clone`), optional preset `speaker`, optional `voice_description`, optional current-run `reference_audio`, optional `reference_text`, and the existing text, style, and sampling inputs. `auto` selects voice cloning when one reference audio is present; otherwise it selects voice design when `voice_description` is non-empty; otherwise it falls back to the selected preset speaker. Explicit modes bypass inference but still validate their required inputs. VoiceDesign uses `voice_description` before the legacy `instruct` field.

The shared `core.qwen_tts` service remains the single execution authority. Its machine contract and AI guide document the runtime mode input and precedence rule. The existing scene is edited through its authoritative draft revision, validated, and explicitly published; its previous version remains available for rollback.

## Constraints

- Reference audio must remain a current-run archived `audio_list`.
- The step keeps one `audio_list` output and all existing sampling inputs.
- No real model generation is used for automated regression tests.
- Configuration, validation, publication, and execution remain distinct operations.

## Verification

- Test automatic precedence, preset fallback, explicit mode override, missing clone audio, and archived audio boundaries.
- Run Qwen tests, typecheck, lint, AI documentation drift check, and the repository check before publishing.
