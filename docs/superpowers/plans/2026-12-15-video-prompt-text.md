# Video prompt text implementation plan

> Implement inline; independent review is assigned by the coordinating agent. Do not merge or operate production.

**Goal:** Replace this scene's JSON-generating rewrite with per-item natural-language video prompts, preserving original durations and downstream contracts.

**Architecture:** Keep the version-13 parameter validation; expose per-item requests and use existing `execution.mode: for_each` on `core.llm`. Validate the aggregated text replies in `normalized_prompt` with a pure, sandbox-serializable validator. No runtime or general LLM default changes.

**Tech stack:** Bun scripts/tests and existing scene core.code/core.llm execution.

## Constraints and decisions
- Actual published version 13 is the source, not the outdated repaired example. Sanitize provider bindings and private metadata in a new public snapshot/sample.
- `for_each` is an execution setting, not a `core.for_each` capability; executor aggregates `outputs.items` in input order.
- Model returns final prose with H3-required section/shot labels, never arrays/JSON; program owns index/seconds. No separator-based splitting or fallback to source.
- Preserve typed references, first/last alignment, dialogue/quoted text order, no-subtitles policy, storyboard single-cut/16000 limit. Reject invalid or refusal output before GPU steps.
- Pure transformation clones the snapshot and changes only rewrite-chain/UI fields. CLI defaults to dry-run; apply requires expected revision and explicit publish opt-in, with no automatic conflict retry.
- Product version and lock sync required. Draft PR stays draft; coordinating agent reviews and owns rollout.

## Tasks
- [ ] Save sanitized version-13 baseline; add failing tests for prose, ordered shots/durations, reference and frame branches, dialogue/quote distortion, empty/refusal/fenced JSON/subtitles, unchanged source snapshot, and CLI safety.
- [ ] Implement reusable validator and pure snapshot transformation, embedding validator into core.code; generate synchronized public example with provider binding parameterized.
- [ ] Add safe read/dry-run/apply tool and guide with revision-checked update/validate/publish steps and rollback limitations.
- [ ] Bump version/lock; run focused tests and final `bun run ci:local`; push final commit to Draft PR with evidence and exact SHA.

## Review focus
- Repeated dialogue and Unicode quotation marks must preserve multiplicity/order.
- Output must use every reference in the proper visual/audio sections, not merely a metadata list.
- Positive subtitle instructions must fail even alongside a negative instruction.
- Concurrent iteration must aggregate in original order; no model-owned metadata or splitting.
- Revision drift, wrong scene identity, and dry-run must never write; published snapshot remains unchanged.
