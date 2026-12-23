# `previs_video` 基础场景设计方案（3D 白模/双色灰模预演）

- **状态**：Draft（设计定稿，暂未改动业务代码）
- **日期**：2026-12-23
- **适用范围**：`zane aigc` 后端引擎（`core.blender`）、模板脚本（`backend/engine/blender_templates/`）与基础场景包（`scene-packages/previs_video/`）

## 1. 背景与定位

在 3D 漫剧与短剧制作中，约 70%–80% 的常规镜头通过「角色四视图 + 分镜图 + MiniMax-H3 Native Pika 6-step」即可稳定出片；但在复杂调度场景（多人走位、一镜到底、大范围环绕运镜、多机位正反打切镜防跳轴、打戏走位）下，纯文本提示词存在维度错配，容易导致运镜漂移、跳轴或多次抽卡。

本方案将 3D 预演（Previsualization，简称 Previs）设计为平台内**独立、可选的基础场景 `previs_video`**：

- **解耦主流程**：不强制侵入 `drama_studio` 与 `story_video` 主链路；需要高难度运镜或调度控制时，上层编排场景再通过 `core.scene` 按需调用。
- **Agent-first 与确定性优先**：不采用「LLM 从零生成任意 `bpy` 代码」的脆弱方案，而是通过**严格 JSON Schema + 固定参数化模板脚本**驱动无头 Blender（Workbench 引擎），保证坐标稳定、不拍空、秒级出片。
- **双色人偶 + 灰模空间**：默认输出双色/多色纯色人偶（区分主角/对手/配角）+ 灰色简化几何场景 + 轮廓线（Cavity）与地面阴影，便于下游 MiniMax-H3 `ref2va` 准确识别人物身份、空间遮挡与镜头轨迹。
- **不抢占推理显存**：Workbench 渲染极轻，走 CPU 调度池（`gpu_mode = "none"`），不与 `core.tela` / `core.music` 争抢单卡 `exclusive` 显存锁。

### 非目标（v1 不做）

- 不支持自由 3D 建模、自定义材质贴图或 Cycles/EEVEE 写实渲染。
- 不在本阶段直接修改 `drama_studio` 主流程或强绑定 `core.tela` 的 `ref2va` 参数（见第 6 节前置验证项）。
- 不内置重型商业 3D 资产包；v1 使用纯程序化关节人偶，预留 `assetsDir` 钩子在 v2 挂载 `.blend` / Mixamo 骨架动作。

---

## 2. 总体架构与数据流

```text
Agent / Admin UI / drama_studio (可选调用)
        │  MCP: render_previs_video(spec)
        ▼
scene-packages/previs_video (index.mjs)
  ├── 业务前置校验（镜头时间轴连续性、角色引用完整性）
  └── framework.scenes.run(sceneId="previs_video_render")
        │
        ▼
backend/engine/providers/blender.py (capability_id = "core.blender")
  ├── settings_repo.get("blender") + preflight 检查
  ├── 静默启动无头 Blender（CREATE_NO_WINDOW, --background --factory-startup）
  ├── 执行 backend/engine/blender_templates/render_previs.py
  ├── 校验 MP4 有效性 + 复用 ffmpeg 生成 1fps contact_sheet.png
  └── 归档产物至 artifacts/<run_id>/blender/<slot>/
        │
        ▼
返回产物：
  1. previs.mp4           → 供审片或下游 Tela ref2va 作为运动/运镜参考视频
  2. contact_sheet.png    → 供 Agent 视觉自检（构图/出画/切镜节奏）
  3. keyframes/*.png      → 各镜头首帧
  4. referenceMapping     → 自动拼接的下游 Ref2VA 角色映射与防串味提示词
```

---

## 3. `core.blender` 后端 Provider 接口契约

新增模块 `backend/engine/providers/blender.py`，在 `backend/engine/providers/core.py` 的 `build_default_provider_registry()` 中注册 `BlenderProvider`。

### 3.1 基础属性与系统设置

- **`capability_id`**：`"core.blender"`
- **`gpu_mode`**：`"none"`
- **`external_receipt_required`**：`False`
- **系统设置（`settings_repo.get("blender")`）**：

