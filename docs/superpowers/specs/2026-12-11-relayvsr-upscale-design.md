# RelayVSR 超分替换设计

日期：2026-12-11

## 意图

现有视频后处理 v2 使用独立 RIFE + SeedVR2 链路。用户希望保留经过验证的 RIFE 补帧，只把第二阶段超分换成 Tela 0.5.19 新增的原生 RelayVSR。目标是在不恢复旧 v1 RelayVSR 集成、不自动修改已发布场景、不做生产真实生成的前提下，用更快且受工作台控制的 Tela 超分替换独立 SeedVR2。

## 目标

- 保留现有裁头帧、RIFE 补帧、音轨处理、输出校验、归档和权限路径。
- 把放大阶段从固定 SeedVR2 3B FP8 CLI 改为 Tela 0.5.19 原生 `relayvsr:x2`。
- 严禁场景指定 Tela 可执行文件、模型路径、命令参数或任意超分模型；这些只允许来自管理员设置。
- 优先使用工作台已托管的 Tela serve HTTP API；仅当确认当前版本没有可用的独立超分 HTTP 入口时，使用受控的 Tela CLI 兜底。
- 新增 HTTP/MCP 契约、示例场景与文档同步更新。
- 使用假命令/临时项目做自动化测试；真实 GPU 验证需单独授权并在空闲 GPU 上进行。

## 非目标 / 反目标

- 不使用、不解除旧 `video_postprocess` v1 RelayVSR 计划；其两次 Windows bugcheck 的阻断保持不变。
- 不用 Tela 替换 RIFE，因为 Tela 没有文档化的 RIFE 式补帧或输出 FPS 转换能力。
- 严格校验“不需要修改场景 JSON”——已发布 v2 场景继续使用同一声明、计划和端口，但其超分后端由工作台统一从 SeedVR2 切换到 RelayVSR；这不是“运行时行为完全不变”。任何场景草稿的编辑与发布仍需单独操作。
- 不升级 Tela 版本；目标仅是已安装的 0.5.19。
- 不在设计或实现阶段运行生产视频生成。

## 约束与已知事实

- Tela 0.5.19 在 release 中加入 native RelayVSR + SeedVR2 与统一 `-i/--upscaler`。
- Tela upscale 文档说明：
  - standalone 超分时省略 `model` 和 `prompt`；
  - `upscaler` 接受 alias/裸模型名，路径遍历被拒绝；
  - `relayvsr:x2` 需要 `relayvsr_x2_lightx2v_int8_convrot.safetensors` 与 `relayvsr_flash_vae_x2_fp32.safetensors`；
  - standalone 视频超分保留原 FPS 与原音轨；
  - 独立超分的视频输入通过 `/v1/videos` 的 `refs` 数组传入本步骤授权的绝对路径；Tela 启动时启用了 `--allow-local-paths`。请求省略 `model`/`prompt`，`options` 固定为 `["upscaler=relayvsr:x2"]`。
- `relayvsr:x2` 是官方 alias；v0.5.19 源码确认 RelayVSR 当前只支持 x2，因此不使用 x4。它在模型根的 `diffusion_models/` 或 `upscale_models/` 查找 DiT，在 `vae/` 或 `.` 查找 Flash VAE。当前工作台现有 `list_tela_models` 只列 `diffusion_models`，不能证明权重齐备；readiness 必须显式检查两个权重目录。
- serve 视频输出跟随 `--vram-budget` 设置；`auto` 不限制，非 `auto` 时固定 512 MiB 上限。当前后处理设置不应要求 `vramBudget`，走 serve 时即使 Tela 全局设置不是 `auto` 也要给本次请求传入策略允许的更大输出上限，或明确降级到 CLI。CLI 路径不经过 HTTP 下载上限。
- 当前工作台 Tela serve 请求由 `server/domain/telaContracts.ts` 与 `server/execution/telaServe.ts` 构造；`mediaRequest()` 目前只发送生成型 `/v1/videos` 请求，没有 standalone upscaler 路径。
- 当前后处理 runner 使用独立 SeedVR2 CLI，严格拒绝未知字段，使用固定 DiT/VAE 权重校验。
- 旧 RelayVSR 蓝屏事件记录在 `docs/archive/video-postproc-incident-2026-12-06.md`；该事件是 Python/ComfyUI custom-node 路径，与新 Tela C++/CUDA 路径不同，但要求真实验证必须受控。
- 仓库要求：PR 流程、计划先行、最终 `npm run ci:local`、AI 契约不得手编而需 `npm run docs:ai` 重新生成。

## 方案比较

### A. RIFE 保留 + Tela serve RelayVSR 优先，CLI 兜底（选择）

runner 先完成 RIFE 补帧，生成临时 `interpolated.mp4`；第二阶段优先向当前 Tela serve 提交独立 RelayVSR 请求。若当前 serve 明确返回“路由不存在/不支持 standalone 输入”等确定性不可用信号，则在同一管理员配置边界内调用固定 Tela CLI 独立超分命令。

