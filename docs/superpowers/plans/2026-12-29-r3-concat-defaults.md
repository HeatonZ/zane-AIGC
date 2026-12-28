# R3 Concat 默认后端与默认 J-cut 收口

## 范围

- 在同一 R3 范围内，从最新 `origin/main` 新 worktree/短期分支实现；不复活旧 PR，不改已上线历史提交。
- 将 `drama_studio.assemble_episode` 的 `export_backend` 默认值改为 `concat`，`export_backend_fallback` 保持默认 true。
- 将 `auto_j_cut_sec` 默认值改为 0；显式正值仍只在第二业务分段起的首个 subclip 生效，0 关闭。
- 保留 #372 的 Concat advisory QC、旧 `CONCAT_MCP_ROOTS` warning 清理和原生 trim 语义。

## 验收契约

1. 未传 `export_backend`、`auto_j_cut_sec` 的三段样例得到 concat plan，`effectiveJCutSec=[0,0,0]`，无 `fallbackReason`。
2. 显式 `ffmpeg` 仍走 FFmpeg；显式 J/L > 0 的默认 concat 请求回退 ffmpeg 并保留 `fallbackReason/effective`。
3. manifest 全局 inputs、stage 与 MCP `inputFields` 默认值一致；HTTP package detail 的 `fields/inputDefaults` 同步可见。
4. Concat 输出若真实音频尾短于视频且源尾不可独立补，回执保留 `audioTailTruncatedMs` 并强制 `qc.passed=false`；不插静音假修。
5. 不改 story_video，不改 FFmpeg filtergraph/编码，不做独立评审/变异（按本轮最新门禁），不合并、不部署。

## 验证

- 先红测，再实现；跑定向 Python/JS、manifest/MCP contract、HTTP inputDefaults。
- `ci:local` 仅在最新 main 的 hotupdate 残留用例为绿时执行；base red 时报告并停用假绿，不使用 skip/warning 绕过。
- 最终记录精确 head、版本、PR Tested SHA 与未验证项。
