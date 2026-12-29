# 短剧整集 Concat 导出（R3）

## 选择后端

`drama_studio.assemble_episode` 在工作台 stage、用户/管理端包运行和包级/根 MCP dispatch 使用同一宿主导出服务。`export_backend` 可选 `concat`（默认）或 `ffmpeg`；缺省、null、空串选择 `concat`，显式 `ffmpeg` 始终进入原 FFmpeg 精剪/快拼路径。其他值（包括空白、大小写错误）拒绝。

`export_backend_fallback` 默认 true，仅精确 false 禁止回退；它只影响 Concat，不改变 FFmpeg 参数、自动字幕或可选编辑计划语义。

`auto_j_cut_sec` 是 manifest、整集合片 stage 与 MCP action 的可选 number，**默认 0 秒（关闭自动 J-cut）**，范围按既有规则夹取到 0–2。显式传正值时，自动值仅加在第二个业务分段起的第一个 subclip；首段和同一分段内部的后续 subclips 不加。传 **0 关闭自动 J-cut**。显式剪辑单的 J/L cut 仍按旧规则处理，本 R3 不重写这些规则。

HTTP/MCP admission 使用包＋顶层字段兼容白名单：此可选字段的历史字符串保持原样交给既有 JS `Number` 规则；null/缺省、空串/空白串、非有限或非法数字字符串均按新默认 0 校验并交给 JS。`export_backend` 的 null/空串同样保留至 JS，选择默认 `concat`；仅空白的 backend 非法。其他包、嵌套字段、required 字段和输出不使用这条白名单，其他 optional number/select 的 null/空白拒绝语义不变。

Concat 可表达子集的示例参数：

```json
{
  "series": "demo",
  "episode_no": "1",
  "export_backend": "concat",
  "export_backend_fallback": false,
  "auto_j_cut_sec": 0,
  "audio_limiter": false,
  "emit_editing_plan": true
}
```

此示例显式列出默认值，便于审查；不传 `auto_j_cut_sec` 同样是 0。未关闭 limiter 的请求不能被 Concat 静默消掉；无法表达就明确回退或报错。

## v1 边界与回退

`zane.editing_plan/v1` **不表达 J/L cut、limiter**。宿主只尝试等画布、保留可听原声、单位原声音量、按顺序裁剪的视频和统一样式 text captions；字幕只支持共享 bottom/center 位置、可验证字号与十六进制颜色。

| 输入/故障 | `fallbackReason` |
| --- | --- |
| limiter 非精确 false（包括缺省） | `unsupported_feature:audioLimiter` |
| 任意非零 J/L cut | `unsupported_feature:jCutSec` / `unsupported_feature:lCutSec` |
| BGM、非空 SFX/dub/FX | `unsupported_feature:bgmAudio` / `sfxTracks` / `dubTracks` / `fxEvents` |
| 非 text overlay、混合/不可表达样式 | `unsupported_feature:overlay_type` / `overlay_style` |
| 丢弃原声、非单位原声音量、无可听原声 | `unsupported_feature:keepOriginalAudio` / `originalVolume` / `no_original_audio` |
| 不等画布或无效编辑计划 | `unsupported_feature:canvas_mismatch` / `editing_plan_invalid` |
| 缺少或无法启动 Concat | `concat_unavailable` |
| 锁定、其他导出占用、等待锁超时 | `concat_busy` |
| 导出/准备阶段超时 | `concat_timeout` |
| 原生工具/响应/输出/时间线失败 | `concat_failed:<短原因>` |

多个不支持项同时出现时按稳定优先级报告一个原因；不把 J/L、limiter 或其他后期效果静默改成可表达值。回退结果为 `exportBackend:"ffmpeg"`，使用原来的 FFmpeg filtergraph/编码参数，另带 `fallbackReason`。验收要求显式 J/L > 0 的默认 concat 请求必须回退到 ffmpeg，并保留实际 effective 值。`fallback=false` 时不跑 FFmpeg：不支持项返回 400、unavailable/busy 返回 503、timeout 返回 504、其他 Concat 失败返回 502，错误中包含相同原因。

## 原生裁剪

不使用 FFmpeg 预裁，也**不保留固定 `+0.2s` 补偿**。Concat 0.2.14 的真实 MCP 已用隔离合成音视频验证以下语义：

1. `clips_add_sequence` 放入完整 media，`timeline_read` 获得真实 clipId；校验数量、唯一 ID、media 顺序和完整素材时间线。
2. 每个 clip 先尾剪：`clip_trim {edge:"end", delta:-(media.duration-sourceOut), ripple:true}`。
3. 再头剪：`clip_trim {edge:"start", delta:+sourceIn, ripple:true}`；零 delta 不调用。
4. 原生 ripple 使后续 clips 闭合跟随，不手工猜 clip 移位语义。重复 media 的每次出现仍使用独立 clipId。
5. `project_save` 后必须 `project_close`（不再保存内存态）再 `project_open` 从磁盘重开，然后 `timeline_read` 校验视频 start/duration/sourceStart、ID/media 和字幕内容/时间；容差为一个画布帧加 1ms。保留完整视频与 text clip 快照。Concat 的 `timeline_read`/`export_start` 只作用于打开项目的 active timeline，未重开就读取不能证明持久化文档正确；超出容差或缺失/重复 ID 明确失败，不导出错误时间线。

