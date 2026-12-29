# AIGC 工作台剪辑边界与 NLE 交接契约

本文档定义 AIGC 工作台（以 `drama_studio` 短剧工坊为代表）在「剪辑」能力上的职责上限与外部 NLE 交接边界。

## 核心原则

AIGC 工作台负责**素材生产 + 轻量合片封顶**，不演变为非线性剪辑软件（NLE）：

- **工作台内保留（轻量合片上限）**
  - `trim_take`：零 GPU 算力的单段头尾裁切（生成新 take，保留原版可回切）。
  - `assemble_episode`：标准整集粗剪/母带合片（无损快拼、片段重排、基础字幕叠加、原声/外轨对白/音效与防削波限幅）。
  - `export_editing_plan`：**零渲染工程交付**（`mode: "editing_plan_only"`），冻结当前选片媒体并输出 `zane.editing_plan/v1` 与标准 OpenTimelineIO 时间线（`episode.otio`），不启动 FFmpeg 转码，不启动 Concat，不写入 `episode.mp4`。
- **工作台外承接（外部 NLE 或独立剪辑 MCP）**
  - 交互式多轨时间线 UI 与关键帧动画。
  - 复杂画面特效（`fx_events`：`shake` / `flash_white` / `flash_black` / `punch_zoom` 已冻结为历史兼容参数，不再暴露于 MCP 工具契约，调用时会发出弃用告警）。
  - 复杂转场、LUT 调色、抠像/合成与动态花字模板。
  - 精细多轨混音、动态闪避（ducking）、空间音频与母带响度精修。

## 上下游交接契约

外部 NLE（DaVinci Resolve、Kdenlive、Premiere Pro、剪映等）或独立剪辑 MCP 通过以下标准化交付物承接精剪：

| 文件 | 格式 | 说明 |
| --- | --- | --- |
| `editing_plan_v1.json` | `zane.editing_plan/v1` | 工作台内部规范化剪辑计划（含 canvas、clips、audio、captions、media sha256 与导出警告）。保留 60 秒 / 60 clips 校验边界以兼容现有 Concat 契约。 |
| `episode.otio` | `OTIO.Timeline.1`（OpenTimelineIO） | 零依赖导出的开放时间线 JSON：`V1` 视频轨（含 `ExternalReference.1` 相对路径、精确 `RationalTime.1` 源入出点、`LinearTimeWarp.1` 变速与字幕 `Marker.2`），音频按 `role`（`narration` / `ambience` / `bgm`）分轨并自动避免同轨重叠。 |
| `editing_media/*` | 冻结媒体副本 | 参与时间线的视频/音频文件副本（以相对路径 `editing_media/<basename>` 引用，便于跨机/跨工具迁移）。 |

### 下载与安全边界

所有交接产物沿用同一导出下载端点，受账号归属隔离（非所有者返回 `404`）与路径穿越白名单保护：

```text
GET /api/v1/self/packages/{package_id}/runs/{run_id}/export?file=editing_plan_v1.json
GET /api/v1/self/packages/{package_id}/runs/{run_id}/export?file=episode.otio
GET /api/v1/self/packages/{package_id}/runs/{run_id}/export?file=editing_media/<filename>
```

## 动作使用约定

- **只需要把素材和粗剪时间线交给外部工具**：调用 `export_editing_plan`（默认 `emit_otio: true`，零渲染、不覆盖 `mergedFile`）。
- **需要工作台直接出成片 MP4，并顺带留存可交接工程**：调用 `assemble_episode` 并传 `emit_editing_plan: true`（如需同时生成 `.otio`，传 `emit_otio: true`）。
- **需要回导外部修订后的时间线**：调用 `assemble_episode` 并传 `editing_plan`（仅支持 `zane.editing_plan/v1` 中同一集已登记分段的 `clips` 与 `captions`）。
