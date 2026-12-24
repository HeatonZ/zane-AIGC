# Story Video Plot-Adaptive Lighting & Anti-Gloom Defaults Plan

## Goal
Make `story_video` ("故事工坊") default styles, non-horror presets, and reference-image prompt anchoring follow the plot's natural lighting and mood instead of drifting into gloomy, desaturated grey-blue or forced-night imagery.

## Changes
1. **`scene-packages/story_video/lib/style_presets.mjs`**:
   - Update `DEFAULT_IMAGE_STYLE`, `电影感叙事插画`, `都市情感胶片`, and `年代写实电影` so lighting, warmth, and brightness follow the plot scene naturally, and add anti-gloom negative terms (`阴森发灰、死黑暗角、青灰滤镜、惨白无血色`) while keeping `中式怪谈水墨` and `冷峻悬疑纪实` intact for horror/suspense plots.
   - Update `composeShotPrompt()` for `hasCharacterRef` and `hasAnchorRef` to lock character identity and rendering medium/brushwork while letting lighting and color temperature shift with the current plot scene instead of locking a fixed dark tone.
2. **`scene-packages/story_video/lib/script.mjs`**:
   - Ensure character reference portraits use bright natural lighting with healthy skin tones (`光线明亮柔和自然，肤色通透有血色`) and scene reference prompts follow the plot's own atmosphere.
3. **`scene-packages/story_video/package.json`**:
   - Bump `story_video` to `3.3.2` and add explicit plot-adaptive lighting guidance to `description`, `inputs[image_style].defaultValue`, and `mcp.description`.
4. **`scene-packages/story_video/test/story-video.test.mjs`**:
   - Add unit tests verifying plot-adaptive lighting, anti-gloom negative guards, intact horror/suspense presets, and non-tone-locking reference guidance in `composeShotPrompt`.
5. **`package.json`**:
   - Bump version from `0.11.29` to `0.11.30`.

## Verification
- `bun test scene-packages/story_video/test/`
- `bun run ci:local`
- PR merge + zero-downtime forward hot-update (`scripts/hot_update.py prepare -> validate -> apply -> status`).
