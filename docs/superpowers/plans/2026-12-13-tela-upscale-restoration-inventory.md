# Tela 超分（RelayVSR x2）现状盘点与恢复实施清单

> 盘点日期：2026-12-13
> 基线：本地 `main` @ `92d20b5`
> 范围：视频后处理 / RIFE 补帧 + Tela RelayVSR x2 超分（旧称 `video_postprocess` v2）
> 性质：只读盘点 + 实施草案，**未改任何生产代码、未部署、未在真机验证**

---

## 0. 一句话结论

**当前 main 上这条能力"只剩半条腿"：RIFE runner 完好，但超分宿主实现随 `server/` 一起被删，前端零残留，新后端零实现，文档却仍在宣称三个不存在的工具。**

- 生产环境此刻**用不了**超分。
- 新旧两条 RelayVSR 路径**都从未在真机成功跑过一次**；旧 v1 有两次 Windows BugCheck（蓝屏）记录，根因至今未查（`!analyze -v` 从未执行）。
- 恢复的重点不是重写 RIFE（它是好的），而是**先把硬件风险摸清**，再补"超分宿主 + 设置接口 + config 级 GPU 池 + 前端 + 真机验证"。

---

## 1. 历史实现：被删除前的样子

旧实现全部在 `server/` 目录，随 `f70cb0e`（2026-12-12，Node server 下线）整体删除。可用 `git show f70cb0e^:server/...` 读取。

| 文件 | 行数 | 角色 |
|---|---|---|
| `server/services/videoPostprocService.ts` | 418 | 编排核心：设置/readiness/执行/校验/归档 |
| `server/execution/relayVsrUpscaler.ts` | 116 | 超分阶段：serve 优先 + CLI 兜底 + ffmpeg 归一化 |
| `server/execution/telaServe.ts` | 813 | 常驻 `tela serve` 进程管理 + standalone 超分 HTTP |
| `server/execution/telaGpuQueue.ts` | 39 | GPU 独占/共享读写锁 |
| `server/execution/videoPostprocProcess.ts` | 147 | Python runner 子进程封装 + ffprobe |
| `server/execution/telaProcess.ts` | 45 | one-shot `tela` CLI 封装 |
| `server/domain/videoPostprocContracts.ts` | 144 | zod 契约 + `VIDEO_POSTPROC_CONTRACT` |
| `server/domain/videoPostprocResolution.ts` | 68 | RelayVSR 目标尺寸几何 |
| `server/api/videoPostprocRoutes.ts` | 36 | 三个 admin HTTP 路由 |
| `server/capabilities/packages/codeStep.ts` | 21 | `core.code` 暴露 `videoPostprocess` 配置项 |

### 1.1 关键设计：超分不在 Python 里

- Python runner 只产出 `interpolated.mp4`（RIFE 补帧），回执严格限定为 `{ok:true, interpolated:"interpolated.mp4"}`。
- TypeScript `VideoPostprocService` 拥有第二阶段（RelayVSR），校验 RIFE 产物后喂给 upscaler，再二次校验、归档两个视频。
- 依据：`docs/superpowers/specs/2026-12-11-relayvsr-upscale-design.md:71-80`、`videoPostprocService.ts:306-332`。

### 1.2 Tela Serve 超分接口（旧实现）

```
serve --models <modelsPath> --device <n> --allow-local-paths --allow-legacy-render
      --listen 127.0.0.1:<ephemeral-port> --preview off
```
- `POST {base}/v1/videos` body `{refs:[absPath], options:["upscaler=relayvsr:x2"]}` → 202
- 轮询 `GET /v1/videos/{id}`，完成 `GET …/content` 流式落盘（校验 MP4 `ftyp`），`DELETE` 清理
- `POST /free` 释放显存；`TELA_SERVE_UNSUPPORTED` 正则命中时回退 CLI
- CLI 兜底：`tela render --models <path> --device <n> --input <ref> --upscaler relayvsr:x2 --output <raw>`
- 依据：`server/execution/telaServe.ts:152-161, 374-377, 581-631, 759-769`、`relayVsrUpscaler.ts:69-75`