```json
{
  "enabled": true,
  "executablePath": "D:\\soft\\Blender\\blender.exe",
  "templateDir": "backend/engine/blender_templates",
  "assetsDir": "D:\\soft\\blender_assets",
  "timeoutSeconds": 90,
  "maxDurationSeconds": 15,
  "maxFps": 30
}
```

### 3.2 `ProviderContext` 契约

- **Step `config`（场景编排配置）**：
  - `renderEngine`：`str`，固定 `"WORKBENCH"`（其他值在 `validate_config` 阶段拒绝）
  - `generateContactSheet`：`bool`，默认 `true`
  - `timeoutSeconds`：`int`，可选覆盖值，范围 `10..180`
- **Step `inputs`（运行时入参）**：
  - `spec`：`dict`，必填，符合第 4.2 节 JSON Schema
  - `slot`：`str`，可选；省略时按规范化 `spec` 的 SHA-256 前 16 位生成，便于归档定位与幂等复查
- **归档目录结构**（`artifacts_root / ctx.run_id / "blender" / slot`）：

```text
artifacts/<run_id>/blender/<slot>/
├── spec.json            # 补齐默认值并校验后的最终规格
├── previs.mp4           # H.264 (yuv420p, crf 18), 默认 24fps, 768x1344
├── contact_sheet.png    # 1fps 网格拼图（带时间戳标注）
├── keyframes/
│   ├── shot_01.png      # 每个镜头起点的首帧 PNG
│   └── shot_02.png
└── meta.json            # 渲染耗时、Blender版本、分辨率、shotsSummary、referenceMapping
```

- **`ProviderOutcome.outputs` 输出端口**：
  - `video`（`video_list`）：`[artifact_url("previs.mp4")]`
  - `contactSheet`（`image_list`）：`[artifact_url("contact_sheet.png")]`
  - `keyframes`（`image_list`）：`[artifact_url("keyframes/shot_01.png"), ...]`
  - `referenceMapping`（`text`）：面向下游 Ref2VA 的角色与材质约束提示词
  - `meta`（`json`）：`{ durationSec, fps, width, height, shotCount, renderMs, blenderVersion, shotsSummary }`

### 3.3 Preflight、安全与错误码规范

| 错误码 | HTTP 状态 | 触发条件 |
| --- | --- | --- |
| `BLENDER_NOT_CONFIGURED` | 409 / 503 | 设置仓库未装配、`executablePath` 为空或可执行文件不存在 |
| `BLENDER_DISABLED` | 409 | `blender.enabled` 为 `false` |
| `BLENDER_INVALID_CONFIG` | 400 | 非法 `renderEngine` 或越界 `timeoutSeconds` |
| `BLENDER_INVALID_SPEC` | 400 | `spec` 缺必填字段、时长超过 `maxDurationSeconds`、镜头时间轴不合法或引用未知 `actorId` |
| `BLENDER_RENDER_TIMEOUT` | 504 | 子进程超时；强制终止整个进程树，防止 Windows 残留僵尸 `blender.exe` |
| `BLENDER_PROCESS_FAILED` | 502 | Blender 返回非零退出码，或输出文件未通过 MP4 `ftyp` 魔数校验 |

**Windows 执行约束**：
- 启动参数固定包含 `--background --factory-startup --python-exit-code 1`，屏蔽用户本机 Blender 插件干扰。
- 子进程创建时附加 `subprocess.CREATE_NO_WINDOW`，保证后台服务静默运行。
- 严格校验 `spec` 内容，不接受外部传入任意 Python 代码或自定义脚本路径。

---

## 4. `scene-packages/previs_video` 场景包契约

目录结构对齐 `scene-packages/ai_image/`：

```text
scene-packages/previs_video/
├── package.json
└── index.mjs
```

### 4.1 `package.json` 定义

```json
{
  "zaneScenePackage": {
    "title": "白模预演",
    "version": "1.0.0",
    "summary": "按结构化镜头与走位 JSON，秒级生成 3D 双色灰模预演视频与自检图",
    "description": "输入空间预设、双色角色走位与多机位轨迹 JSON，调用本地 Blender Workbench 生成 3D 预演视频、关键帧拼图及下游 Ref2VA 映射提示词。",
    "executor": {
      "sceneId": "previs_video_render",
      "versionId": "pub-previs-video-v1"
    },
    "inputs": [
      {
        "key": "spec",
        "type": "json",
        "label": "预演规格 (JSON)",
        "required": true
      }
    ],
    "entry": "index.mjs",
    "pricing": {
      "version": 1,
      "base": 0,
      "items": {
        "render": {
          "unit": "per_call",
          "credits": 0
        }
      }
    },
    "mcp": {
      "enabled": true,
      "toolName": "render_previs_video",
      "description": "根据结构化场景、双色角色走位与机位轨迹 JSON，通过本地 Blender Workbench 生成 3D 白模预演视频、关键帧拼图及 Ref2VA 角色映射说明。"
    }
  }
}
```

