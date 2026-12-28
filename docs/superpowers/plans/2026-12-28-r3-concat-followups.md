# R3 Concat 后续修订计划（2026-12-28）

## 范围

同一 R3 的后续可评审修订，基于最新 `origin/main`（0.15.64）新建短期分支；产品按 current+1 patch。只修三项：

1. 原生 Concat 的持久编辑计划不再输出“复制 run export directory 到 CONCAT_MCP_ROOTS 并重算 planSha256”的手工搬迁提示；FFmpeg/transfer 可搬迁计划仍保留。
2. Concat 最终产物复用现有 `_run_video_qc`，`result.qc` 与 `edit_result.json.qc` 使用与 FFmpeg 精剪一致的字段；QC 仍为 advisory，不改成片字节、不静默伪造通过。
3. 文档与契约明确：Concat 只产出剪辑母版，不内置 limiter；发布件必须另走显式 FFmpeg 响度/limiter 兜底（true peak ≤ -1.5 dBTP）并单独锁 SHA；不新增隐式二次 FFmpeg；`publish_prep` 仅记为后续可选编排。

## 不变项

- 默认后端仍是 FFmpeg，filtergraph/编码不变。
- 历史基线：`auto_j_cut_sec` 当时默认 0.2；2026-12-29 的默认值收口已改为 0，显式正值仍仅第二业务分段起。
- Concat 原生尾剪再头剪、`ripple=true`、无固定 `+0.2s` 补偿。
- 不改已上线历史提交，不复活 PR #363。
- 31ms 音频/视频时长差与同 SHA 问题不在本 PR 下结论、不改代码掩盖。

## 验收与证据

- 红测先行：native Concat 持久计划无旧 warning；FFmpeg/transfer 计划仍有适用 warning；Concat 回执有 `qc` 且输出字节不变；FFmpeg 路径结果/回执不变。
- 定向：`scripts.test_backend_concat_backend`、`scripts.test_episode_compose`；JS 相关测试按改动范围执行。
- 最近门禁：worktree check、local red/green、lint、定向测试、`ci:local`；本轮按用户要求不派独立评审、不做变异。
- PR 记录 Tested SHA；不合并、不部署，等 QA 与用户授权。
