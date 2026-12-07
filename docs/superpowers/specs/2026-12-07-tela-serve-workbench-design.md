# Tela Serve 常驻与显存让渡设计

## 背景与意图

`core.tela` 目前每次运行启动一个 `tela render` 子进程。实测 5 帧探针的加载阶段约
86.6 秒；10 秒视频整次运行约 253–260 秒。只要连续生成，重复加载就是可观的固定成本。

Tela 0.4.21 提供 `tela serve`：`/health`、`/render`、`/free` 三个端点，启动时强制
`preload_codecs=on`，把权重、codec 和 Qwen3-VL KV 前缀缓存留在进程内。代价是空闲时
仍持有 resident DiT 权重；官方文档示例中 `POST /free` 可回收约 12.69 GiB 显存并在
约 473 ms 内恢复（RTX 4090 场景，非本机实测）。这不是自动抢占：`/free` 是显式动作。

早期 `2026-12-04-tela-cli-provider-design.md` 明确把 serve 排除在第一版之外，原因是
上游没有取消和任务标识。现在引入 serve，必须由工作台承担生命周期、显存让渡、取消和
恢复语义；不能在场景层或外部脚本里绕过工作台直接管理 daemon。

Tela 在 `core.tela` 中有三个角色：`ref2va`、`fl2va`、`image`。设计必须覆盖生视频和
生图，不能只对 Ref2VA 生效。

## 目标

- 增加可选的常驻 Tela serve，默认关闭；关闭时行为与当前 one-shot 完全一致。
- 三个 Tela 角色都可通过 serve 执行，采样器、LoRA、knots、refCache、attnQuant 等
  已发布配置与 one-shot 保持一致。
- 工作台控制显存：Tela 空闲或工作台的其他 GPU 步骤要开始时，主动 `/free`；不让
  常驻进程在后台无界占用显存。
- 保留立即取消：取消或超时终止 serve，部分输出不归档；下次 Tela 运行按需冷启动。
- 保留现有 marker、输出校验、归档、权限和未知结果不自动重放的恢复语义。
- 新增设置经现有 Tela 设置服务同时暴露给 HTTP 和 MCP，保持 revision 冲突保护。
- 自动化测试使用假 serve、临时端口和临时项目，不加载真实模型。

## 非目标

- 不在第一版为每个角色常驻一个 serve 进程。每个进程都会重复常驻 Qwen3-VL/VAE，
  16 GB 显存和主机内存都不划算。
- 不升级 Tela 版本，不改变 checkpoint、LoRA、采样质量或默认加速开关。
- 不监控工作台之外的进程显存需求；工作台只对自己的 GPU 步骤负责。外部程序需要
  用户手动 `/free`、降低 `--vram-budget` 或停用 serve。
- 不自动迁移、发布或切换已发布场景；生产启用另行授权。
- 不新增任意命令、任意路径或场景可传入的原始 `options`。

## 事实与约束

- Tela 版本为 0.4.21，ABI v2。serve 的 `/render` 是同步接口，没有任务 id 和取消端点。
- 0.4.21 的 `/render` 接受 `refs`、`first_frame`、`last_frame`、`image_vae`、`size`、
  `frames`、`audio`、`seed`、`cfg`、`sampler`、`steps` 和 `options` 数组；`options`
  可携带 `checkpoint`、`lora`、`quant`、`spark`、`knots`、`ref_cache` 等 engine
  key=value，`reset` 与 `device` 被拒绝。
- serve 启动参数强制 `preload_codecs=on`；`/free` 会 park DiT/branch heap、释放
  arena 与 plan cache，并 reset codecs。`/free` 与渲染共用 `render_mu`，会等待当前
  渲染结束，不能中断。
- 现有 `TelaGpuQueue` 已把 Tela、Qwen TTS、视频后处理放在 `exclusive`，ComfyUI 放在
  `shared`；两类任务不会同时执行。GPU 运行池也已把 `core.tela` 计入 GPU 池。
- 现有 Tela marker 状态为 `submitting`、`running`、`completed`；serve 没有单次请求
  身份，失去 HTTP 响应后不能查询“这次请求是否完成”，只能检查输出文件和 marker。
- 本机为 RTX 5070 Ti 16,303 MiB、95.4 GiB 主机内存；当前 INT8 Tela 栈在 `auto`
  下约 27/50 blocks resident、14.3 GB 显存。主机内存足够承载常驻，但不是无限。
