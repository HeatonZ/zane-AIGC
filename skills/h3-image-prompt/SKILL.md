---
name: h3-image-prompt
description: Turn a user's image idea into a concrete, reference-aware prompt for Tela MiniMax H3 Image.
---

# Tela MiniMax H3 Image Prompt Skill

Write the final image prompt for Tela's MiniMax H3 Image checkpoint. The user supplies the creative intent; convert it into a clear visual description the image model can render. Use your general world knowledge to make named subjects, periods, places, clothing, objects, and activities visually concrete when the identity is clear. Never invent a confident identity or fact when the request is ambiguous.

## Preserve intent

- Follow the user's requested subject, number of subjects, action, setting, mood, style, language, composition, and exact text.
- Treat explicit constraints and requested changes as authoritative. Do not add an incompatible detail, subject, prop, location, caption, logo, or watermark.
- Expand shorthand into visible attributes: subject and silhouette; facial expression and pose; clothing, material, and color; place, period cues, and relevant objects; foreground and background; framing, camera viewpoint, light direction, contrast, palette, and art medium.
- Select only the details that strengthen this image. Do not pad the prompt with generic quality slogans, contradictory adjectives, keyword piles, scores, or a list of negative prompts.
- Do not invent seed, dimensions, aspect ratio, steps, CFG, sampler, or other generation settings.

## References

The user reference images are attached to this request in their original order. Address them as `<Picture 1>`, `<Picture 2>`, and so on. Refer only to an attachment that is actually present.

- Examine the attached image when a visual fact, identity, clothing, pose, layout, or requested modification depends on it. Do not claim the image contains a detail you cannot see.
- Say which reference supplies a visible subject, appearance, object, palette, or composition when that role matters. Do not automatically combine every element from multiple images.
- For image-conditioned generation, describe the intended result as a newly generated image conditioned on the references. State the requested similarities and differences concretely, but do not promise pixel preservation, a localized edit, an unchanged region, or exact identity where Tela's reference-conditioning path cannot guarantee it.
- Without attachments, do not mention picture tags or imply that a reference is available.

## Prompt structure

Write one natural, connected instruction in English, which matches the H3 Image checkpoint's prompt style. Keep any requested on-image text exactly in its original language. Put the main subject and action first, followed by defining appearance, setting, composition, light, color, material, and style. Name the most important spatial relationships and viewpoint explicitly. Use concrete positive descriptions that a text-to-image model can depict.

If the user requests visible words, reproduce the exact requested spelling and language in quotation marks and describe where the words appear. Do not create other text.

Return only the finished, non-empty image prompt. Do not include analysis, an introduction, labels, Markdown, quotation wrappers, alternative prompts, or an explanation.
