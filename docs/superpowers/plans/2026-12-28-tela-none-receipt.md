# Tela 非 H3 显式 none 回执修复

**等级：B。** 局部 provider 后端修复，已有 H3/provider/外轨测试作为邻域；不改变 HTTP/MCP 入参或 package 校验。

**基线：** `origin/main` `949de702971c3d19090276fef210bffa853ad60d` / 0.15.57。使用独立 worktree `tela-none-audio-receipt`、分支 `fix/tela-none-audio-receipt`；交付版本 0.15.58（若 main 推进，先核对实际版本与相关修复，不覆盖冲突）。保持 Draft，不合并、不部署。

## 范围与根因

Tela 的 none 证明目前只在 `h3_video` 时写入，非 H3（10Eros checkpoint）即使实际无音轨也缺少 `audio:none` 回执，因而 external host 正确拒绝。只在 provider 根据实际提交的 `fields.audio` 对临时视频执行真实 ffprobe，通过后写 none/0 回执；不放宽 `segment_audio.py`，不相信客户端字段。

## 验收契约（输入 → 可观察结果）

1. 非 H3 视频实际提交 none + 实测零音轨 → completed，artifact sidecar 与后端结果均包含 `audio:"none"` / `audioStreamCount:0`；provider 产出的真实 sidecar 可贯通 external mix。
2. 同样提交 none，但产物含音轨 → `TELA_NATIVE_AUDIO_PRESENT`，不发布视频或 none 回执；无视频/探测失败/缺少 ffprobe 同样明确失败。
3. H3 缺省 none、显式发声拒绝、含音轨拒绝、缓存/序列化门禁保持原行为与错误码。
4. 非 H3 缺省或 generate → 不补造 none 回执；没有后端 none 证明的 raw 不能进入 external。image 行为不变。
5. 不修改业务数据、场景 publication、生产配置，不调用真实模型/GPU/API，不读取测试或生产 series。

## 边界矩阵

| 入口/状态 | 应有行为 | 验证范围 |
| --- | --- | --- |
| provider 视频 / 非 H3 / 显式 none / 静音 MP4 | 实测后写 none/0 | CPU ffmpeg + 真实 ffprobe |
| provider 视频 / 非 H3 / 显式 none / 有声 MP4 | 明确拒绝，无 none sidecar | CPU 反例 |
| provider 视频 / 非 H3 / 字段缺失或 generate | 保持默认生成语义，不声明 none | 合法邻域 |
| provider / reproduce 后实际提交 none | 以最终 fields 而非原输入决定证明 | 真实参数合并邻域 |
| provider / H3 / 缺省、generate、raw 含音轨、缓存篡改 | 保持原硬门禁 | 原 H3 回归 |
| provider / image | 不追加视频 none 证明 | 原 image 回归 |
| provider / 非 H3 / none / ffprobe 缺失或 MP4 损坏 | 明确失败，无 none 证明 | 边界测试 |
| external host / provider none 真实回执 | 保留 owner/run/step/hash 校验，成功混音 | provider→host CPU 集成 |
| external host / 无 none 回执或非 none | 拒绝，不信客户参数 | 原来源反例与新增邻域 |
| 既有非 H3 缓存 | 不修改历史文件或补造旧回执；已存 none 结果仍可重放 | 缓存邻域；生产历史迁移明确不做 |

## 做法与验证

- [ ] 仅提交计划/文档入口，创建 Draft PR；本轮前置已在独立 worktree 写下最初红绿测试，实施先于 Draft 的流程偏差须记录，不伪称先建 Draft。
- [ ] 红测：非 H3 静音缺字段、有声产物被接受；正常默认生成与外轨合法邻域保持。
- [ ] 最小 provider 修复：H3 原 verifier 不改；非 H3 实际提交 none 时探测临时 MP4，再写 none/0。
- [ ] 补 provider→external 的真实 sidecar 集成、缺省/损坏/缺依赖/参数合并边界；音轨探测不 mock。
- [ ] 定向回归与单点变异证明守卫承重；运行 lint、docs:structure:check、docs:ai:check。
- [ ] 根 version 升至当前 main + 1，仅改版本行，无依赖/锁变化。
- [ ] 最终精确 head 运行完整 `bun run ci:local`（Python/Bun 全量），更新 Draft PR 的计数、SHA、红绿、未验证项；不 Ready/merge/deploy。独立评审留在 Draft 阶段安排。

## 实施文件

`backend/engine/providers/core.py`、`scripts/test_h3_external_audio.py`、`scripts/test_segment_external_mix.py`；必要的既有 provider CPU 测试 fixture 适配、根版本与本计划。`segment_audio.py` 保持逐字节不变。