### 4.2 `spec` 输入 JSON Schema

**坐标系与比例约定**：
- 右手坐标系，单位为米（`m`）：`X` 为右、`Y` 为前（景深）、`Z` 为上，地面为 `Z = 0`。
- 角色默认身高 `1.72m`；`startPos` / `endPos` 支持 `[x, y]`（自动补 `z = 0`）或 `[x, y, z]`。
- 分辨率映射默认对齐 Tela `0.98MP` 规范：`9:16 → 768×1344`、`16:9 → 1344×768`、`1:1 → 960×960`。

```json
{
  "type": "object",
  "required": ["durationSec", "environment", "actors", "shots"],
  "additionalProperties": false,
  "properties": {
    "aspectRatio": {
      "type": "string",
      "enum": ["9:16", "16:9", "1:1"],
      "default": "9:16"
    },
    "durationSec": { "type": "number", "minimum": 2, "maximum": 15 },
    "fps": { "type": "integer", "enum": [16, 24, 30], "default": 24 },
    "environment": {
      "type": "object",
      "required": ["preset"],
      "additionalProperties": false,
      "properties": {
        "preset": {
          "type": "string",
          "enum": ["open_ground", "corridor", "street", "room", "bridge", "stairs"]
        },
        "props": {
          "type": "array",
          "maxItems": 8,
          "items": {
            "type": "object",
            "required": ["type", "pos"],
            "additionalProperties": false,
            "properties": {
              "type": { "type": "string", "enum": ["box", "pillar", "table", "wall", "car"] },
              "pos": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
              "size": { "type": "array", "items": { "type": "number" }, "minItems": 3, "maxItems": 3 },
              "yawDeg": { "type": "number", "default": 0 }
            }
          }
        }
      }
    },
    "actors": {
      "type": "array",
      "minItems": 1,
      "maxItems": 4,
      "items": {
        "type": "object",
        "required": ["id", "label", "color", "startPos"],
        "additionalProperties": false,
        "properties": {
          "id": { "type": "string", "pattern": "^[a-zA-Z0-9_]+$" },
          "label": { "type": "string", "minLength": 1, "maxLength": 40 },
          "color": { "type": "string", "enum": ["white", "blue", "orange", "green"] },
          "heightM": { "type": "number", "minimum": 1.0, "maximum": 2.3, "default": 1.72 },
          "startPos": { "type": "array", "items": { "type": "number" }, "minItems": 2, "maxItems": 3 },
          "endPos": { "type": "array", "items": { "type": "number" }, "minItems": 2, "maxItems": 3 },
          "facingDeg": { "type": "number", "default": 0 },
          "action": {
            "type": "string",
            "enum": ["idle", "walk", "run", "turn", "confront", "slash", "sit", "kneel"],
            "default": "idle"
          },
          "actionStartSec": { "type": "number", "minimum": 0, "default": 0 }
        }
      }
    },
    "shots": {
      "type": "array",
      "minItems": 1,
      "maxItems": 4,
      "items": {
        "type": "object",
        "required": ["startSec", "endSec", "framing", "cameraMove", "targetActorId"],
        "additionalProperties": false,
        "properties": {
          "startSec": { "type": "number", "minimum": 0 },
          "endSec": { "type": "number", "exclusiveMinimum": 0 },
          "framing": {
            "type": "string",
            "enum": ["wide", "medium", "close_up", "ots", "low_angle", "high_angle"]
          },
          "cameraMove": {
            "type": "string",
            "enum": ["static", "dolly_in", "dolly_out", "orbit_left", "orbit_right", "pan", "track"]
          },
          "targetActorId": { "type": "string" },
          "secondaryActorId": { "type": "string" },
          "angleDeg": { "type": "number", "default": 0 },
          "lensMm": { "type": "number", "minimum": 18, "maximum": 135, "default": 35 }
        }
      }
    }
  }
}
```