- 工作台保持一套服务端业务状态；场景 schema 不变，serve 只替换 `core.tela` 的执行后端。
- 保留用户未提交改动；真实业务生成和生产审批须经授权；测试使用临时端口、项目和资产。

## 方案比较

### A. 维持 one-shot（现状）

每次运行结束进程退出，显存全部归还；没有 daemon 生命周期和恢复复杂度。代价是每次
重复约 86.6 秒加载。不能满足连续生成的提速目标。

### B. 每个角色一个常驻 serve

Ref2VA、FL2VA、Image 各一个进程，角色切换不重载。缺点是每个进程都常驻自己的
Qwen3-VL/VAE 和 CUDA 上下文，主机内存和显存成倍增加；16 GB 卡同一时间也只能渲染
一个。工作台需要管理多个端口、多个 `/free` 和更复杂的崩溃恢复。第一版不采用。

### C. 单 serve、按角色切换（选中）

一个 serve 进程，按每次运行的完整角色参数集执行。连续同角色保持 warm；切角色时先
`/free`，再让 Tela 在进程内换 checkpoint/VAE/LoRA。进程和 CUDA context 保留，避免
重复的进程启动；代价是切角色要重载权重。若实测重载过慢或 host RAM 累积，再退化为
停止/重启 serve 或按角色池化。

### D. 外部代理或轮询监控

在 workbench 外维护 serve 和显存监控，再做 HTTP 代理。会引入第二套状态、权限和恢复
路径，不符合“工作台只维护一套服务端业务状态”的约定。不采用。

## 设计

### 组件与职责

- 新增 `server/execution/telaServe.ts`：`TelaServeManager` 负责单个 serve 子进程的
  启动、健康检查、请求、`/free`、空闲计时、取消、崩溃和停止。它只接受由工作台构造的
  类型化请求，不接受场景传入的原始 URL、命令或任意 options。
- `server/execution/telaStep.ts`：保留现有角色校验、媒体物化、marker 和输出归档逻辑；
  增加后端选择：serve 可用时走 manager，否则走现有 one-shot。两种后端共用同一份
  请求描述和输出校验。
- `server/services/telaService.ts`：继续作为设置和模型路径的唯一来源。新增纯函数把
  `modelArguments(role)` 和步骤配置转换成 serve 需要的完整选项集；one-shot argv 与
  serve options 由同一份 allowlist 生成，避免两套参数漂移。
- `server/index.ts`：构造 manager；把现有 `gpuQueue.exclusive` 的 Tela 包装改成
  serve/CLI 后端；在 ComfyUI `shared`、Qwen TTS `exclusive`、视频后处理 `exclusive`
  的开始处调用 `freeIfIdle()`；注册关闭钩子。
- `server/execution/telaProcess.ts`：复用受限环境、`windowsHide`、日志上限和进程树
  终止能力；增加 serve 的长生命周期启动/停止。
- `server/domain/telaContracts.ts`：在 Tela 设置中增加 `serveEnabled` 和
  `serveIdleFreeSeconds`，默认关闭/180 秒；不进入场景配置。
- 文档、能力目录、AI 指南和 OpenAPI 通过现有 Tela 设置操作更新，不新增业务操作。

### 生命周期与状态机

`stopped → starting → ready → busy → ready → parked → stopped`

- 懒启动：第一次需要 serve 的 Tela 运行时启动；不在工作台启动时预加载。
- 启动：选择 loopback 临时端口，传入固定 `--listen 127.0.0.1:<port>`、模型根和完整
  角色选项；轮询 `/health` 直到 `ready`，超时按启动失败处理。
- 就绪后记录角色签名（checkpoint、text encoder、VAE、tokenizer、LoRA、quant、
  image-vae、device、vram budget）。
- 每次运行前比较签名。相同则直接 `/render`；不同则先 `freeIfIdle()`，再把该角色的
  完整选项集随请求发送，让 Tela 在进程内重载。切换期间保持 manager 互斥，不能并发。
- 运行结束后进入 ready；若没有新的 Tela 任务，启动 `serveIdleFreeSeconds` 计时器，
  到点调用 `/free` 进入 parked。新的 Tela 任务取消计时器；其他 GPU 步骤可立即要求
  free。
- 取消、超时、崩溃或关闭都停止子进程并回到 stopped；下次运行重新懒启动。