### 1.3 完整调用链（旧）

```
core.code 步骤
└─ codeSandbox.executeCodeStep(..., runtime.videoPostprocess)
   └─ gpuQueue.exclusive(() => telaServe.freeIfIdle() → videoPostprocService.execute())
      ├─ v1 计划 → 409 VIDEO_POSTPROC_VALIDATION_BLOCKED（永久）
      ├─ inspect() 全量 readiness（缺一即中止）
      ├─ python scripts/video_postproc_runner.py → interpolated.mp4
      ├─ validateOutput(interpolated, 源尺寸)
      ├─ upscaler.upscale() → serve POST /v1/videos 或 CLI render
      ├─ validateOutput(upscaled, 目标尺寸)
      └─ link 归档 interpolated + upscaled 两个 video_list
```

---

## 2. 当前残留（main @ 92d20b5）

### 2.1 `scripts/video_postproc_runner.py` —— 完好但完全孤儿化

- 337 行，`git diff f70cb0e HEAD` 为空（躲过下线，一字未改）。
- 协议：`stdin` ≤16 KiB 单个 JSON，白名单恰好 9 字段；`stdout` 单个 JSON 回执；诊断走 stderr。
- 实际只做 RIFE：`rife.train_log.RIFE_HDv3`，8 帧分块 `inference_batch`，`libx264 crf=14 preset=slow`。
- **零行超分代码**，docstring 明说 "delegates the upscale stage to the TypeScript service" —— 而这个 service 已经不存在。
- **无任何调用方**：`package.json`、`scripts/*.mjs`、`backend/` 均无引用。

### 2.2 `scripts/test_video_postproc_runner.py` —— 已删除

- 删于 `6493a8a`（2026-12-12 15:45），322 行。
- 覆盖：帧数取整、真实 RIFE 权重加载/进 flownet、回执 RIFE-only、音轨保留、未知字段拒绝、截断产物有界报错、进程协议单 JSON。
- 后果：`bun run test:python`（`unittest discover -s scripts -p test_*.py`）现已完全不覆盖 runner。

### 2.3 前端 —— 零残留

- `src/`、`frontend/` 搜 `video_postprocess|videoPostproc|relayvsr|rife|upscale|postproc` → **0 命中**。
- `src/lib/api.ts` 有 `telaSettingsRoute` / `qwenTtsSettingsRoute`，无 video-postproc 路由。
- `src/components/` 有 `TelaConfig.tsx` / `QwenTtsConfig.tsx`，无 `VideoPostprocConfig.tsx`。
- 额外：`src/components/CapabilityConfigEditor.tsx:62` 依赖 `definition.config`，而新后端 `list_capabilities` 的 `config` 恒为 `[]` —— 即使补了 API，配置项也无渲染入口。

### 2.4 新后端 —— 零实现

- `build_default_provider_registry()`（`core.py:1903-1925`）注册 7 个 provider，**没有超分**。
- `TelaProvider`（`core.py:1421+`）只做 H3 生图/生视频的 one-shot CLI（`render --models …`），**无 serve、无 upscale**。
- `CodeWorkerProvider`（`core.py:1805-1900`）只做 `js_worker.invoke("eval_code")`，**无 videoPostprocess 分支**。
- `CORE_CAPABILITY_IDS`（`contracts.py:14-22`）硬编码 7 个 ID。
- `grep videoPostprocess backend/` → **0 命中**。

### 2.5 文档 —— 三份文件三种口径（当前是自相矛盾状态）