### 4.3 `index.mjs` 前置校验与输出结构

`index.mjs` 在调用 `framework.scenes.run` 前校验：
1. `actors[].id` 唯一；同屏角色颜色建议不重复（若重复在日志中提示）。
2. `shots` 按 `startSec` 升序排列，首镜从 `0` 开始、末镜结束于 `durationSec`，且相邻镜头无重叠、无空洞。
3. 每个 `shot` 的 `targetActorId`（以及 `ots` 模式下的 `secondaryActorId`）均存在于 `actors` 中。

**标准返回输出**：

```json
{
  "outputs": {
    "videoUrl": "/api/artifacts/.../previs.mp4",
    "contactSheetUrl": "/api/artifacts/.../contact_sheet.png",
    "keyframeUrls": [
      "/api/artifacts/.../keyframes/shot_01.png",
      "/api/artifacts/.../keyframes/shot_02.png"
    ],
    "referenceMapping": "参考视频为3D双色灰模预演：白色人偶对应「主角-林玄」，蓝色人偶对应「对手-黑衣刺客」，灰色几何体为走廊空间。仅继承参考视频的运镜轨迹、景别切换时机与角色走位动作，严禁继承白模/灰模塑料材质与纯色外观。",
    "shotsSummary": [
      { "index": 1, "rangeSec": [0, 3.0], "framing": "wide", "move": "dolly_in" },
      { "index": 2, "rangeSec": [3.0, 6.0], "framing": "ots", "move": "orbit_right" }
    ],
    "sceneRunId": "...",
    "packageRunId": "..."
  }
}
```

### 4.4 示例输入（6 秒走廊双人对峙 + 过肩切镜）

```json
{
  "aspectRatio": "9:16",
  "durationSec": 6,
  "fps": 24,
  "environment": {
    "preset": "corridor",
    "props": [
      { "type": "pillar", "pos": [-1.8, 2.0, 0], "size": [0.5, 0.5, 3.2], "yawDeg": 0 },
      { "type": "pillar", "pos": [1.8, 2.0, 0], "size": [0.5, 0.5, 3.2], "yawDeg": 0 }
    ]
  },
  "actors": [
    {
      "id": "hero",
      "label": "主角-林玄",
      "color": "white",
      "startPos": [0, -2.5],
      "endPos": [0, -1.0],
      "facingDeg": 0,
      "action": "walk"
    },
    {
      "id": "rival",
      "label": "对手-黑衣刺客",
      "color": "blue",
      "startPos": [0, 2.5],
      "endPos": [0, 1.5],
      "facingDeg": 180,
      "action": "confront"
    }
  ],
  "shots": [
    {
      "startSec": 0,
      "endSec": 3.0,
      "framing": "wide",
      "cameraMove": "dolly_in",
      "targetActorId": "hero",
      "angleDeg": 20,
      "lensMm": 35
    },
    {
      "startSec": 3.0,
      "endSec": 6.0,
      "framing": "ots",
      "cameraMove": "orbit_right",
      "targetActorId": "rival",
      "secondaryActorId": "hero",
      "lensMm": 50
    }
  ]
}
```

---

## 5. 第一版 Blender Python 模板脚本结构

模板目录位于 `backend/engine/blender_templates/`，**零第三方 Python 依赖**（仅使用 Blender 内置 `bpy`、`mathutils`、`math`、`json`、`argparse`、`pathlib`）：

```text
backend/engine/blender_templates/
├── render_previs.py     # CLI 入口：解析 --spec/--out-dir，编排场景构建与 MP4/首帧导出
├── presets.py           # 分辨率表、角色色板、景别距离表、Workbench 渲染与 H.264 编码参数
├── environments.py      # 6 套参数化灰模空间 + 地面 1m 透视网格 + 通用 props 放置
├── actors.py            # 程序化关节人偶（含朝向标识）+ 8 种基础动作驱动 + v2 骨架扩展点
├── camera_rig.py        # 多机位生成、TRACK_TO 防拍空约束、OTS 防跳轴定位、Marker 硬切
└── mapping.py           # 输出 meta.json 与 referenceMapping 文本
```

### 5.1 CLI 调用协议