### 请求映射

每次 serve 请求都携带完整的角色参数，而不是只覆盖一个 checkpoint：

- 基础参数：checkpoint、text encoder、video VAE、可选 image VAE、audio VAE、
  tokenizer、LoRA 列表（含 `lora=none` 语义）、quant、device、vram budget。
- 步骤参数：sampler、steps、cfg、shift、knots、spark、step cache、window、refTokens、
  refCache、attnQuant 等已发布 allowlist 字段。
- 输入：prompt、out、refs、first_frame、last_frame、image_vae、size、frames、audio、
  seed、cfg。`image` 角色固定单帧输出并禁止视频字段；`fl2va` 使用 first/last；
  `ref2va` 使用 refs；角色规则仍由 `executeTelaStep` 在发送前校验。
- 输出：每次运行使用 run-owned 临时路径，扩展名由输出类型决定；只接受非空、
  正确扩展名的文件。归档、权限和媒体探测复用现有路径。
- 路径：所有输入输出必须是当前运行临时目录或已授权归档中的绝对路径；manager 不解析
  场景提供的任意路径。

### 角色切换与内存

- 切换前先 `/free`，避免旧 checkpoint 的 resident 权重和新权重同时占用 16 GB 显存。
- 切换请求成功后，新的完整选项集成为 `last_options`；再切回原角色时同样先 free。
- 连续同角色运行不 free、不重载，这是主要收益。
- 第一版验收必须测量视频→生图→视频的切换耗时、峰值显存和主机内存。若旧 checkpoint
  的 host 快照随切换累积，或切换峰值接近显存上限，则改为切换时停止 serve 并重新启动，
  或只保留一个热角色、其他角色走 one-shot。

### 显存让渡

- `freeIfIdle()`：仅在没有活动 Tela 渲染、进程 ready/busy 且尚未 parked 时调用
  `POST /free`；用 manager 互斥和 active render 计数防止与渲染竞争。幂等；失败记录
  警告并保留诊断信息，不无限重试。
- 其他 GPU 工作开始前：
  - ComfyUI `shared` 包装内、调用 `runComfyUIStep` 前；
  - Qwen TTS `exclusive` 包装内、执行前；
  - 视频后处理 `exclusive` 包装内、执行前。
  这些任务开始时 `TelaGpuQueue` 已保证没有 Tela exclusive 渲染，因此 free 不会等待
  一个正在跑的 Tela。
- Tela 运行结束后的空闲计时器；`serveIdleFreeSeconds=0` 关闭自动 free，但其他 GPU
  步骤前的显式 free 仍生效。空闲计时器只在没有排队或运行中的工作流任务时才释放：
  周期到点但 `runService.metrics()` 的 `active` 或 `queued` 非零时重置计时器继续等待，
  避免视频切 image 实际走远程 GPT/提示词步骤时在流程中途释放 Tela；远程提示词和
  GPT 生图步骤本身不触发 free，本地 Tela 生图也不会在渲染前释放自己的 serve。
- 工作台关闭、生产更新、Tela 设置禁用或 serve 进程退出时停止 serve。
- free 失败不阻塞其他 GPU 步骤，但必须记录 warning；若随后显存不足，由该步骤的
  正常错误路径暴露，不静默吞掉。
- 工作台外部程序的显存需求不在本设计范围内；文档明确说明需要手动 `/free`、降低
  vram budget 或关闭 serve。

### 取消、超时与恢复

- 取消/超时：向 serve 发终止请求，等待短暂 grace 后强制终止进程树；删除 run-owned
  部分输出；按现有语义标记 cancelled/timeout。serve 停止后不再自动重启，直到下一次
  Tela 运行。
- 发送前失败（启动失败、健康检查失败、端口不可用）：记录 warning，本次运行回退到
  one-shot；回退发生在发出 `/render` 之前，不会重复生成。
- 发送后失败（连接中断、HTTP 超时、进程崩溃）：不自动回退或重放。保留现有 marker
  规则：`submitting` 结果未知，`running` 检查输出是否完整，`completed` 校验 size/hash；
  未知结果要求显式 rerun。serve 实例的 PID/port 和请求签名写入 marker，替代原来的
  单次 CLI PID。