- **手册仍宣称工具存在**：`backend/contracts/guide/foundation.md:833-841` 列 `get_video_postproc_settings` / `update_video_postproc_settings` / `check_video_postproc_readiness`；`operator.md:66-70` 整节；生成物 `docs/ai-foundation.md:835`、`docs/ai-operator.md:20,66-70,444,463` 同步复述。
- **工具目录说没有**：`docs/ai-tools.md` / `docs/ai-openapi.json` 中 `video_postproc` 命中为 0（由 `backend/contracts/ai_docs.py:81` 从活 registry 生成）。
- **没有守卫**：`ai_docs.py` 不做交叉校验，`test_backend_ai_docs_contract.py` 也没覆盖这个矛盾。
- **runner 指南描述的是删除前状态**：`docs/guides/video-postproc-runner.md`「隔离回归」节仍在讲已被删掉的 Python 测试。
- **样例场景跑不起来**：`examples/scenes/video-postproc-seedvr2.json` 完整声明 v2，但当前无实现。

---

## 3. 架构决策点（动手前必须先定）

### 决策 A：保持 `core.code` 宿主操作 vs 升为独立 `core.video_postprocess` 能力

| | (A) 保持 core.code 宿主操作（推荐） | (B) 独立能力 |
|---|---|---|
| 已发布场景 | 零迁移，`examples/scenes/video-postproc-seedvr2.json` 直接可用 | 需迁移场景 JSON |
| 改动面 | `core.code` provider + executor + settings + 前端 | 还要改 `CORE_CAPABILITY_IDS`、能力目录、前端 picker、AI 契约、MCP 目录 |
| 风险 | 🔴 需给 executor 加 config 级 GPU 池判定 | 🟡 AI 契约计数断言（历史"188 操作/92 MCP"） |

**推荐 (A)**，理由：旧设计本来就是宿主操作，改动面小得多。

### 决策 B：GPU 池判定（最高风险项，两个决策共用）

- 当前 `executor.py:331-336` 只看 `provider.gpu_mode`，`core.code` 是 `"none"` → 走 `acquire_general()`（并发 8）。
- 若不补 config 级判定，多个 8 GiB 级 RelayVSR 推理会并发上 GPU，**直接复现蓝屏场景**（5070 Ti 16 GB）。
- 必须照旧 `server/domain/runPool.ts:29` 语义移植：`core.code` 且 `capabilityConfig.videoPostprocess` 合法 → 计入 GPU 独占池。

### 决策 C：serve 优先 vs 只做 CLI

- 推荐**第一版只做 CLI**：复用 `TelaProvider._default_runner`（`core.py:1442-1489`），零新增进程管理。
- serve 是最大单项工作量（旧 813 行里约 300 行），且跨运行常驻进程是新的故障面（孤儿进程、端口泄漏、marker 残留）。CLI 冷启动慢（约 10–12s）但安全。

---

## 4. 依赖与前置条件

### 4.1 RelayVSR x2 权重（需逐一 stat 确认存在）

| 类别 | 候选文件名（任一即可） | 搜索目录 |
|---|---|---|
| DiT | `relayvsr_x2_lightx2v_int8_convrot.safetensors` / `_bf16` / `_fp16` | `<modelsPath>/diffusion_models/` 或 `upscale_models/` |
| Flash VAE | `relayvsr_flash_vae_x2_fp32.safetensors` / `_bf16` / `_fp16` | `<modelsPath>/vae/` 或模型根目录 |

> `docs/superpowers/plans/2026-12-11-relayvsr-upscale-plan.md:342` 原文："RelayVSR weights were not present in the inspected local model root at design time" —— **权重可能压根没下载**。

### 4.2 其他必需

- Tela CLI **≥ 0.5.19**（`MIN_RELAY_VSR_VERSION = [0,5,19]`）
- `serveEnabled` / `serveIdleFreeSeconds`（serve 路径才需要）、`--allow-local-paths`
- Python 解释器 + RIFE（`rifeRoot` 含独立 rife 包 + `rifeModelPath` 权重）
- ffprobe + **同目录 ffmpeg**
- 磁盘：输入 ≤4 GiB、单输出 ≤8 GiB
- 🔴 系统「工作流超时」默认 10 分钟会先于 runner 的 3600s 终止长片

### 4.3 readiness 检查项（旧 `inspect()` 全清单）

布尔合取：`enabled && configured && pythonExists && runnerExists && ffprobeExists && rifeFilesExist && relayVsr.{ditFound, vaeFound, executableExists, versionSupported}`。

