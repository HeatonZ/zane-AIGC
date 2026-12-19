# 修复短剧工坊外部 Agent 反馈问题（P0–P2）

## 范围与目标
针对外部 Agent 实测 `drama_studio` 暴露的 5 类问题，一次性完成 P0–P2 改造并升版至 `v0.4.5`：

1. **P0 · 修复 `DirectLlmProvider` 误捞嵌套子对象 & 连续同错熔断**（`backend/engine/providers/core.py`）
   - 外层 `{` 解析失败时，不再把内层子对象（如 `boards[0]`）当作顶层对象误报 `LLM_OUTPUT_SCHEMA_MISMATCH`，改为返回 `LLM_OUTPUT_PARSE_FAILED` 并附带期望顶层字段提示。
   - 连续两次出现相同 `schema_mismatch` 时提前停止重试并标注为已知契约故障，避免无意义重试。
2. **P0 · 同步 `drama_studio` 绑定场景版本**（`scene-packages/drama_studio/package.json`）
   - 将 `story`、`visual_assets`、`storyboard` 的 `versionId` 同步至线上最新已发布快照（含 `story_storyboard` v11 的 240s 超时与严格 `jsonSchema`）。
3. **P1 · 失败降级指引与出片自检回执**（`ideate.mjs`、`storyboard.mjs`、`produce.mjs`）
   - `create_story` / `generate_storyboard` 失败时附带明确的降级路径（手动 `create_episode` / `run_segment` + `brief` 直出）。
   - `run_segment` 返回结构化 `receipt`（含 `mode`、参考图挂载状态、`refMapping`、`targetSeconds`、`symbolicPropMode`、`fileCount`）。
4. **P2 · 文字道具符号化保底与可行边界说明**（`state.mjs`、`series.mjs`、`episode.mjs`、`assets.mjs`、`produce.mjs`、`package.json`）
   - 新增可跨集继承的 `symbolic_prop_mode` 开关，开启后在定妆与出片提示词中自动注入符号化保底约束。
   - 在 `package.json` 描述与 MCP 工具说明中补充文字/数字、精细小物件、表情控制边界及降级路径。

## 验证方式
- `bun test scene-packages/drama_studio/test/drama-studio.test.mjs`
- `bun run ci:local`（覆盖 `docs:structure:check`、`typecheck`、`worktree:check`、`lint`、`docs:ai:check`、`test:python` 与全量 Bun 单测）

## 风险与边界
- 仅收紧外层破损 JSON 的回退策略，保留对合法 Markdown 围栏与自然语言前缀包裹 JSON 的兼容。
- `symbolic_prop_mode` 默认关闭（`false`），不影响存量剧集与默认提示词行为。