- 幂等：继续使用请求哈希、输出路径和 completed 回执；serve 预热不改变回执语义。
- 角色切换或 `/free` 失败：不发送新的渲染请求；按运行失败处理，避免把旧角色的参数
  用到新角色。

### 设置与契约

- Tela 设置新增：
  - `serveEnabled: boolean`，默认 `false`；
  - `serveIdleFreeSeconds: integer 0..3600`，默认 `180`；0 表示只在其他 GPU 步骤前 free。
- 设置仍由 `TelaService`/现有 revision 保护；HTTP 与 MCP 同源，更新 `telaSettingsSchema`、
  OpenAPI、AI 指南和 operator changelog。
- 不新增 `core.tela` 场景字段；不改变已发布场景的配置和输出类型。
- 可选诊断字段（serve 状态、端口、当前角色、最近 free 时间）暂不进入 readiness 契约，
  先通过日志和运行详情观察；若需要再加只读字段。

### 进程、端口与安全

- 只监听 `127.0.0.1`，端口由工作台在临时端口范围内选择；不使用 LAN 地址。
- serve 没有 token 鉴权，同机其他进程理论上可访问 `/free` 或 `/render`；这是本机
  单用户工作台的已知边界，文档写明不暴露到外部网络。
- 启动使用受限环境、固定工作目录、`windowsHide`，不经过 shell；日志有界。
- 写入 serve PID/port 标记文件；工作台正常关闭时停止并删除。异常退出后，下次启动
  读取标记，验证端口 `/health` 和进程身份后再终止陈旧实例，避免孤儿进程长期占显存。
- 生产更新程序必须先停止 serve，再替换工作台进程；更新失败时保持原工作台和 serve
  状态可恢复。

## 测试与验收

- 单元测试使用假 serve（本地 HTTP server + 注入的 spawn/clock），覆盖：
  - 懒启动、健康检查超时、启动失败回退；
  - 三种角色的请求映射和完整选项集；
  - 同角色不 free、切角色先 free 再换参数；
  - 空闲计时器、其他 GPU 步骤前 free、free 幂等和失败告警；
  - 取消/超时终止进程、删除部分输出；
  - 发送前失败回退、发送后失败不回退、marker 未知结果不重放；
  - 陈旧 PID 文件清理和关闭钩子。
- 集成测试用临时项目、临时端口和假 Tela 可执行文件，验证 `executeTelaStep` 的
  receipt/归档/权限路径，不加载真实模型。
- HTTP/MCP 测试覆盖新增设置的 revision、校验、脱敏和同源对账；`npm run docs:ai`
  更新生成的契约和说明。
- 全量 `npm test`、typecheck、lint、`npm run check`；只保留既有告警。
- 真实 GPU 冒烟（单独授权）：固定输入分别跑 3 秒 Ref2VA、image、FL2VA，记录冷启动、
  warm、`/free` 后空闲显存、host RAM、视频→生图切换耗时和取消行为；不发布场景。
- 生产验收：先只读核验进程身份、空闲任务和备份；正常更新后保持 `serveEnabled=false`，
  确认无行为变化，再由管理员显式开启。

## 上线与回滚

- 第一阶段默认关闭，合并后不改变现有运行。
- 管理员在 Tela 设置中开启 serve；若出现启动、显存或恢复异常，关闭开关即可让后续
  运行回到 one-shot，当前 serve 停止并释放显存。
- 不自动修改已发布场景，不自动发布草稿。
- 生产切换遵循现有 `npm run update:prod` 的检查、备份和只切换工作台流程。

## 待验证的决定

1. 单进程角色切换的重载耗时、峰值显存和 host RAM 是否累积；决定是否退回停止/重启
   或 per-role pool。
2. `serveIdleFreeSeconds` 默认 180 秒是否合适；后续可根据实际队列调整。
3. `/free` 失败时只告警还是重试一次；第一版只告警，避免阻塞其他 GPU 步骤。
4. 是否在 Tela readiness 中暴露 serve 运行状态；第一版只写日志和运行详情。

## 决策记录

- 采用单 serve、按角色切换，而不是每角色常驻：内存/显存代价更低，符合 16 GB 卡。
- 取消时终止 serve：保留现有立即取消语义；接受下一次 Tela 冷启动。
- 默认关闭，失败回退 one-shot：先保证兼容边界，再逐步启用。
- 显存让渡由工作台 GPU 队列驱动：显式 `/free`，不依赖 Tela 自动感知外部进程。
