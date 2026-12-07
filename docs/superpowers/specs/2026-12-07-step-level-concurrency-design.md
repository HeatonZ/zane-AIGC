# 步骤级并发调度设计

## 意图

当前系统以运行（任务）为单位占用 `maxActiveRuns` / `generalMaxActiveRuns`。只要一条工作流包含一个 GPU 步骤，整条运行就会占用 GPU 池，导致两个生图任务中，第二条任务在提示词或参数准备阶段也无法开始。

本变更把系统并发限制改为**实际执行步骤的并发限制**：任务可以同时推进，只有即将执行同类资源步骤时才进入对应步骤队列。保留现有配置数值的含义数量，但将计数单位从运行改为步骤。

## 目标

- 两条或多条任务可以同时进入运行态，并同时执行非 GPU 步骤。
- GPU 步骤在统一 GPU 步骤池中限流；当前 GPU 上限为 1 时，只串行实际 GPU 调用，不阻塞其他任务的提示词、参数、HTTP 或代码步骤。
- 通用步骤在独立通用步骤池中限流，避免移除运行级池后普通模型/API/代码调用无限扩张。
- `for_each` 每个实际执行项单独申请和释放步骤名额；跳过项、历史复用项、审核等待不占名额。
- Qwen3-TTS（`core.qwen_tts`）纳入 GPU 步骤分类，并与 Tela、ComfyUI、视频后处理共用 GPU 互斥保护；不把远程 `core.llm` 因模型名称包含 Qwen3 而误判为本地 GPU 步骤。
- 取消、服务关闭、步骤失败和重试都能释放名额；等待步骤名额不能变成不可取消的任务。
- 继续提供可核对的步骤排队/执行计数，并明确旧运行级字段迁移后的语义。

## 非目标与反目标

- 不改变步骤依赖顺序、`for_each` 的 `maxConcurrency`、carry 串行语义、审核点或重试策略。
- 不改变 ComfyUI 同一上游地址的已有资源队列，不取消 Tela/ComfyUI 的底层互斥保护。
- 不把 Qwen3-TTS 改成 ComfyUI 步骤，也不改变 Qwen3-TTS runner、模型路径、设备或输出契约。
- 不在本次变更中自动提高生产并发值；当前生产保存值继续生效，只改变其计数单位。
- 不修改用户已有未提交的业务、文档或场景草稿变更。

## 约束

- `RunService` 仍负责运行记录、恢复、取消、审核和运行级事件，但不能用运行池 admission 阻挡已接受任务的执行。
- 步骤调度器必须是进程内、可取消、有界的共享服务；生产重启后不恢复内存中的等待队列，运行快照仍按现有恢复逻辑处理。
- 配置更新即时影响后续步骤 admission：调高可放行等待步骤，调低不打断已取得名额的步骤。
- 同一 GPU 资源保护至少有两层：系统 GPU 步骤预算，以及现有 Tela/ComfyUI 资源互斥/上游队列；不能删除后者来“合并”逻辑。
- HTTP、MCP、UI 共用同一配置与同一运行时计数；读回执丢失仍按现有 revision 对账规则处理。

## 方案比较

### 方案 A：执行器步骤闸门（采用）

移除 `RunService.pump()` 的运行级容量阻塞，让已接受运行都进入执行器；在 `ExecutionContext.executeStep` 的统一边界前后增加步骤调度器：GPU 步骤申请 GPU permit，其他步骤申请通用 permit，`finally` 释放。`for_each` 每个 item 的 `executeStep` 调用天然分别经过闸门。

优点：任务可并行推进，资源占用点与限制点一致；步骤失败、取消和重试都能在单一边界释放；不需要拆分运行状态机。代价：需要新增步骤级 queued/running 指标，并将现有运行级配置契约显式改成步骤级语义。

### 方案 B：运行池在步骤之间动态让出

保留运行级 admission，但运行从一个步骤结束到下一个步骤开始时释放并重新申请池。