⚠️ 新后端 `check_tela()`（`system_service.py:329-347`）**只查文件存在性，`version: None`，不跑 `tela --version`** → 无法判定 0.5.19。必须补 `--version` 探测（10s 超时，只放在 check，不放 read/list）。

### 4.4 蓝屏事件（未解决）

`docs/archive/video-postproc-incident-2026-12-06.md`：
- 2026-12-06 两次 Windows BugCheck：`0x00020001`、`0x0000005c`，伴随 `Kernel-Power 41` + WHEA 硬件事件。
- 当时用的是**非量化原生权重** `wan_x2.safetensors` / `flash_x2.safetensors`，与现在计划的 lightx2v **不是同一份**，不能用"权重不同"论证安全。
- RIFE 独立通过、峰值显存约 771 MiB，明确排除 RIFE 和 core.code。
- **根因未定**：需对 minidump 跑 `!analyze -v`，至今未做。
- 新 Tela 0.5.19 C++/CUDA 路径与蓝屏的 Python/ComfyUI custom-node 路径不同，**但不解除 v1 阻断**，且同样从未真机验证。

---

## 5. 实施步骤草案（顺序不可交换）

> 最大风险不是代码量，而是**这条路径从未在真机成功跑过**。所以硬件取证排在代码前面。

### 阶段 0：决策与前置（不改代码）

1. **定架构路线**：推荐 (A) `core.code` 宿主操作。
2. **做硬件取证**：对两份 minidump 跑 `!analyze -v`；检查 621.40 驱动、12VHPWR 供电、PCIe、电源余量。🔴 跳过 = 把已发生的 BugCheck 当作已解决。
3. **确认权重存在**：按 §4.1 六个文件名 × 四个目录逐个 `stat`。🟡 缺权重时 readiness 必须明确 fail。
4. **（可选）先只恢复 RIFE 补帧**，把两阶段拆成独立开关，降低一次性风险面。🟢 RIFE 有实测证据（24→30 fps、771 MiB、音画差 ~0.7ms）。

### 阶段 1：契约与设置接口（纯 Python，零 GPU 风险）

5. **新增 video-postproc 设置**：`models.py` 加 `VideoPostprocUpdateRequest`（7 字段，`extra="forbid"`）；新建 `video_postproc_service.py`（照 `service.py:83-120` Qwen 模式，key `video-postproc`，format `zane-studio.video-postproc/v2`）；`system_routes.py` 加三个 operation。🟡 **不要复制 Tela 的 executablePath/modelsPath/device 进 postproc 设置**（旧契约明确排除，避免两处漂移）。
6. **补 `tela --version` 探测**：新增 10s 超时的版本调用，复用旧正则（匹配 `0.5.19+`）。🔴 会启动 Tela 进程，只在 check 里做。
7. **补 readiness 的 DiT/VAE 双目录检查**：照抄 `videoPostprocService.ts:214-228`。

### 阶段 2：执行面（GPU 风险开始出现）

8. **在 core.code provider 实现 `videoPostprocess` 宿主操作**：校验 `{type:"video_postprocess",version:2}`；v1 直接 409 block（**不放开**）；plan 拒绝任何路径/URL/可执行/模型字段；端口校验 video 输入 + plan/interpolated/upscaled 输出。
9. **给 executor 加 config 级 GPU 池判定**。🔴🔴 最高风险：漏掉 = 并发 8 路 8 GiB 推理上 GPU，直接复现蓝屏。
10. **实现 RIFE 阶段**：spawn runner，env 白名单**必须含** `CUDA_PATH/CUDA_HOME/NVIDIA_VISIBLE_DEVICES/LD_LIBRARY_PATH`（旧 TS 专门加了这四个）；`cwd=workDirectory`；stdin 单 JSON 一次性写入；回执严格校验。
11. **实现超分阶段：先只做 CLI**：`tela render --upscaler relayvsr:x2`，复用 `TelaProvider._default_runner`。🟡 `--upscaler relayvsr:x2` 是固定值，绝不可从 config 读取。
12. **尺寸归一化 + 双次校验 + 归档**：移植 ffmpeg `scale` CRF14/slow（先剥音轨再 copy 回）；两阶段帧数/时长期望相同但尺寸期望不同；link 失败要回滚。
13. **（可选，第二版）Tela serve standalone 超分**：临时端口 + spawn + `/health` + `/v1/videos` + 轮询 + 流式落盘 + `/free` 挂 `_on_before_exclusive` + marker 文件防重入。🔴 跨运行常驻是新故障面；🔴 非 auto 的 VRAM budget 固定 512MiB 上限会让超分直接失败。

