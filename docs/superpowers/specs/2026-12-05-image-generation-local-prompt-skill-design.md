# Local Image Prompt Skill Design

## Intent

Improve local MiniMax H3 Image prompts by giving `core.llm` a dedicated, maintained skill. Preserve GPT's existing direct prompt behavior. Every local route must generate a H3 specific prompt before Tela runs.

## Goals

- Cover explicit local selection, all requests above 1 MP, and confirmed automatic GPT failure fallback.
- Use the configured direct provider and explicit model `group/my-chat`.
- Give the prompt writer the original user request and, when present, the ordered reference images as multimodal inputs.
- Preserve user intent, expand useful world knowledge into visible details, and produce a concise visual instruction suited to MiniMax H3 Image.
- Keep the prompt skill editable outside the immutable scene snapshot; record the skill text used in the `core.code` step result and use the existing `core.llm.skillRef` contract.
- Stop the run if local prompt writing fails; never silently send the unmodified prompt to Tela.

## Non-goals

- Change GPT image generation, API payloads, or failure classification.
- Guarantee that Tela preserves reference pixels. Tela references are visual conditioning, not source-image latents or localized edit masks.
- Execute any model or generate media while configuring or publishing the draft.

## Approaches

1. **Read a versioned H3 `SKILL.md` at runtime and pass its text through `skillRef` (selected).** A `core.code` step reads the file using the existing, configured local-export file-access boundary. `core.llm` receives that exact text as its system instruction. The skill remains reusable and editable without duplicating the full rules in a prompt template.
2. **Put all H3 rules in `core.llm.systemPrompt`.** Simpler to publish, but rules are copied into the scene configuration and less convenient to maintain as a reusable, reviewed skill.
3. **Use the model's default instructions.** No explicit bottom-model contract, so output quality and reference handling are less predictable.

The existing service configuration already enables `core.code.fileAccess` under `E:\AI-outsourcing\二次元抱枕`; the new skill will live at `skills/h3-image-prompt/SKILL.md` under that root. This is a separate text asset, not generated business state or a second scene store.

## Flow

```text
GPT success ───────────────────────────────────────────────> GPT result
Local chosen / MP > 1 / confirmed GPT failure
  -> calculate local size -> read H3 prompt skill
  -> core.llm (group/my-chat, prompt + ordered reference images)
  -> Tela H3 Image (rewritten prompt + same ordered references)
  -> unified result
```

- GPT fallback targets the H3 prompt-writing step. The step's normal start condition covers direct local selection and MP greater than 1; generic fallback execution bypasses that condition.
- Tela's start condition also accepts a non-empty successful local prompt output so the automatic fallback route reaches Tela even when `provider=auto` and `mp=1`.
- GPT success leaves local prompt writing and Tela skipped.
- `group/my-chat` has been confirmed in the direct provider registry and declares text and image input.
- Reference attachments are sent in order. The skill directs H3 prompts to use `<Picture 1>`, `<Picture 2>`, and subsequent tags for the actual attachments.

## Skill behavior

The skill tells the writer to expand a user's concept into visible subjects, appearance, setting, composition, lighting, materials, color, and style; use world knowledge only to resolve relevant details; avoid confident invention when an identity or fact is uncertain; preserve explicit constraints and exact requested text; use reference tags accurately; avoid claims that Tela can guarantee localized preservation; and return only the final prompt, without Markdown, analysis, parameter guesses, or boilerplate quality slogans.

Reference-assisted runs can ask `group/my-chat` to observe the attached images. The H3 reference path remains conditioning for new image generation, not a pixel-preserving editing contract.

## Failure behavior

- Skill read, provider, model, output, or cancellation failures follow normal run state and do not invoke Tela with the original prompt.
- GPT failures retain the existing fallback classification and only the existing definite-failure automatic route reaches local prompt writing.
- Existing published snapshots and active runs do not change; only the new publication includes this flow.

## Files and operations

- Add an isolated image-generation workflow test for GPT success, explicit local with and without images, MP greater than 1, and automatic GPT fallback; assert skipped branches, ordered multimodal attachment bindings, rewritten prompt handoff, and failure stops before Tela.
- Update `examples/scenes/image-generation.json` as the importable scene definition.
- Update the authoritative `image_generation` draft with revision protection, validate, and publish a new immutable scene version.
- Update AI scene guide and feature description, then regenerate AI operator docs using `npm run docs:ai`.
- Add the maintained H3 skill text under the configured local-export root.
- Do not execute a production workflow, invoke `group/my-chat`, or generate media as part of configuration.

## Validation

Run the targeted workflow and capability tests, `npm run docs:ai:check`, and required `npm run check`. Validate the service draft before publishing, then verify both the publication snapshot and skill file-access route by reading configuration only. Production runs and model calls require a separate request.