不采用：同一任务仍会把“能否开始执行”绑定在运行池上；需要在审核、`for_each` 并发、重试和恢复处维护复杂的释放/重入状态，容易造成步骤前的任务饥饿，且不能自然表达通用步骤与 GPU 步骤的独立预算。

### 方案 C：只依赖已有 ComfyUI/Tela 队列

完全删除系统级并发池，只保留 ComfyUI 上游队列和 Tela GPU 互斥。

不采用：提示词、远程 LLM、HTTP、代码等通用步骤失去系统级总量保护；Qwen3-TTS 虽可使用 GPU 互斥，但没有统一的步骤计数和管理员可调预算。

## 设计

### 1. 步骤资源分类

复用并扩展现有 `isGpuStep` 判据：

- `kind === "comfyui"`、`capabilityId === "core.comfyui"`、`comfyui.*` 或显式 ComfyUI 配置；
- `capabilityId === "core.tela"`；
- `capabilityId === "core.qwen_tts"`（Qwen3-TTS）；
- 声明视频后处理的 `core.code`；
- 其他步骤归入通用池。

分类基于发布后的步骤能力和配置，不读取场景名、运行标题或模型字符串。远程 `core.llm` 即使选择名为 Qwen3 的 provider/model，也仍属于通用步骤；只有本机 Qwen3-TTS 能力进入 GPU 池。

### 2. 步骤调度器

新增可注入的步骤调度服务（名称由实现者确定），至少提供：

- `run(pool, task, signal)`：等待对应池 permit 后执行 task；
- `refresh()`：配置改变后重新泵送等待项；
- `metrics()`：GPU/通用池的 active、queued 和上限；
- 所有等待、执行、异常、取消路径都用 `finally` 归还 permit。

步骤调度器只包住一次真实步骤执行调用，不包住整个运行，也不包住审核等待。**permit 窗口从「取得名额并写入步骤开始时间」开始，到「本次步骤执行返回」结束**，具体顺序固定为：

1. 取得对应池 permit；
2. 持久化 `step.started`（以及 for_each 项的 running 记录）；
3. 调用能力执行；
4. `finally` 归还 permit。

因此任何把步骤/项标记为 started 的持久化都必须发生在取得 permit 之后——实现应把 permit 获取上移到“标记 running 的持久化”之前，而不是只包住最内层能力调用。这样崩溃不会留下“已发生外部副作用但没有开始记录”，排队等待时间也不会被算进步骤执行用时。

permit 覆盖整次 `executeStep` 调用，包括能力内部的重试与退避（例如 `core.llm`、`core.http_request` 的临时失败重试）。这类内部重试不释放 permit；只有 `for_each` 逐项重试、工作流级重试这类“新的一次 `executeStep` 调用”才重新申请名额。这样：

```text
运行 A：准备 → [GPU permit] 生图 → 后处理
运行 B：准备 → [等待 GPU permit] 生图 → 后处理
运行 C：准备 → 通用步骤
```

同一 `for_each` 的每个 item 都独立经过该边界；已有 `maxConcurrency` 和 ComfyUI 上游队列继续作为更细资源限制。步骤重试会每次重新申请 permit，不会在重试等待期间占用 GPU permit。

### 3. Qwen3-TTS GPU 互斥

`core.qwen_tts` 在步骤分类上进入 GPU 池，并在执行器资源层继续使用 `gpuQueue.exclusive(...)`。这保证：

- Qwen3-TTS 与 Tela、视频后处理不会同时运行；
- Qwen3-TTS 与 ComfyUI 的共享 GPU 调用遵守已有 exclusive/shared barrier；
- 系统 GPU 步骤上限为 1 时，步骤调度器本身也只允许一个 GPU 步骤；上限提高时，底层 GPU 互斥仍保护不支持并行的本地模型。

实现必须补测试证明两个不同运行中的 Qwen3-TTS 不会并发进入 runner，并证明 Qwen3-TTS 与 Tela/ComfyUI 的互斥边界仍成立。

