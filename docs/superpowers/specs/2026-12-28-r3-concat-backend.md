# R3：宿主 Concat 整集导出规格

## 范围与不变项

- 同一 R3 的后续修订，从最新 `origin/main` 新建短期分支/worktree；产品按 current+1 patch，场景包版本不另升。不复活旧 PR、不改已上线历史提交。
- 默认后端改为 `concat`；显式 `ffmpeg` 仍不改既有 filtergraph、编码参数、`auto_subtitles`、`emit_editing_plan` 或 J-cut 默认值。
- `auto_j_cut_sec` 默认 **0 秒**，范围 0–2 秒；显式正值仅加在第二个业务分段起的第一个 subclip，0 关闭自动 J-cut。显式 `clips[].j_cut_sec/l_cut_sec` 仍按既有规则覆盖。
- 包 worker 不启动子进程。只有宿主 `PackageRuntime.write_export → _compose_episode` 可启动 Concat。
- 本次允许 rebase、push 和以 main 为目标的 Draft PR；**不合并、不部署、不生成真实业务素材**。

## 输入与输出

- `assemble_episode` 的 `export_backend` 为 `concat`（默认）或 `ffmpeg`；缺省/null/空串选择 concat，显式 ffmpeg 进入原 FFmpeg plan；非法值明确拒绝。
- `export_backend_fallback` 默认 true，仅精确 false 禁用回退。concat plan 添加 `exportBackend/exportBackendFallback`；显式 ffmpeg plan 只添加 `exportBackend:"ffmpeg"`。
- manifest 全局 inputs、整集合片 stage `inputFields` 和 MCP action `inputFields` 声明 `auto_j_cut_sec`、后端和回退参数。
- 新声明不收紧历史 wire forms：可选顶层 `drama_studio.auto_j_cut_sec` 的字符串/null 保留给旧 JS `Number`/新 0 默认规则，`export_backend` 的 null/空串保留给 concat 默认规则。只使用包＋字段白名单；其他 number/select、嵌套、required 和输出仍严格校验。
- 成功结果返回 `exportBackend`、`editResult {url,sha256}`、实际 `audioLimiter`；回退结果另有 `fallbackReason`。Concat 成功时另带 advisory `qc`，字段与 FFmpeg 精剪结果一致。
- 新增 `effectiveJCutSec`、`effectiveLCutSec` 两个秒数数组，顺序与最终解析的 MP4 clips 一致。J 是原声在时间线上实际提前起声的长度；L 是原声超过该视频 clip 结尾、仍在最终成片范围内的长度。无可听原声则两者均为 0。
- Concat 成功的两个 effective 数组全为 0，limiter 为 false；请求非零 J/L 或 limiter 不为 false 时不能谎报成功，必须明确回退原因或 fallback=false 错误。
- 最终 Concat 产物若音频流比视频流短且无法保留真实源尾，结果/回执增加 `audioTailTruncatedMs`（本样本 31）并强制 `qc.passed=false`；禁止插静音或延长视频掩盖。
- **Concat 只产出剪辑母版，不内置 limiter/响度归一。** 发布件必须另走显式 FFmpeg 响度/limiter 兜底（true peak ≤ -1.5 dBTP），并单独锁定发布件 SHA；不得在 Concat 内自动 limiter，也不得在 `assemble_episode` 内隐式二次调用 FFmpeg。`publish_prep` 为后续可选编排，本轮不实现。

## v1 可表达边界

`zane.editing_plan/v1` 不表达 J/L cut，也不表达 limiter、BGM/SFX/dub/FX、非 text overlay、丢弃原声、非单位原声音量及不等画布。统一可验证的 bottom/center text captions 可表达；混合/不明样式拒绝 Concat。无任何可听原声拒绝 Concat。

裁剪在本 R3 改为 **Concat 原生 `clip_trim`**，不增加固定 `+0.2s` 补偿，不通过宿主 FFmpeg 预裁：

