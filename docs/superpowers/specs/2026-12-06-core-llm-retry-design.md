# Core LLM Retry Design

## Intent

Reduce occasional `core.llm` failures without silently changing the prompt path. Retry count must be configurable per step and capped at two additional attempts. The H3 Image prompt-writing step will use the new maximum.

## Goals

- Add `capabilityConfig.retries` to `core.llm`: integer `0`–`2`, default `0`, meaning additional attempts after the first request.
- Retry only definite transient upstream HTTP responses: `408`, `429`, `500`, `502`, `503`, `504`.
- Do not retry authentication failures, other 4xx parameter/content errors, local timeouts, network failures, cancellations, malformed responses, or output-contract failures.
- Share one step timeout budget across all attempts and backoff; record each retry as a step warning.
- Keep the request body byte-identical across attempts; no secret enters warnings, logs, run records, or snapshots.
- Apply `retries: 2` to the published `image_generation` scene's `local_prompt` step.

## Non-goals

- No generic retry for every step type.
- No automatic retry of uncertain acknowledgement cases.
- No change to GPT image fallback classification.
- No real model call or media generation during implementation validation.

## Approaches

1. **Structured retry in the direct completion runner (selected).** The HTTP layer marks definite transient status errors; the `core.llm` step owns the bounded retry loop, warnings, and shared deadline. It preserves the existing provider protocol and media construction.
2. **Generic workflow-step retry.** A new step-level retry mode would affect every capability and require resume/rerun semantics far beyond a model transport concern.
3. **Retry only through manual rerun.** This keeps billing simple but does not solve the reported occasional failures.

The selected approach is the smallest change that covers `core.llm` only while keeping failure classification explicit.

## Failure policy

- `retries` is validated during draft validation and publication. Invalid or greater than `2` fails before any request.
- The first request plus at most two retries are sent. A fixed short backoff waits between attempts and is abortable.
- Status `401`/`403` and all non-retryable 4xx fail immediately. Other 5xx than the listed set are treated as definite transient failures.
- A local timeout or network error may have unknown upstream outcome, so it fails immediately rather than duplicating a potentially billed completion.
- Each retry warning includes the attempt number, status, and wait, but no upstream body or credential.

## Compatibility and operations

Historical snapshots that omit `retries` keep exactly one request. The capability catalog, AI guide, feature matrix, generated OpenAPI contract, and scene import example are updated from the same source. The authoritative scene draft is edited with its current revision, validated, and published only after tests plus `npm run check` pass. Existing published versions and historical runs are untouched.