### 4. RunService 与运行状态

- `RunService.pump()` 不再按 GPU/general 运行池容量跳过队列项；已准备且状态为 queued 的运行都可启动执行。
- 步骤等待队列采用**延迟等待**语义，不引入新的拒收或失败路径：已接受的任务其步骤在对应池前排队，等到名额再执行。等待中的步骤是轻量挂起的异步调用，真正节流由 GPU/通用步骤池承担；保留现有单用户并发上限（`maxActiveRunsPerUser`）与准备阶段作为超额保护，不新增全局“同时运行运行数”硬上限。若后续需要在负载下限制同时开始的运行数，应作为独立可选项，不在本次默认行为内。
- 运行的 `active`/`queued` 继续表示运行生命周期状态，不再作为步骤资源容量。
- 取消运行必须能中断步骤调度器的等待；排队步骤不写成已开始的步骤，只有真正取得 permit 后才写 `step.started`。
- 运行重启恢复仍恢复 queued 运行，由步骤调度器重新排队；不持久化 permit 或内存等待项。
- `waiting` 审核和运行完成不占步骤 permit。

### 5. 配置与兼容

保持当前管理入口、MCP 工具、SQLite revision 和保存值，不新增第二套配置来源。配置字段需要显式反映新语义（优先使用 `maxActiveSteps` / `generalMaxActiveSteps` 作为 v2 字段）；若为兼容旧客户端保留 `maxActiveRuns` / `generalMaxActiveRuns`，必须在契约、UI、AI 手册和迁移说明中标为兼容别名，而不能继续描述为运行上限。

默认值与已保存数值原样保留：当前生产的 GPU 值 1、通用值 4 继续分别表示最多 1 个 GPU 步骤和 4 个通用步骤同时执行。更新配置只影响 permit 发放，不中断已取得 permit 的步骤。

### 6. 可观测性与契约

运行指标、任务并发设置、维护指标、AI/OpenAPI/MCP/UI 文案统一改成：

- `gpuActive/gpuQueued` 与 `generalActive/generalQueued` 为步骤计数；
- 运行 `active/queued/preparing` 为生命周期计数；
- 如保留 `comfyuiActive/comfyuiQueued` 字段，要明确它们现在表示 GPU 步骤池，而不是运行数，并在契约版本中显式记录。

步骤事件和运行详情继续使用真实 `step.started` 时间：步骤在资源队列等待期间没有 `startedAt`，取得 permit 后才开始计时。建议补充步骤排队时长的只读指标，但不伪造旧运行的步骤排队时间。

### 7. 验证范围

至少覆盖：

- 两条含 GPU 步骤的运行都从 queued 进入 running；第二条在 GPU 步骤处等待而不是整条运行排队。
- 一个运行的通用步骤可以和另一个运行的 GPU 步骤同时执行。
- GPU/general 上限分别生效，动态调高放行等待项，调低不打断已运行步骤。
- `for_each` 每项申请/释放，`maxConcurrency` 与系统 GPU 上限取共同约束。
- 取消 GPU 等待项、取消执行中步骤、服务关闭都不泄漏 permit。
- Qwen3-TTS 与 Tela、ComfyUI、视频后处理互斥；远程 `core.llm` 的 Qwen3 模型不误入本地 GPU 池。
- 旧 revision、旧配置数据、HTTP/MCP/UI 读写和指标契约按显式版本/别名规则通过。
- 使用临时端口、项目、SQLite 和 mock executor；不启动真实模型、不改生产配置、不提交或发布生产任务。

## 留给实现者的决定

- 步骤调度器和 permit 队列的具体类名、队列公平策略和测试辅助 API。
- v2 字段与兼容别名的具体落地形式，只要满足“显式版本化、旧客户端不误解、现有保存值不丢失”。
- 是否增加步骤排队时长字段；若增加，需遵守现有运行详情的时间语义和向后兼容规则。
