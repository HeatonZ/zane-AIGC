# Tela serve-only Implementation Plan

**Goal:** PR117 removes Tela shots/storyboard and all render fallbacks, and enforces a host-wide owned process lifecycle.

**Architecture:** Preserve main's single h3_rewrite and ComfyUI paths. Providers validate before submission; only an owned serve may generate. Windows lifetime ownership uses an exclusive kernel lease and kill-on-close Job Object with atomic STARTUPINFOEX JOB_LIST creation.

**Constraints:** No production/GPU/DB operations; explicit lightweight lifecycle process tests only, merge or deployment. Only this worktree changes. Unknown media HTTP capabilities fail closed, never drop inputs. Existing unknown receipts never replay.

## Tasks
- [ ] Add failing provider tests for disabled/missing serve, startup/send failures, shots and missing frames; remove render execution and preserve hashes.
- [ ] Add real lightweight process tests for lease contention and parent death; implement lifecycle ownership, unknown-process detection, stop confirmation and generation exclusion.
- [ ] Remove Tela-only storyboard inputs/steps/bindings and adapt drama_episode rejection while preserving single LLM, ComfyUI multi-audio and ownVideo/H3 compatibility; keep rollout identity allowlist strict.
- [ ] Default serveEnabled true and remove one-shot UI selection; update contracts and regenerate docs.
- [ ] Run focused tests and ci:local with requested Python, record actual exit codes, upgrade version from latest main, commit and update PR117 without merging.

## Review focus
- Parked /free process still holds lease until confirmed exit.
- Parent death cannot leave an unlocked living child; unknown Tela is never killed.
- Unsent failure is failed; uncertain sent result retains marker.
- Local media and pixel suffixes cannot silently disappear.
- Structured storyboard never becomes an implicit prompt capability.