```bash
blender --background --factory-startup --python-exit-code 1 \
  --python backend/engine/blender_templates/render_previs.py -- \
  --spec "<slot_dir>/spec.json" \
  --out-dir "<slot_dir>"
```

### 5.2 核心实现规范

1. **Workbench 视觉可读性（`presets.py`）**：
   - `scene.render.engine = 'BLENDER_WORKBENCH'`
   - `shading.light = 'STUDIO'`、`shading.color_type = 'OBJECT'`（通过 `obj.color` 直接为双色人偶和灰模着色，避免构建复杂节点树）
   - 开启 `shading.show_cavity = True`、`shading.cavity_type = 'BOTH'` 和 `shading.show_shadows = True`，强化立体轮廓线与地面投影，确保 AI 视频模型清晰识别四肢遮挡与景深。
   - 视频导出使用 `FFMPEG` 容器 `MPEG4` + `H264` + `yuv420p`（`CRF 18`），无音轨。
2. **程序化关节人偶（`actors.py`）**：
   - 层级结构：`Root → Pelvis → Torso → Neck/Head (+ FaceIndicator) / L_Arm / R_Arm / L_Leg / R_Leg`。
   - 头部增加正面朝向指示块（鼻梁/护目镜条），保证从任何角度都能一眼分辨人物正反面。
   - 动作通过周期性关节欧拉角关键帧与根节点位移插值驱动；预留 `assetsDir` 检测，v2 可按 `action` 名称加载外部 `.blend` 骨架动作而不改动上层 Schema。
3. **防拍空与多机位硬切（`camera_rig.py`）**：
   - 每个 `shot` 创建独立 `Camera` 与 `TargetEmpty`（默认锚定目标角色胸/眼部 `Z = heightM * 0.84`），相机挂 `TRACK_TO` 约束锁定目标。
   - `ots`（过肩镜头）依据 `targetActor` 与 `secondaryActor` 的方向向量，将机位放置在 `secondaryActor` 肩后侧偏移约 `0.6m` 处，避免 180° 跳轴。
   - 使用 `scene.timeline_markers.new(f"shot_{idx}", frame=start_frame)` 并绑定 `marker.camera = cam` 完成单次渲染内的多机位无缝硬切。
4. **自检产物（`render_previs.py` + `BlenderProvider`）**：
   - `render_previs.py` 在渲染主视频前/后，跳转至每个 `shot` 的 `start_frame` 输出 PNG 到 `keyframes/shot_XX.png`。
   - `BlenderProvider` 在进程结束后，复用系统内已有 `ffmpeg` 从 `previs.mp4` 抽 `1fps` 拼出 `contact_sheet.png`，避免依赖 Blender 内部图像处理库。

---

## 6. 前置验证与分阶段实施计划

1. **Phase 0（前置效果验证，低成本止损）**
   - 先落 `backend/engine/blender_templates/` 最小可运行脚本，本地 CLI 导出 1–2 段 6 秒双色灰模 MP4（单镜环绕 + 双人过肩切镜）。
   - 直接用当前 `sfumato-ai/tela`（`ref2va` + `pika_h3_flex` 6-step）配合角色参考图实测，验证两项指标：**运镜/切镜跟随度**、**是否串入白模塑料质感**。
   - 若实测发现 `tela serve` 侧需补齐视频参考字段，同步评估 `TELA_VERIFIED_SERVE_MEDIA["ref2va"]` 的扩展范围。
2. **Step 1（底座能力上线）**
   - 实现 `backend/engine/providers/blender.py`、`settings` 中的 `blender` 配置项与 preflight 检查，并在 `build_default_provider_registry()` 注册 `core.blender`。
   - 补充单元测试（参数校验、超时强杀、MP4 校验、产物归档）。
3. **Step 2（基础场景包上线）**
   - 创建执行场景 `previs_video_render` 与场景包 `scene-packages/previs_video/`，开放 MCP 工具 `render_previs_video`。
4. **Step 3（按需接入上层管线与动作库升级）**
   - 在 `drama_studio` 的 `produce_segment` 中增加可选的 `motion_reference_video` 槽位（兼容 `previs_video` 输出与外部参考视频）。
   - 视实际高频动作需求，在 `assetsDir` 挂载 Mixamo/动捕 `.blend` 骨架动作库替换程序化人偶。