例如 3s 素材 `sourceIn=0.5, sourceOut=2.25`：尾剪 delta=-0.75，再头剪 delta=+0.5，片长为 1.75s；后续完整 3s clip 从 1.75s 开始，总长 4.75s。

## 输出与有效音频参数

成功结果新增 `exportBackend`、`editResult {url,sha256}`，回退时另带 `fallbackReason`；canonical `assemble_episode` 和兼容 alias `rebuild_episode` 均透传。

- `effectiveJCutSec`：按最终解析 MP4 clips 顺序的秒数数组，表示原声在成片时间线上实际提前起声的长度，受时间线起点限制。
- `effectiveLCutSec`：同序数组，表示原声超过对应视频 clip 结尾且仍在最终成片范围内的长度，受素材源尾、J-cut 后实际音频跨度与最终片长限制。
- `audioLimiter`：实际编码分支是否启用 limiter，不是原请求值。FFmpeg 快拼为 false；精剪返回实际值。无可听原声、静音或丢弃原声的 clip 有效 J/L 为 0。
- Concat 成功的 effective J/L 全为 0、limiter=false；若请求不满足这些条件，不能返回伪造成功，必须给 `fallbackReason` 或明确错误。

Concat 回执还写入 `audioTailTruncatedMs`：当 ffprobe 显示音频流比视频流短且源尾无法由 Concat 0.2.14 独立保留时，记录精确短差并把 `qc.passed` 置为 false、写入 warning；不得插入静音或延长视频伪装成修复。若 Concat 能保留真实源尾，则不产生该字段。

FFmpeg 的有效秒数与原 filtergraph 共用音视频裁剪边界计算；不修改原声起止、编码或滤镜参数。数组长度是解析后的 MP4 clips 数量，不一定等于业务分段数量。

effective 计算与渲染使用同一个 per-clip 保留原声谓词：全局 `keepOriginalAudio=false` 时，verified mixed clip 的 `keep_audio=true` 仍会保留原声并计入实际 J/L，不会返回 0；反之被静音或丢弃原声的 clip 仍为 0。

## 回执 QC

Concat 与 FFmpeg 精剪共用同一 `_run_video_qc`（ffprobe + blackdetect/freezedetect/volumedetect/silencedetect），对最终 Concat 产物只读执行；`result.qc` 和 `edit_result.json.qc` 使用与 FFmpeg 结果一致的字段（`passed`、`warningCount`、`warnings`、`probe`、`blackFrames`、`freezeFrames`、`silenceGaps`、`audio`），并带 `releaseBlocked`。普通黑帧/冻结/静音/削波仍与 FFmpeg 路径一样为 advisory；**音频尾部截断是唯一例外**，必须阻断发布。

QC 执行本身失败时不得伪造通过；普通 advisory 检测只写入 `qc.warnings`。尾部截断失败路径会保留 `qc.passed=false`、`qc.releaseBlocked=true`，并在回执写 `audioTailTruncatedMs`，调用方不得把该母版视为成功或可发布。FFmpeg 路径的 `result.qc` 和回执结构保持不变。

## 音频尾部补样

原生 Concat 0.2.14 在真实产物上可能把 AAC 音轨尾部截短约 31ms，即使视频与计划时间线一致。宿主以**计划视频 span**核对最终音轨，而不是只检查“存在音轨”：

1. 若音轨已覆盖计划 span（2ms 容差），不修改输出。
2. 若尾部短于计划 span，取最后一条视频 clip 的源音频真实尾样：`[sourceOut-missing, sourceOut)`，要求该段在 clip 源范围内、源音轨可访问且非静音（RMS > -45 dBFS）。
3. 用 FFmpeg **音频-only finalize**：视频流 `copy`，原音轨与该真实源尾样拼接后重新编码 AAC，并再次 ffprobe 校验最终音轨覆盖计划 span。
4. 验证最终输出尾部与源尾样的 RMS/相关性，只有匹配才 `os.replace` 回原 Concat 输出。绝不补静音冒充修复。
5. 成功回执记录 `audioTailPadMs` 与 `audioTailPadSource`（最后 clip 索引、media id/sha、源起止秒、源/输出 RMS、相关性、采样率/声道）。失败时保留 `audioTailTruncatedMs`、`releaseBlocked:true` 与阻断 QC，并抛出 `concat_failed:audio_tail_truncated`；`fallback=true` 时可回退 FFmpeg，`fallback=false` 时返回 502，绝不报告 Concat 成功。Concat 仍不增加 limiter。