优点：复用常驻 Tela，未来省去进程加载；HTTP 不可用时仍有确定回退；场景无需知道后端细节。代价：需要为 serve 增加请求形态检测与 fallback 契约，且要先核实 0.5.19 的实际字段。

### B. RIFE 保留 + 只用 Tela CLI RelayVSR

直接调用 `tela render -i <rife.mp4> --upscaler relayvsr:x2 -o <upscaled.mp4>`。实现最小，文档证据最明确。缺点是放弃 serve 加速，且独立进程启动成本可能抵消 RelayVSR 本身的速度优势。

### C. 整条后处理交给 Tela

不可行：Tela 没有文档化的 RIFE/补帧能力，无法满足现有 targetFps 契约。

选择 A：它满足用户对 Tela 优先的前提下保留 CLI 安全兜底，且风险由测试与前置探测控制。

## 设计

### 配置与边界

- 新增 Tela 超分配置读取现有 Tela 设置中的 `executablePath` 与 `modelsPath`，避免复制一套互相漂移的路径配置。
- 后处理设置中移除 SeedVR2 专用字段：`seedvr2CliPath`、`modelPath`、`seedvr2BatchSize`；保留/新增 Tela 可执行与模型根由 Tela settings 提供。
- 若 Tela serve 已启用，由 TypeScript 服务阶段调用现有 TelaServeManager 的 standalone 超分接口；若当前 serve 未启用或明确不支持 standalone HTTP，则由 TypeScript 服务调用一次性固定 Tela CLI。Python runner 不启动 serve，也不接收端口。具体 HTTP 字段名在 PR 实现前以本机 0.5.19 `--help`/本地 API 探测确认。
- 所有 Tela 参数固定由代码构造：可执行路径、模型根、`upscaler=relayvsr:x2`、输入/输出路径。场景无法注入选项。

### 阶段归属（实现选择）

Python runner 只负责裁头、RIFE 补帧并产出 `interpolated.mp4`。TypeScript `VideoPostprocService` 拥有第二阶段：对已授权的临时视频调用 `TelaServeManager.upscale()`；若 standalone HTTP 不可用则调用 `TelaService.command()` 执行一次性固定 CLI。serve 的懒启动、ephemeral port、`/free`、取消标记和 GPU 队列仍由 Node 端唯一管理，Python 不接收端口、URL、Tela 可执行文件或模型根。

### 执行流程

1. `VideoPostprocService.execute()` 保持输入校验、probe、RIFE 计划与 GPU 队列约束。
2. Python runner 完成裁头与 RIFE，只生成 `interpolated.mp4`；不再执行 SeedVR2 或 RelayVSR。
3. TypeScript 服务接管第二阶段：
   - 若 `serveEnabled=true` 且 live serve 可用且当前版本支持 standalone HTTP 超分：调用 `TelaServeManager.upscale()`，只提交已授权绝对路径与固定 `upscaler=relayvsr:x2`；
   - 若 `serveEnabled=true` 但没有 live serve：由 TelaServeManager 懒启动；启动失败走一次性 CLI，不从 Python 直接访问随机端口；
   - 若服务端明确返回不支持的路由/字段，且管理员已配置 Tela CLI，则使用 `tela render -i <interpolated.mp4> --upscaler relayvsr:x2 -o <upscaled.mp4>`；
   - 若 serve 返回 4xx/5xx 非“功能不支持”，不自动改用 CLI；避免重复执行或吞掉失败。
- CLI 兜底必须使用固定 argv，shell=false，不传场景参数，stdout/stderr 限额，超时由现有 workflow/服务超时控制。
4. 超分输出仍命名为 `upscaled.mp4`，原有 probe 校验要求目标宽高、FPS、帧数、时长与音轨一致。
- RelayVSR 默认且唯一受支持的是 x2。目标尺寸由 `resolveVideoPostprocTarget()` 与 RIFE 输出决定；Tela 输出固定为输入的 2×，若与目标尺寸不同，在超分后用 ffmpeg 做确定性 `scale=<targetWidth>:<targetHeight>`，使用 libx264 CRF 14/slow 并去掉冗余音轨处理，再进入宿主校验。
- 因为 Tela standalone 文档承诺保留原 FPS/音轨，缩放阶段不得改变帧率、帧数或音轨时长；必须用 probe 验证。

### 配置、就绪检查与错误