1. 按 plan 顺序 `clips_add_sequence` 放完整 media。
2. 从真实 timeline 取得每个 clipId，校验数量与顺序。
3. 每个 clip 先尾剪：`edge="end", delta=-(media.duration-sourceOut), ripple=true`，零 delta 不调用。
4. 再头剪：`edge="start", delta=+sourceIn, ripple=true`，零 delta 不调用。
5. 从 timeline 验证视频 start/duration/sourceStart 与 plan 一致，容差为一个画布帧加 1ms；text captions 同样校验内容与时间，保留完整快照。缺失/重复 ID、未知 clip 或超出容差不能静默接受，分类为 `concat_failed:clip_ids` 或 `concat_failed:timeline_mismatch`。

未知/缺失 clipId、原生工具错误/被锁/超时走同一明确回退；fallback=false 不跑 FFmpeg。先用真实 0.2.14 MCP 做隔离合成样本，验证工具 schema 与 delta/ripple 行为，再实现。

## 生命周期与回执

- 每次创建 run 导出根内 `.concat-job-<uuid>`，project 为 job/concat，`CONCAT_MCP_ROOTS` 仅为本次 job。
- plan/media 由现有编辑计划写入器复制到 job；两 run 用 Concat-only lock 串行，FFmpeg 不等待此锁。
- stdio JSON-RPC 协议 `2025-06-18`，命令 `concat.exe --mcp headless`，可配置 `CONCAT_MCP_COMMAND`。
- 导出到 project/episode.mp4，ffprobe 验证视频流、音轨和正时长；SHA 后复制到临时文件，以 `os.replace` 发布 `episode.mp4` 与 `edit_result.json`。
- 对最终 Concat 产物复用现有 `_run_video_qc`（只读）；`qc` 为 advisory，失败/异常不改变成片字节、不阻断导出，执行失败时省略该块；音频尾短检测例外地把现有/合成 QC 标记为 failed。回执包含 planSchema/SHA、output/mtime/SHA、Concat version、文档来源 build commit `ef21b1520bb7`、ffprobe、timelineSnapshot、exportBackend、effective/limiter、可用时的 `qc` 与 `audioTailTruncatedMs`。
- 原生 Concat 的 job/工程/media 均已物化在本次 job root 内，持久计划不输出“复制到 CONCAT_MCP_ROOTS 并重算 planSha256”的手工搬迁提示；该提示只在 FFmpeg/transfer 可搬迁计划场景保留。
- 关闭完整进程树、删除 job/临时产物后才提交。取消/超时必须等待清理。失败回滚保留旧/缺省产物；回滚失败保留恢复备份。提交后备份 GC 失败只告警，不回滚一致的新产物。

## 验收契约

1. 缺省后端、缺省 `auto_j_cut_sec` → concat plan；显式 `auto_j_cut_sec=0` 不再加自动 J-cut；显式正值才在第二业务分段起加 J-cut；显式 ffmpeg 仍走旧 FFmpeg 行为。
2. 显式 concat、limiter=false、J/L=0、合法 trimmed v1 clips → 原生尾剪再头剪，ripple=true；输出 concat、timeline/时长匹配，无 FFmpeg 合成调用。
3. concat + 任意非零 J/L 或未关闭 limiter → 原因明确的 FFmpeg 回退；关闭 fallback → 明确错误、无新导出、无 FFmpeg。
4. 空/非法/上限外 plan、工具响应异常、并发、取消、超时、失败/锁 → 分类错误/回退，隔离媒体、不串 run、无进程树/job 泄漏。
5. Concat 回执有 advisory `qc` 且 FFmpeg 路径不变；原生 Concat 持久计划无手工搬迁提示，FFmpeg/transfer 计划仍保留适用提示。
6. 当前 main 下一 patch、Draft PR 与 Tested SHA 相同的 exact-head CI → 清洁工作树；不合并、不部署。

## 未验证边界

测试套件不依赖 Concat/GPU；真实 smoke 只用本 worktree 的隔离合成音视频。生产业务样本、真实长集/GPU负载和非 Windows 进程组路径不作未验证的成功声明。逐文件原子发布不等于跨文件崩溃原子事务。
