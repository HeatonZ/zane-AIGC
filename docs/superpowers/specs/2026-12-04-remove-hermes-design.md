# Remove Hermes integration

## Intent

Remove the Hermes provider and every active product path that depends on it.
The workbench will continue to support ComfyUI, direct LLM providers through
`core.llm`, MCP steps, Tela, and the shared workflow/runtime mechanisms.
Published Hermes workflows are intentionally no longer executable after this
change, as requested.

## Goals

- Remove Hermes transport, Profile discovery, model catalog, request markers,
  feedback, image-source, and Hermes-specific output modules.
- Remove Hermes HTTP routes, MCP/AI operations, settings, environment keys,
  capability definitions, step fields, UI controls, styles, examples, smoke
  scripts, and package commands.
- Keep `core.llm` working by extracting the provider-independent request,
  attachment preparation, and structured-output behavior it still needs into
  neutral modules.
- Regenerate AI contract documents from source and remove Hermes from active
  capability discovery and operator documentation.
- Preserve user changes already present in the working tree.

## Non-goals

- Do not rewrite historical records in `docs/archive/` or completed evidence
  documents that describe past Hermes behavior.
- Do not remove ComfyUI, direct LLM, MCP, Tela, workflow control, or generic
  media/archive behavior.
- Do not migrate old Hermes scenes or silently transform published snapshots.
- Do not touch external Hermes, ComfyUI, or production processes.

## Constraints

- Existing server authority, SQLite ownership, revision checks, permissions,
  and MCP/HTTP parity remain unchanged for retained features.
- No browser-local replacement store or default Hermes compatibility object is
  introduced.
- Tests use temporary data and must not call a real model or generate media.
- The current unrelated uncommitted changes must remain intact.

## Approaches

1. **Remove only the UI and new-entry path.** Keep Hermes runtime code for old
   snapshots. This conflicts with the requested complete removal and leaves
   the transport, credentials, and active routes in the product.
2. **Delete Hermes and break `core.llm`.** This is smaller, but removes a
   retained capability that is explicitly independent of Hermes in direct mode
   and needlessly loses provider-independent LLM behavior.
3. **Remove Hermes and extract shared LLM behavior.** Delete the provider
   integration while moving the reusable request/attachment/output pieces to
   neutral modules used by `core.llm`. This is the chosen approach because it
   satisfies complete removal while preserving the retained LLM capability.

## Design

The executor boundary will expose only retained capability runtimes. Shared
LLM code will use neutral names and will accept an explicit provider target;
Hermes Profile lookup, gateway retry behavior, Hermes run submission, and
Hermes feedback will have no replacement path. `core.llm` will use the direct
provider registry path and its existing validation and secret handling.

The workflow and API contracts will remove `hermes` step kinds, Hermes fields,
Hermes settings, routes, and AI operations. The UI will remove Profile/model
catalog controls and make retained capability selection the only route for
new LLM steps. Hermes examples and dedicated scripts will be deleted. Active
guides and generated AI docs will be updated from source; archive/evidence
documents remain historical.

## Builder decisions

- Preserve the existing public behavior and tests of `core.llm` direct mode,
  including multimodal input, system prompt, text/JSON output modes, and
  bounded error capture.
- Delete Hermes-only tests with the deleted modules and update shared tests to
  assert the retained capabilities and the absence of Hermes registration.
- Run the repository's typecheck/lint/check and AI documentation drift checks
  after the refactor; report any unrelated pre-existing failures separately.