- 后处理设置需要：启用开关、Python、runner、RIFE 根目录/权重、ffprobe、Tela 可执行路径、Tela 模型根、超时。
- 移除 SeedVR2 CLI、模型路径、checkpoint SHA-256、batch size 相关配置与就绪检查；旧设置中这些字段直接忽略，不能继续以 SeedVR2 权重存在为 ready 条件。后处理设置不复制 Tela 模型字段，readiness 从现有 Tela settings 读取 `executablePath`、`modelsPath`、`vramBudget`，即使 Tela 整体未启用或 H3 生图权重不完整也能检查 RelayVSR 路径。
- RelayVSR 权重检查按 v0.5.19 alias 规则：在 Tela 模型根的 `diffusion_models/` 或 `upscale_models/` 下寻找 `relayvsr_x2_*` safetensors（首选 `relayvsr_x2_lightx2v_int8_convrot.safetensors`，也允许 bf16/fp16），在 `vae/` 或模型根下寻找 `relayvsr_flash_vae_x2_*.safetensors`（fp32/bf16/fp16）。只做存在性和文件名检查，不手编 SHA-256。
- 版本检查使用直接 `tela --version` 或 doctor，不依赖要求 H3 checkpoint 完整的 Tela readiness。
- serve 超分请求需为本次输出设置独立下载上限，上限沿用后处理输出的 8 GiB 契约；现有 Tela serve 的 512 MiB 视频上限不能无提示地拒绝 1080p 后处理输出。
- 新增 readiness 至少包含：
  - RelayVSR DiT 与 VAE 文件存在；
  - Tela executable 存在；
  - Tela 版本为支持 `-i/--upscaler` 的版本（最低 0.5.19）；
  - runner Python、RIFE、ffprobe 仍可用。
- 错误码继续沿用 `VIDEO_POSTPROC_*`，新增/调整的信息需明确是 Tela/RelayVSR 阶段失败，不暴露本机私有路径。

### 契约与文档

- `video_postprocess` 计划仍是 v2；对外字段基本不变。
- `upscaled` 输出描述从 SeedVR2 改为 RelayVSR 1080p/short-side 1080p。
- 示例场景标题、阶段名、输出标签同步替换。
- `docs/ai-operator.md`、`docs/ai-openapi.json` 等由 `npm run docs:ai` 生成，不手编。
- `docs/guides/video-postproc-runner.md` 改成 RIFE + Tela RelayVSR，说明旧 v1 阻断、真实短片验证条件和新配置项。
- 记录 Tela 版本、RelayVSR 权重名与可验证来源；若本机实际没有权重，PR 中记录不可执行真实验证的具体缺失项。

## 测试与验证

- 单元测试：
  - 配置 schema 不再要求 SeedVR2 CLI/modelPath/batch size，要求 Tela executable/modelsPath 和 RelayVSR 权重；
  - readiness 使用临时文件覆盖 pass/fail；
  - runner 严格拒绝未知字段和旧 schema；
  - 后处理服务只向 runner/Tela 传递固定 alias 和已授权路径。
- Tela serve 测试：
  - 假 HTTP server 覆盖 standalone upscale 请求体、accepted/queued/completed/content/delete 流程；
  - 确认没有 prompt 或生成模型字段；
  - 确认 `upscaler=relayvsr:x2` 是固定值，场景不能覆盖；
  - 兜底 CLI 使用固定 argv，不含用户可控路径或任意标志。
- Python 测试：
  - 短合成视频验证 RIFE 补帧与假 Tela/假超分输出的尺寸、帧数、FPS、音轨存在和时长；
  - 本机有 CUDA、RIFE 权重与 RelayVSR 权重时才做真实 RelayVSR 集成，否则跳过。
- 最终：`npm run ci:local` 在最终提交上运行，并记录 SHA、结果与未验证项。
- 生产：本设计不包含生产部署或场景发布；即使实现完成，也需另行授权做真实短片验证和草稿发布。

## 风险与缓解

- **Tela HTTP standalone 输入字段不明确**：先只读核对文档、release 和本地 help；若不能确认，按 A 方案使用 CLI 兜底，且把“未验证项”写清。
- **RelayVSR 权重缺失**：readiness 明确失败；不能假装配置完成。
- **旧蓝屏事件阴影**：只使用 Tela 0.5.19 新实现；真实推理前确认 GPU 空闲，先短片低分辨率，记录 WHEA/bugcheck 状态；不重启或替换生产服务。
- **音轨/FPS 回归**：输出 probe 仍严格校验帧数、FPS、时长和音轨；Tela standalone 文档承诺保留，但不可只信文档。
- **契约漂移**：所有 AI 文档用生成器更新并运行 `npm run docs:ai:check`。
- **范围失控**：RIFE、输入归档、GPU 队列、已发布场景都不改行为；若发现必须改，先回到对话确认。

## 待实现者决定的细节

- 若 Tela serve 的 standalone 视频输入字段可以实测确认，则在 `TelaServeManager` 增加受限的 standalone upscale 请求；否则只实现 CLI 兜底并保留清晰日志。
- Tela executable/modelsPath 是复用现有 Tela settings 还是新增后处理专用管理员设置：默认复用现有 Tela settings，避免两套真相；若导致后处理与 Tela 生图/视频配置耦合无法接受，再回来确认。
- RelayVSR 输出默认 2×；达到目标短边 1080p 所需的缩放/裁剪策略应沿用现有 `resolveVideoPostprocTarget`，但实现方式需满足 Tela 只支持 x1/x2/x4 的约束。