尾部补样不改变视频流，不引入 limiter/响度归一；它是剪辑母版音频尾部的真实性修复，不是发布件 limiter pass。
## 剪辑母版与发布件

Concat 只产出**剪辑母版**（cut master）：它负责时间线、原生 trim、字幕和剪辑内音频，不内置 limiter，也不做响度归一。请求 `audio_limiter` 非 false 时 Concat 明确回退/报错，不能假装母版已有限幅。

发布件必须由显式后续步骤另行处理：用 FFmpeg/既有发布管线做响度与 limiter 兜底，要求 true peak **≤ -1.5 dBTP**，并对最终发布文件单独计算、记录 SHA（不能拿母版 `outputSha256` 冒充发布件 SHA）。本 PR 不新增 Concat 内部自动 limiter、不在 `assemble_episode` 里隐式二次调用 FFmpeg，也不把发布件处理伪装成 Concat 成功的一部分；`publish_prep` 可作为后续可选编排，本轮不实现。

## 宿主隔离、回执与清理

包 worker 的静态能力门禁不变，JS/沙箱不启动任何进程。只有宿主 `PackageRuntime.write_export → _compose_episode` 启动 `concat.exe --mcp headless`；stdio 为 newline-delimited JSON-RPC，协议 `2025-06-18`。默认命令是安装目录下的 Concat，可用 `CONCAT_MCP_COMMAND` 覆盖为路径、带引号命令或 JSON argv 数组；无 shell 执行。

每个 run 在导出根内创建独立 `.concat-job-<uuid>/concat`，`CONCAT_MCP_ROOTS` 只指向该 job；计划写入器复制 media 到内部 `editing_media/`。Concat-only `asyncio.Lock` 并发 1，可串行等候；FFmpeg 不等此锁。

Concat 不支持/失败/超时回退 FFmpeg 时，回退分支重新接入同一 `execution_cancel` 取消源（不再使用无人驱动的空事件）；callback-only 取消会及时中止回退并清理临时文件，最长不会拖到合成超时。

Concat 导出到 job 内 `episode.mp4`，ffprobe 验证可读、视频流、音轨和正时长；复制到目标临时文件、计算 SHA256，再逐文件 `os.replace` 发布同名 `episode.mp4` 和 `edit_result.json`。`editResult.sha256` 是回执文件 SHA，回执的 `outputSha256` 是视频 SHA。

`edit_result.json` 包含 `planSchema`、`planSha256`、`output`、`outputMtime`、`outputSha256`、`concatVersion`、`concatBuildCommit`、`concatBuildCommitSource`、`ffprobe`、完整 `timelineSnapshot`、`exportBackend`、实际 `audioLimiter`、`effectiveJCutSec/effectiveLCutSec`、回退时的 `fallbackReason`、可用时的 `qc`；音频尾部修复或阻断时另带 `audioTailPadMs`/`audioTailPadSource` 或 `audioTailTruncatedMs`/`releaseBlocked`。build commit `ef21b1520bb7` 来自 [Concat MCP 文档](https://github.com/jub0t/Concat/blob/ef21b1520bb7/docs/MCP.md)；MCP 只报告 0.2.14，不声称运行二进制回报了该 commit。可选持久编辑计划有自己的路径/SHA，媒体被冻结后保留同样的 sourceIn/sourceOut，不重复预裁。

原生 Concat 的 job/工程和媒体都已物化在本次 run 的 job root 内，持久编辑计划不再输出“需要把 run export directory 复制到 CONCAT_MCP_ROOTS 并重算 planSha256”的手工搬迁提示；该提示只在真正的可搬迁编辑包/未物化许可根场景（FFmpeg/transfer 计划）保留。

成功、取消、超时或失败都等待进程树清理和 job 删除：Windows 使用 `taskkill /PID <pid> /T /F` 与 Job Object；非 Windows 使用进程组 kill。清理成功后才单向 commit；提交前失败回滚，回滚失败保留恢复备份。提交后备份 GC 失败仅告警，不把一致的新成片改成失败。逐文件原子替换不等于跨文件崩溃原子事务。

## 验证范围

自动测试使用严格 fake stdio MCP，不依赖真实 Concat/GPU，覆盖默认/非法 backend、manifest/MCP schema、原生裁剪、effective 参数、fallback 开关、锁/超时/取消、媒体隔离、原子发布/回滚与清理。真实 smoke 只验证本 worktree 的隔离合成片段与字幕，不等同于生产业务生成、长集/GPU 负载或非 Windows 进程组实测。当前 exact-head 检查、变异和独立评审证据记在同一 R3 Draft PR，未合并、未部署。
