# produce_segment 显式空台词与最短时长预检修复 计划

**Goal:** `dialogue: []` 明确表示本段无台词（不回落该段存档旧台词），`target_seconds` 不在视频场景 3–30 秒范围内时 dry_run 即拦截并点名参数。

## 背景与范围

Hermes 经 A2A 反馈两条实测问题（2026-12-26）：

1. 单段重出插入镜时传 `dialogue: []` 想表达「无台词」，dry_run 里却出现该段旧 `dialogue_entries` 里的台词。
   - 根因：`normalizeDialogueEntries` 对空数组按「未传」处理并回落 `plannedDialogueLines`；produce 传给 `buildCharacterDialogueBlock` 的回落源仍是存档 `dialogue_entries`，随后 `explicitDialogueOverride` 又因 entries 非空而成立；H3 编译器还有一层 `plannedSeg.dialogue_lines` 回落，且 `effectiveH3Beats` 中 beat 自带台词也会在多镜模式下生成 `<d>`。
2. `target_seconds: 2.4` dry_run 通过、实拍被场景拒绝（`请填写 3–30 秒视频时长`）。
   - 根因：preflight 允许 2–30 秒；produce 的 `sceneInputs.time` 下限夹紧为 2，而生产视频场景 `time` 输入 minimum=3（DB `scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979` v53 实测）。

范围：只改 `scene-packages/drama_studio/lib/actions/produce.mjs` 与 `lib/preflight.mjs`；不改视频场景定义（放宽 2 秒下限不在本次范围，待需求方/owner 决定）。`dialogue` 省略或为 `null`/空字符串仍沿用存档，行为不变。

## 做法

- 新增 `isExplicitEmptyDialogueInput`：识别空数组与字符串 `"[]"` 为显式空；空字符串与 `null`/`undefined` 仍视为未传。
- `explicitEmptyDialogue` 时：
  - `buildCharacterDialogueBlock` 的 `plannedDialogueLines`/`plannedSpeakers` 传空（不用存档回落）；
  - `explicitDialogueOverride` 为 true（用于剥离存档 brief 分镜行里的「台词：」列；只要显式传了 dialogue 就为 true，含全部被过滤的情况）；`briefForPrompt` 只在 `!explicitBriefChanged`（brief 来自存档）时剥离；
  - `effectiveH3Beats` 去掉 beat 的 `dialogue`/`speaker`；
  - H3 `dialogueLines` 参数在显式 dialogue 无 entries 时不再回落 `plannedSeg.dialogue_lines`；
  - 正式出片落账时清空 `record.dialogue_lines`/`dialogue_entries`/`record.speakers`，清掉 `record.panels[].dialogue/speaker`，并将 `record.brief` 写成剥离「台词：」列后的文本——确保**下一次省略 dialogue/brief 的重拍**也不会从 brief 或 panels 重新派生出旧台词；dry_run 不落账。
- preflight：`target_seconds` 有效范围改为 3–30（整数/小数先过范围，沿用原有取整逻辑），报错文案 `3–30` 与 `target_seconds` 值保持点名。
- produce `sceneInputs.time` 下限夹紧 2 → 3（覆盖未显式传 `target_seconds` 而存档目标值为 2 的场景）。

## 验证

- 新增 `scene-packages/drama_studio/test/produce-dialogue-empty-min-seconds.test.mjs`（红测先跑失败）：
  - 显式 `dialogue: []` dry_run 与正式出片都不带存档旧句，落账清空；`"[]"` 同理；
  - 省略 `dialogue` 时仍沿用存档台词（防误伤）；
  - 不传 beats 时不使用存档 panels 派生台词；beats 台词与显式 `dialogue: []` 冲突时以空台词为准；
  - 未另传 brief 时从存档 brief 剥离「台词：」列；
  - `target_seconds` 为 2.4/2/1/"abc" 在 dry_run 预检拒绝并点名；3 秒通过；
  - 存档目标时长为 2 秒且未传 `target_seconds` 时，提交场景的 time 夹紧为 3。
- 同步调整 `drama-studio.test.mjs` 中按旧 2 秒下限断言的用例（改为 3 秒）。
- 变异验证：针对各分支做变异（撤掉空数组抑制、去掉落账清空、保留 dialogue_lines 回落、preflight/夹紧下限退回 2 等）须被测试抓到，跑后源码 sha256 恢复一致。
- 生产真实存档只读验证：读取该剧分集 KV 存档 + Hermes 原请求 `p_insert_s01_repro.json`，在隔离子进程中分别跑 origin/main 基线与改后代码对比（不往生产写库、不触发任何场景）。
- `bun test scene-packages/drama_studio/test/` 全过 + `bun run lint` / `typecheck`。

## 风险

- 对存量调用方唯一行为差异：显式传空数组的调用现在得到无台词而不是沿用存档（这正是预期修复）；未传 dialogue 的调用不受影响。
- 2 秒路径不再可提交（真实场景本来就不接受），相关单测同步更新为 3 秒。
