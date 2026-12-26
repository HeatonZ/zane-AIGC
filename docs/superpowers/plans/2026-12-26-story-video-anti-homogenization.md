# 故事工坊（`story_video` v3.7.0）反同质化改造计划

## 背景与根因

基于近期产出的近 10 篇静帧故事实证排查，虽然已切换不同赛道并维护了题材关键词黑名单，成片仍高频落入同一叙事母版（隐忍老人主角 + 恶霸当众推搡/踹翻 + 掏出无字物理铁证 + 围观群众助阵 + 反派吃瘪 + 两句对称金句收尾）。

故事工坊代码层存在三个直接诱因：
1. `narrative.mjs` 中除 `warm_chronicle` 外，其余 5 个赛道共用同一套 `PAYOFF_SIGNAL_REGEX` 强打脸门禁与 `payoff` 节拍模板，迫使悬疑、寓言、历史、反常识赛道也往“反派当众吃瘪/赔钱”收敛。
2. `buildStoryWriterPromptBlock` 与告警建议里残留了此前修逻辑时写入的具象案例词（如“水泥配重”“沉是料足”“养老”“老周/陈叔”），形成隐性 few-shot 锚定。
3. `ideate_topics` 与 `write_story` 未读取近期已入库故事的结构特征，缺乏结构级防重复机制。

## 改造范围

1. `scene-packages/story_video/lib/narrative.mjs`
   - 为各赛道拆分独立的 `payoffMode`（`confrontation_payoff` / `revelation` / `irony_insight` / `historical_resonance` / `cognitive_flip` / `restrained` / `flexible`），按赛道分流后半段落点质检与节拍规划，不再对非 `silver_wisdom` 赛道强卡打脸词。
   - 清理 `buildStoryWriterPromptBlock` 与告警建议中的旧案例具象锚定词，改为抽象通用原则；放宽长短句节奏与收尾形式约束。
   - 新增 `extractStoryPatternProfile` 与 `buildAntiRepetitionBlock`，从近期已入库故事中自动提取结构标签（主角画像、开场冲突类型、反转机制、收尾模式、高频称呼/场景）并生成结构级防同质化禁令与替代原型建议。
2. `scene-packages/story_video/lib/actions/write.mjs`
   - 新增 `loadRecentStorySnapshots` 从 `story-state` 与近期 `story_<hash>` 分片读取最近已入库故事（自动排除当前正在改写的同一篇）。
   - 在 `ideate_topics` 与 `write_story` 中自动注入 `antiRepetitionBlock`，并在返回结果中附带 `antiRepetition` 摘要（保持 `adapt_source` 忠于原著不强行改结构）。
3. `scene-packages/story_video/index.mjs`、`scene-packages/story_video/package.json`（`3.6.1 -> 3.7.0`）、根 `package.json`（`0.15.18 -> 0.15.19`）与单测 `scene-packages/story_video/test/story-video.test.mjs`。

## 验证方式

- 运行 `bun test scene-packages/story_video/test/story-video.test.mjs` 验证所有既有门禁测试不回退，且新增赛道分流、锚定词清理与结构级防重复单测全部通过。
- 运行 `bun run ci:local`（含 `check:fast` + `docs:structure:check` + Python/Bun 单测）全量通过。

## 风险与回退

- 保留 `silver_wisdom` 的强冲突反杀门禁与 `styleMode: "punchy" | "restrained"` 字段，确保既有调用方与测试完全向后兼容。
- 近期历史读取仅依赖已有 `framework.store` 分片，无数据或读取异常时安全降级为空，不影响无状态单测与旧流程。
