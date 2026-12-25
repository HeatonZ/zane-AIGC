# 故事工坊剧情逻辑与常识质检升级（`story_logic_review` + `story_video` v3.6.0）

## 背景
《电瓶·巷口修车铺 #1》在 `story_video` v3.5.4 正则叙事质检中拿了 S（100/100），但实际剧情存在多处硬伤：纯水泥块无法通电骑三天也不会鼓包、钱胖子明知是假货还主动赌十倍赔、前赌十倍赔后只退原价、三天发现链路与“沉是料足”金句零铺垫、开启无可读文字约束却靠“收据+壳底刻号”破局。同时 `write_story` 静默丢弃了调用方传入的 `constraints` 与 `audience`。

## 范围
- 平台底层场景层：
  - 新建并发布独立语义审稿场景 `story_logic_review`（单步 `core.llm`，`jsonSchema.strict: true`，两阶段先 `fact_audit` 后 `defects`，针对《电瓶·巷口修车铺 #1》阳性样本与逻辑自洽阴性样本做线上双样本校准）；
  - 增强 `story_creation` 与 `long_text_adaptation` 的提示词底线（物理/生活常识、反派智商、赌注对账、伏笔金句回扣、无字画面铁证与首句禁纯简历数字），不改变任何输入/输出契约。
- `scene-packages/story_video`（`3.5.4 -> 3.6.0`）与根 `package.json`（`0.15.8 -> 0.15.9`）：
  - 新增 `lib/storyReview.mjs`（`normalizeLogicReview`、`runStoryLogicReview`、`mergeLogicReviewIntoAudit`），未绑定场景或解析失败时优雅降级，存在 `blocker` 时 fail-closed 强制 `passed=false`；
  - 升级 `lib/narrative.mjs`：修正 `silver_wisdom.hookRule`，扩展 `buildStoryWriterPromptBlock` 接收 `constraints` / `audience` / `symbolicPropMode` / `logicRewriteBrief` 并补齐逻辑常识硬规范；新增轻量 `warn` 规则 `BIO_ONLY_OPENER` 与 `UNFULFILLED_MULTIPLIER_STAKE`；
  - 修复 `lib/actions/write.mjs` 丢弃 `constraints` / `audience` 的缺陷，并在 `write_story` / `adapt_source` 自动改稿循环中默认接入 `story_review`（`auto_story_review` 默认 `true`，`max_rewrite_rounds` 默认 `2`）；
  - 新增独立动作 `review_story`（不篡改 `story`/`frames`/`narration.stale`），支持对存量/新稿体检并持久化 `logicReview` 与合并后的 `narrativeAudit`；`create_story`/`update_story` 支持显式 `auto_story_review: true`；
  - 更新 `package.json` manifest、`lib/state.mjs`、`lib/adminRuns.mjs`、`index.mjs`、`scripts/test_backend_scene_packages.py` 与单测。

## 验证方式
1. 线上 `story_logic_review` 双样本校准：阳性《电瓶·巷口修车铺 #1》返回 `passed=false` 且命中关键 `blocker`；阴性自洽短故事返回 `passed=true` 且 0 `blocker`。
2. 单测覆盖：`constraints`/`audience` 透传、自动审稿抓 `blocker` 触发重写自愈、超限 `strict` 拦截、未绑定/异常降级、fail-closed 强校验、`review_story` 无副作用落库、`BIO_ONLY_OPENER` / `UNFULFILLED_MULTIPLIER_STAKE` 告警、`adminRuns` 投影。
3. 门禁：`bun test scene-packages/story_video/test/`、`bun run docs:structure:check`、`bun run docs:ai:check`、`bun run ci:local`、`bun run check`。
4. 合并后重载 `story_video` 到 `3.6.0`，对线上真实故事《电瓶·巷口修车铺 #1》执行 `review_story` 端到端验收。

## 风险与对策
- 旧单测 mock 环境未注册 `story_review`：`runStoryLogicReview` 先检查 `framework.scenes?.list?.()`，未绑定时直接跳过并记录告警，不调用 `scenes.run`。
- LLM 审稿误判或偶发格式异常：采用 `jsonSchema.strict: true` 与两阶段 `fact_audit -> defects` 约束引用原文 `evidence`；解析异常或超时按优雅降级处理。
- 修改线上场景丢失配置：更新 `story_creation` 与 `long_text_adaptation` 前先 `GET` 读取最新 `draft` 和 `revision`，仅在对应 `promptTemplate` 中增量追加。