### 阶段 3：前端与文档

14. **前端能力声明**：`backend/domains/ops/routes.py:346-367` 的 `"config": []` 要能为 `core.code` 返回 `videoPostprocess` 字段，否则 `CapabilityConfigEditor.tsx:62` 不渲染。改后 `bun run docs:ai` 重生成契约。
15. **前端配置页**：新增 `src/lib/contracts/videoPostproc.ts`（照 `qwenTts.ts`）、`api.ts` 三个函数、`VideoPostprocConfig.tsx`（照 `QwenTtsConfig.tsx`），挂到 `Connections.tsx:125` 后。
16. **修文档矛盾（当前就必须做）**：`backend/contracts/guide/foundation.md:833-841`、`operator.md:66-70`、`docs/guides/video-postproc-runner.md`「隔离回归」节；重生成 `docs/ai-*.md`。🔴 建议顺手加守卫：断言手册里每个 op_id 都在活 registry 里，防止再次飘移。
17. **恢复测试**：`git show 6493a8a^:scripts/test_video_postproc_runner.py > scripts/test_video_postproc_runner.py`；加 provider 测试（v1 blocked、未知字段、缺权重 fail、双次 validate）。

### 阶段 4：真机验证（顺序不可交换）

18. **空载 GPU 下跑单帧/极短低分辨率样片**，监控功耗、温度、WHEA。🔴 唯一能证明新路径安全的一步。
19. **短合成片全链路**（64×96 → 逐步放大），校验尺寸/帧数/FPS/音轨/时长。
20. **真实音频样片音轨回封装验证**。
21. **显存/稳定性长片压测**（1080p 短边分段）。🔴 蓝屏最可能复现的场景。
22. **发布场景样例 / 迁移已发布场景** —— 最后一步，需单独业务授权。

---

## 6. 缺口清单速查

| 项 | 状态 |
|---|---|
| 新后端 `videoPostprocess` 宿主操作 | **完全不存在** |
| 新后端 Tela serve 等价物 | **完全不存在** |
| `check_tela` 的 `--version` 探测 | **不存在**（`version: None`） |
| `list_capabilities` 的 config 元数据 | **恒为空数组** |
| 前端 postproc 契约/api/组件 | **全部不存在** |
| runner 调用方 | **零** |
| runner 测试 | **已删除**，test:python 不覆盖 |
| 手册 vs 工具目录一致性守卫 | **不存在**，3 个 op_id 悬空 |
| 真实 GPU 验证 | **从未发生**（新旧两条路径都是） |
| 蓝屏根因 | **未确定**，`!analyze -v` 从未执行 |
| RelayVSR 权重是否在本机 | **未知**，设计期记录为"不存在" |
| `scripts/video_postproc_runner.py` | ✅ 完整无损，RIFE 腿是好的 |

---

## 7. 建议的最小第一步

在动任何生产代码之前，先做三件零风险的事：

1. 对两份 minidump 跑 `!analyze -v`，把蓝屏根因从"未知"变成"已知或已排除硬件"。
2. `stat` 六个 RelayVSR 权重文件名，确认本机到底有没有。
3. 在 worktree 里恢复 `scripts/test_video_postproc_runner.py`（322 行）并跑一遍，确认 RIFE 这条腿在 Python 侧仍然健康。

这三件事都过了，再决定要不要按阶段 1 往下走。
