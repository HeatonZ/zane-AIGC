# 版本变更记录（历史小节，按版本倒序）

各版本的功能与行为变更记录，已从操作手册正文拆出：手册只保留当前仍生效的操作契约，历史小节按需读取。这是滚动窗口——新条目在最前面，超出体积预算时最早的整条记录被移除，需要更早的沿革请查 git 历史。

由 `bun run docs:ai` 从 `backend/contracts/guide/operator-changelog.md` 生成；不要直接修改生成物。

## Tela 仅 serve、单实例与移除分镜（当前契约，0.2.23）
Tela 生成与视频超分只走工作台托管的常驻 serve；one-shot render CLI 与 Tela --shots/storyboard 分镜能力删除。serveEnabled 保留为兼容字段但默认 true，UI 不能选择 one-shot；关闭、管理器缺失或启动失败都明确失败。非空 shots 在发送前拒绝，drama_episode 包也拒绝结构化分镜稿，不把它改写成另一种生成能力。AI 视频生成场景保留 h3_rewrite 单次 text 直出、ComfyUI 多音频兜底与 H3 输出；Tela 分镜步骤、输入、绑定与 select 分支移除，其他 ComfyUI 长文分镜场景不变。工作台用 Windows 命名 mutex 加 Job Object 保证跨进程/跨 generation 同时最多一个受管 Tela；检测到非自身进程、租约忙、旧进程未确认退出时不启动第二个，也不自动终止未知进程。已发送请求失败仍保持未知结果标记，绝不重放，不存明文 API key。

## 素材库 MCP 上传（0.2.8）
upload_asset / upload_own_asset 支持用 createId 和首个文件创建，或用 assetId + revision 为本人素材续版。只接受 fileName + contentBase64（解码最多 8 MiB），不读取路径或 URL。单条 MCP JSON 限 32 MiB；原始 HTTP 上传不变。

## core.llm 文本模式空回复可重试（当前契约，1.7.31）
core.llm 的 text 模式把 trim 后为空的模型回复判为失败，不把空字符串当作成功输出。显式配置 retries（0–2）时，空回复按原请求体重试，共用单步超时预算；每次重试写入不含正文与密钥的 warning，并提示再次调用可能再次计费。耗尽后步骤失败。JSON 输出解析失败仍不重试；HTTP 临时错误规则不变。机器契约 x-core-llm-retry v1 同步声明 retryableOutput。

## core.llm 524 边缘超时可重试（历史契约，1.7.30）
core.llm 的 capabilityConfig.retries（0–2，默认 0）现在把 HTTP 524 也视为明确的临时失败：与 408/429/500/502/503/504 一样，仅在显式配置 retries 时按原请求体重发，共享单步超时预算并记录可重试警告。524 是边缘节点等待源站超时，源站可能仍在生成；重发可能取回结果，也可能重复生成并重复计费。鉴权、其他 4xx、网络故障、本地超时与输出解析失败仍不重试。机器契约 x-core-llm-retry v1 的 retryableStatus 同步增加 524。

## 步骤级并发：任务同时推进，限制落在实际执行步骤（当前契约，1.7.29）
系统并发从「整条运行占池」改为「实际执行步骤占名额」：任务可以同时进入运行态并执行提示词等通用步骤，只有真正 GPU 步骤在 GPU 步骤池排队。canonical 字段 maxActiveGpuSteps / maxActiveGeneralSteps（默认 1–32）；环境变量 ZANE_MAX_ACTIVE_GPU_STEPS / ZANE_MAX_ACTIVE_GENERAL_STEPS 优先，旧名 ZANE_MAX_ACTIVE_RUNS / ZANE_MAX_ACTIVE_GENERAL_RUNS 回退。PostgreSQL 旧文档只有 maxActiveRuns/generalMaxActiveRuns 时按原数值读取为 GPU/通用步骤上限，不改写历史行；v2 写入同时保存 canonical 字段与同步旧字段，支持旧版本回滚。读响应中的 maxActiveRuns/generalMaxActiveRuns 只是已弃用别名，现在表示步骤数。
GPU 池分类按发布后能力与配置：ComfyUI、core.tela、core.audiocpp_tts、声明视频后处理的 core.code；远程 core.llm 即使模型名含 Qwen3 仍是通用步骤。permit 从取得名额并持久化 step.started / 逐项 running 记录开始，到本次 executeStep 返回结束；能力内部重试共用同一 permit，for_each 逐项重试与工作流级重试重新申请。每项独立申请，审核等待、跳过项与复用项不占名额。取消会中断等待且不写 startedAt；重启恢复 queued 运行后由调度器重新排队，不恢复内存 permit。调高即时放行等待步骤，调低不打断已取得名额的步骤。audio.cpp TTS 与 Tela、ComfyUI、视频后处理共享同一 GPU 互斥队列。
指标：activeRuns/queuedRuns/preparingRuns 是运行生命周期，gpuActiveSteps/gpuQueuedSteps/generalActiveSteps/generalQueuedSteps 是步骤资源计数；旧 active/queued/preparing 保留为运行计数别名，旧 comfyuiActive/comfyuiQueued/generalActive/generalQueued 保留为步骤计数别名。get_task_concurrency 格式为 zane-studio.task-concurrency/v2，applyPolicy=immediate_without_interrupting_active_steps。

## Tela 常驻 serve（当前契约，1.7.28）
Tela 设置新增 serveEnabled（默认 false）与 serveIdleFreeSeconds（默认 180，0 表示只由其他 GPU 步骤开始前显式释放）。开启后工作台懒启动一个只监听 127.0.0.1 的常驻 tela serve，ref2va、fl2va、image 三个角色共用；启动参数使用当前角色的已配置模型与模型根目录内的 LoRA 绝对路径，不依赖 Tela 默认 preset；切换角色先 /free。ComfyUI、audio.cpp TTS 和视频后处理开始前也会 /free。空闲计时器只在没有排队或运行任务时才释放显存，避免视频切 image 走远程 GPT 时中途释放 Tela；远程提示词/GPT 生图与本地 Tela 生图本身都不触发让渡。取消或超时会终止 serve，下一次 Tela 运行再冷启动；发送后失败保持未知结果语义，不自动重放。关闭开关后新运行回到 one-shot；进行中的 serve 渲染会完成后再停止进程，已发送结果仍按未知结果规则处理。

## 运行事件通知收敛（当前契约，1.7.25）
运行事件通知移除外部入站转发 POST /api/v1/hooks/relay、管理员自定义 relay 接口、relay 凭证配置与 relay_notification 工具。UI、HTTP 和 MCP 只保留运行事件聚合配置、平台适配、固定测试消息与投递统计。旧 PostgreSQL 配置中的 relay 字段可被兼容读取，但不再出现在读模型；下次保存会清理这些字段。机器契约升级为 x-notification-webhook v2。

## Hermes 集成移除（当前契约，1.7.24）
当前产品已移除 core.hermes、kind=hermes、Hermes Profile/catalog/feedback/audit/settings API 与 MCP 工具；旧 Hermes 发布快照不迁移、不再执行，历史运行与历史记录不改写。core.llm 始终通过直连模型提供商注册表执行，能力配置不再有 direct 开关，只使用 providerId/model；旧 direct 字段只忽略，不关闭直连，也没有网关回退路径。机器契约为 x-direct-llm v3。
通用 review redo 不接受模型反馈；系统问题使用 submit_system_feedback。feedbackHistory 只作为历史运行记录读取，不由当前操作写入。

## Tela CLI（1.7.23）
新增 core.tela 本地 H3 媒体步骤，以及管理员的配置、候选模型分页和环境检查工具。工作台使用 ComfyUI 模型根目录与本机 Tela CLI；生成走标准运行和媒体归档。

## 瓶颈观测（1.7.22）
新增管理员只读 get_bottleneck_report（HTTP GET /api/v1/maintenance/bottleneck-report，MCP 同名工具）：按 pool/provider 对已有运行、生命周期事件、当前队列与进程内通知失败做有界投影；默认24小时、上限168小时，超限明确 INVALID_BOTTLENECK_QUERY。queue=queued→started，execution=started→终态（事件缺失时用运行快照并注明来源），都是本地观测耗时，不代表上游 provider 延迟。少于2样本不给百分位，缺时间戳、未归属 provider、扫描上限与分组省略均显式计数；不读提示词/输入/输出、不写库、不调用上游。

## 目标导航（1.7.21）
新增只读发现 navigate_workbench（HTTP POST /api/v1/ai/navigation，MCP 同名工具）：按用户目标在现有操作目录里匹配有界的下一步，返回既有工具名、真实 effect/access 与短理由；不调用被推荐工具、不生成、不写库、不改变任何访问控制。未知目标返回空 tools 与可读的意图说明，不猜测工具名。普通用户入口先按 authenticated 过滤再匹配，管理员专属工具不会出现在用户结果里；仅 MCP 提供的 get_run_image/get_own_run_image 标 transport=mcp。完整说明仍读 get_workbench?detail=full 与各工具 schema。

## 执行/规格/内容/交付四层分离（1.7.20）
submit_run_critique 新增 scope=spec|content|delivery（默认 content）：spec 是尺寸/时长/可解码性等技术规格的通过/失败/未验证；content 是视觉/听觉/语义等人工或外部AI质检；delivery 是实际交付/落地证据（例如路径、哈希）的验收。旧记录没有 scope 时读取按 content 解释，不回写历史。get_run/get_own_run 的 receipt.quality 只投影本 run 每层最新一条（createdAt 倒序、ID 破同序）的 state/verdict/critiqueId/updatedAt 与 overall，不含 summary/findings/建议；缺失即 unverified，不推断通过。overall 保守汇总：任一适用层最新 fail→fail，否则任一 warn→warn，否则任一适用层缺失→unverified，全部 pass→pass；运行未终止或无输出时相应层 not_applicable。执行 status=completed 不再被当成规格/内容/交付通过；实际文件证据仍以媒体导出/落地回执为准。

## 权威运行回执 receipt（1.7.19）
get_own_run/get_run 在原详情上增加只读 `receipt`：固定 scene/version（历史缺失显式 unknown）、有界输入字段与素材 assetId/assetVersion 摘要、当前身份可用的输出/步骤/媒体选择器及 revision 语义、记录中的复用来源、状态与 nextAction。未知旧 locator 明确列出。回执不含输入值、提示词、路径或祖先内容，不生成/写库/新增数据库或端点；完整值仍用分页结果工具，媒体导出仍用 media-export revision。

## 单张媒体直接保存 media-file / land_run_media（1.7.18）
新增 GET /api/v1/{self/}runs/{runId}/media-file：先由 media-export 取得 revision，再按 outputKey+revision+mediaIndex（可选 stepId/itemIndex）直接返回单张归档图片或音频的原始字节，带 Content-Type/Content-Length/Content-Disposition/ETag/X-Media-Sha256，支持 HEAD；权限与 media-export 相同（本人身份+场景授权+归属，或管理员），视频仍用媒体导出ZIP。新增管理员 land_run_media（POST /api/v1/runs/{runId}/media-landing）：把同一单张图片/音频原子写入 local-export 根目录内的 target，target 必须在根内且扩展名与归档媒体一致；onConflict 默认 skip，相同内容重复提交返回 skipped_identical（幂等重试安全），内容不同时 skip 保留原文件并返回 skipped_existing、fail 409 LOCAL_EXPORT_TARGET_EXISTS、overwrite 原子替换；返回真实 path/mediaBytes/bytes/sha256/fileSha256/status。不生成、不调用模型、不下载远程媒体、不读取任意路径、不回显凭据。

## 运行图片读取 get_run_image / get_own_run_image（1.7.17）
MCP 新增两个纯读取的图片工具：get_run_image（管理员）与 get_own_run_image（当前身份，实时归属 + 场景授权）。它们直接返回 image 内容块，让 AI 能看到已完成运行里的单张归档图片，而不是只拿到文件地址。参数为 runId+outputKey+revision+mediaIndex（0..143，默认 0），可选 stepId/itemIndex；revision 必须先由 get_run_media_export/get_own_run_media_export 取得，服务端用同一个只读导出服务重新解析该媒体并复核 revision，归档变化返回 MEDIA_EXPORT_CHANGED。不接收任何路径或 URL、不调用模型、不生成媒体；索引越界或文件缺失 404，非图片输出 400 INVALID_RUN_IMAGE，单张超过 20MB 413，非 PNG/JPEG/WebP/GIF 的可解码格式转成显示用 WebP。对应 HTTP 端点 GET /api/v1/runs/{runId}/media-image 与 /api/v1/self/runs/{runId}/media-image，与 zip 导出同权限；图片块只用于查看，下载成片仍用媒体导出 ZIP。

## 系统 MCP 服务与 core.mcp_tool（1.7.17）
新增系统级 MCP 服务注册表：list_mcp_servers/get_mcp_server/create_mcp_server/update_mcp_server/delete_mcp_server/discover_mcp_tools，路径 /api/v1/settings/mcp-servers[/{serverId}] 与 /{serverId}/tools；UI 在「集成连接 → MCP 服务」。每个服务一条 revision 保护的 PostgreSQL 文档，只保存 URL 与可选 tokenEnv **环境变量名**，令牌值永不落库/回显/进日志；地址允许本机/内网（Magpie http://127.0.0.1:3425/mcp/magpie/image 可用），这是对 core.http_request “仅公网”限制的有意例外，core.http_request 本身不放宽。
工具发现只发 initialize/notifications/initialized/tools/list（Streamable HTTP，JSON 或 SSE），不调用工具、不生成、不计费。新增通用步骤 core.mcp_tool：选服务+工具，arguments JSON 模板引用步骤输入，referenceImages 把本次运行已归档图片写成 data URL/URL/路径；输出 result/text/images/task。Magpie 异步任务：generate_image 返回 id 时先写入运行归档，再用 generation_result 轮询同一 id；续跑复用同一任务与已完成结果，不重复生成；结果过期默认失败，regenerate 需显式开启。发送前先落盘“提交中”标记，写不进去就不发送；续跑（新 runId）继承来源运行的标记，遇到结果未知的标记默认阻止重发（MCP_SUBMIT_UNCERTAIN），只有 onTaskUnavailable=regenerate 才重新生成。结果图片只从服务同源或 imageHosts 白名单下载，不跟随重定向，单张≤20MB、最多16张、合计≤64MB；可选 connectionRevision 钉住配置时的服务 revision，变化时明确失败；tokenEnv 必须以 MCP_ 开头。只归档图片/文本结果，generate_video 明确失败（MCP_VIDEO_UNSUPPORTED）。

## 流程并发分池：ComfyUI 与非 ComfyUI 互不占位（1.7.16）
运行级并发上限拆成两池：`maxActiveRuns`（`ZANE_MAX_ACTIVE_RUNS`，默认 2）只限制执行工作流里含 ComfyUI 生成步骤的运行，新增 `generalMaxActiveRuns`（`ZANE_MAX_ACTIVE_GENERAL_RUNS`，默认 8）限制纯非 ComfyUI 的运行，均 1–32、与 maxActiveRuns 同一次 revision 保存（省略该字段时保持当前生效值）；旧保存文档没有该字段时回落到环境默认值，不迁移历史行。池满只影响对应池，另一池的排队任务照常开始；混合流程只要有一个 ComfyUI 步骤即计入 ComfyUI 池。判据只看执行工作流步骤（kind=comfyui、capabilityId=core.comfyui 或 comfyui.* 前缀、显式 comfyui 配置），不看场景名，for_each 不改变归类，core.code 内部自调 8188 不计。ComfyUI 步骤级 ZANE_COMFYUI_MAX_CONCURRENCY 与 for_each 的 maxConcurrency 仍独立生效。get_task_concurrency/get_system_metrics 的 active/queued 仍为两池合计，另加 comfyuiActive/comfyuiQueued/generalActive/generalQueued 与 generalMaxActiveRuns。

## 运行订阅按 run 回读（1.7.15）
新增只读工具 list_own_run_subscriptions（GET /api/v1/self/runs/{runId}/subscriptions）：按本人身份列出某次运行的全部订阅（含已取消，最新在前），每项带关注状态集合、revision、创建/取消时间与该订阅的通知派发摘要；唤醒后据此确认通知来源，未订阅过返回空数组。不返回接收地址、密钥、请求体或堆栈。

## 项目素材分类（1.7.14）
素材记录新增可选 project（trim 后最多160字符；缺失或空串表示未分类），不回填旧记录。管理员与本人目录均可按项目精确筛选，并将项目名纳入 q 搜索；新增只读项目目录工具返回去重项目和素材计数，按计数降序、名称升序，本人范围只统计本人未归档素材。上传、收藏和更新支持 project：省略时版本更新保留已有值，非空值覆盖，空串清空；管理端素材库可填写项目、选择项目筛选并在已有值中自动补全。

## 任务模块下线（1.7.13）
工作台的「任务」模块整体移除：/api/v1/tasks 的 8 个端点（列表、详情、创建、更新、确认、重跑单项、取消、删除）与对应 MCP 工具 list_tasks/get_task/create_task/update_task/confirm_task/rerun_task_item/cancel_task/delete_task 均不再存在，调用返回 404。批量出片改由代码子工程（场景包）承担——每个包在发布快照里声明自己的执行场景与页面。
名字相近但**语义未变**的两项保留：任务草稿（/api/v1/task-drafts，创作页输入历史）与流程任务并发（/api/v1/settings/task-concurrency，全系统运行队列的并发上限），端点、契约与前端入口都不变；库里已有的任务记录未删除，不迁移、不清理。
## 客户端直达服务与结果旁操作（1.7.12）
用户端去掉独立首页：登录后直接落在服务页，「今天想做什么」那一屏不再存在，顶部导航只剩「服务」和「作品」（账户与反馈仍是顶栏图标）。只被授权一个服务的账号会自动进入该服务的工作台——目录里只有一张卡时先点一次是多余的一步；点顶部「服务」仍能回到目录，而且不会再次自动跳转（自动进入只发生一次，否则用户退不出来）。原先首页上的「进行中」任务并入服务页，进去就能看到在跑的单。
工作台补两个结果旁的操作。「用这组参数」在结果区右上角与历史条每张缩略图下方都有：点击后把那次运行的原始输入就地填回左侧表单，不跳页、不重新打开服务、不提交。取值复用运行详情里同一份 reusableInputs 校验——只填当前发布版仍然声明且类型/选项/范围合法的字段，媒体复用固定的 assetId+assetVersion，字段被删或不再合法就丢弃并在提示里说明；与默认值合并，历史里没填的可选字段保持默认。填完仍走正常的预检、费用确认与提交，不影响计费与审核路径。
结果图可点开看原图：画布与作品页加载的是 w=512 预览（省流量），角标写「看原图」而不是像素尺寸（预览尺寸会让人误以为成品就是 512）；点开后按原始字节读取，顶栏显示真实像素与体积，并可下载原图。

## 服务页面：每个包一套自己的页面（1.7.11）
客户端此前所有服务共用一个骨架：左侧栏、通用卡片、同一张表单，看起来像后台管理系统。现在每个包可以在发布快照里声明自己的页面，用户打开服务时看到的是这个服务专属的整页（主视觉、卖点、作品示例、使用流程、说明、表单、产出、问答、结尾行动），顶部导航改为客户端式顶栏。
页面有两种骨架。`layout: "page"`（默认）是介绍型整页，由 presentation.page 的有序区块拼出来：hero（eyebrow/headline/subline/showcase≤8/actions≤3/align）、features（items≤12，title/detail/badge）、gallery（items≤24、columns 2|3|4）、steps（items≤12）、text（body 必填、空行分段）、form（每页最多 1 个，submitLabel/note）、results（emptyHint）、faq（items≤16）、cta（headline 必填、label、action）。
`layout: "workspace"` 是工具型工作台：左边控制栏（提示词、参考图、风格预设、价格与提交按钮），右边结果画布，结果常驻不滚走；提交后留在当前页原地轮询，出完图直接替换画布，不跳「作品」页，输入也不清空（方便改一句再生成）。底部可选最近几次产出的历史条（workspace.history，默认显示）。工作台自带表单与结果，此时 page 里不能再有 form/results 区块，重复会直接拒绝；文案在 workspace.title/subtitle/resultTitle/emptyHint 里给。**高频反复用的出图/改图类服务应该用工作台**，介绍页更适合第一次了解服务的人。
theme 支持 accent/accentSoft/heroFrom/heroTo（#RRGGBB）与 surface=light|dark；navLabel 是顶部导航短名；footer 是页脚说明与 http(s) 链接。
校验在保存/发布时完成：未知 type、重复 form、layout=workspace 仍配 form/results、layout 写错、必填缺失、超长文案、非法颜色一律 400 INVALID_PACKAGE_PRESENTATION 并指出第几个区块，不静默丢块（页面上少一块看不出来）；footer 里的非 http(s) 链接被丢弃。省略 page 的旧包按 hero+highlights 合成默认页（主视觉 → 卖点 → 表单 → 结果），不需要补配置；presentation 只影响展示，不改执行、定价与运行状态机，历史运行不受改版影响。
管理端场景包编辑新增「服务页面」区块：先选页面类型（介绍页/工作台），工作台可配标题、说明、结果区标题、空态与历史条；介绍页可增删排序区块并逐块编辑常用字段，另有整体 JSON 兜底。新建包默认带一个可发布页面。同一份配置也走 create_package_draft/update_package_draft 的 presentation 字段，用户面经 get_available_package 读到的是发布快照里的同一份内容。

## 服务运行原始输入与「再做一次」（1.7.10）
用户此前只能看到服务运行的进度与产出，看不到「这次到底提交了什么」，也没法在成功的一次基础上改几个参数重跑——只能回创建页从头填。现在运行详情新增「原始输入」页：字段与范围取该次运行固化的包发布快照、值取提交时快照，之后改版或重新发布都不会把历史显示成新字段；媒体只显示固定素材引用，不返回本机路径。
读取走 HTTP `GET /api/v1/self/package-runs/{packageRunId}/inputs` 与 MCP `get_own_package_run_inputs`，分页、省略标记（`valueOmitted`/`omissionReason`）、分段与媒体投影与单次运行的 `get_own_run_inputs` 完全一致（同一份投影实现，不复制第二套口径）。旧运行若发布版本已被清理，退回只列出实际提交的键，不伪造当前发布版的字段定义。
「再做一次」把原始输入带进创建页预填：只带该服务当前发布版仍然声明、且通过类型/选项校验的字段，其余丢弃并明确提示；媒体固定引用直接复用同一素材版本，不重新上传也不复制文件。预填后仍走正常的 prepare 预检与确认，不跳过计费与审核；提交是新的一次运行，不改写来源运行。

## 运行日志可读性（1.7.9）
管理端「运行日志」此前每行只有时间、等级和事件名，展开后是一整条 JSON.stringify(fields)：内容其实是全的，但读不出「谁、做了什么、结果如何」。现在每条日志显示中文事件名、事件分类（接口/运行/步骤/模型/ComfyUI/场景包/权限/看门狗等）和一行摘要，下面一行是关键事实标签（请求方法与路径、状态码、错误码、运行/场景/步骤、耗时）；展开后按重要性逐项列出字段（错误字段最前，对象/数组格式化），可复制单字段、复制整条或直接「只看这次运行 / 只看这个场景」。运维日志的 JSON 行同样结构化，非 JSON 行保留原文，并可切回原始文本。
错误信息此前不可定位：http.error 只记 requestId、status 与原因，页面上只能看到「HTTP 401」，不知道是哪个接口。现在 http.error 记录 method、path、status、code 与原始原因（req.path 不含查询串，签名参数不会进日志）；页面把失败条目标红、单独一行显示完整原因，页头汇总本页失败条数并可一键「只看警告与错误」。对升级前的历史条目，页面用同窗口内相同 requestId 的 http.request 关联出方法与路径；关联不到时留空而不是猜。
日志窗口里 90% 是成功心跳与完全相同的重复失败：实测 361 条中 183 条是轮询请求，同一个 403 重复 17 次。现在顶部先给计数（失败/业务事件/轮询），失败按原因聚合，心跳折成 ×N。
更根本的改动是正文：每行改成一句中文说清「发生了什么」，接口路径、requestId、字段名与事件名默认不进正文，收进展开后的「技术信息」折叠区；纯接口调用默认不请求（服务端新增 excludeEvent 排除前缀），需要时再显示。实测同一窗口从 50 行难以理解的接口记录变成 3 行可读内容。展开详情仍保留同请求全部记录、运行上下文与前后日志。
配套补了内容侧缺口：运行执行把步骤生命周期写入同一进程内缓冲（step.started/completed/failed/skipped/cancelled 与 step.item.*，含 runId、stepId、stepName、capabilityId、itemIndex、durationMs、error、warningCount）。此前按 runId 过滤一次运行只有排队与完成两条，看不出卡在哪一步。这些条目是观察面，不参与状态机；服务端日志契约（get_system_logs/get_ops_log 的参数、筛选、游标与脱敏）完全不变，中文名与摘要是页面派生。

## 运行事件通知 Webhook（1.7.7）
新增管理员单例「运行事件通知」：把选中的运行事件聚合后转发到 Discord 等平台 Webhook，让值班人不盯页面也能知道任务完成、失败、等待审核或已中断。配置走 UI「集成连接 → 运行事件通知」、HTTP GET/PATCH /api/v1/settings/notification-webhook 与 MCP get_notification_webhook / update_notification_webhook，三处共用同一 PostgreSQL 单例与 revision 保护；新增 test_notification_webhook 按当前平台适配器发一条固定测试消息。
事件是白名单而非全量：run.queued、run.started、run.waiting、run.completed、run.failed、run.cancelled、run.stale、step.failed、step.completed_with_errors、review.approve、review.redo；默认只选等待审核、完成、失败、取消与中断。run.checkpoint、step.started 与逐项 started 永不转发——它们量大且不改变人要做什么。
聚合窗口 aggregateSeconds 取 5–300（默认 30）：窗口内事件合并为一条消息，每消息最多 10 个事件，正文上限取全局 1900 与平台上限的较小值，超限明确追加「…（已截断）」。
中间层把「聚合」与「平台适配」分开：聚合层只产出统一文本与事件数组，平台差异集中在 domain/notificationFormats.ts 的适配器，换平台不需要改聚合与投递逻辑。当前适配器：discord = {content, allowed_mentions:{parse:[]}}（@everyone/@here 不会触发，1900 字）；slack = {text, unfurl_links:false, unfurl_media:false}（2900）；feishu = {msg_type:"text", content:{text}}（3500）；generic = {source,text,events[]}（1900，自建接收端可拿结构化事件）。get_notification_webhook 的 formats 返回各平台 id/label/maxChars，供界面与 AI 直接渲染选项。
投递是运行状态机的旁路：RunService 的 publish 在通知订阅者之前调用 observe，只做白名单过滤与内存入队（同步、无 I/O），抛错也只记 run.event_observer_failed，不影响运行。真正发送在窗口到期后异步进行：单条消息最多 2 次尝试，仅网络失败、超时、429 与 5xx 重试；429 按 Retry-After 头（秒）或响应体 retry_after（秒，可为小数）退避，上限 5 秒，避免平台限流被无脑重试放大。失败批不重排队，本轮剩余事件丢弃并计入 failedMessages/droppedEvents，lastError 保存脱敏摘要。队列上限 200，超出丢最旧；进程重启后未发送事件丢失，不落库、不建旁路数据库。停机时最多等 3 秒做一次尽力投递。
地址安全：Webhook 地址通常含平台 token，明文存本机 PostgreSQL，**读接口只回 urlMasked**（保留协议与主机，路径末段与查询值只留末 4 位），明文不进日志、运行记录、运行输入、发布快照或导出清单。url 三态（省略=保持、空串=清除、非空=替换）；启用要求已有地址且至少 1 个事件，清空地址同时关闭转发。保存、启用、读取都不发送、不调用模型、不计费；只有 test_notification_webhook 会立即出网，失败返回 sent:false 而不是抛错。机器契约 x-notification-webhook v1，手册 §10.4。
入站转发（同版本补入）：新增 POST /api/v1/hooks/relay，让**别的系统**把一条文本交给工作台、由工作台转发到已配置目标——工作台是中间层，调用方不需要工作台账号。鉴权是管理员生成的 relay token（24–200 位，常量时间比较），该路由刻意不挂管理员身份中间件；目标地址与平台格式只来自服务端配置，请求体不能指定目标，因此它不是开放转发代理。未启用返回 404 RELAY_NOT_ENABLED（不暴露路径存在性），凭证错误 401 RELAY_TOKEN_INVALID，正文为空 400 INVALID_RELAY_MESSAGE。与运行事件通知不同，入站转发**同步**返回回执 {relayed,status,target,chars,truncated,attemptedAt,error?}，不聚合不排队；正文按平台上限截断并标记，目标拒绝返回 relayed:false 而非抛错，工作台不重放。relayToken 三态（省略=保持、空串=清除并关闭、非空=替换），启用要求目标地址已配置；管理员也可用 relay_notification 发同样内容而不需要 relay token。统计进 delivery.relayedMessages/relayedFailed/lastRelayAt。
入站转发兜底（同版本补入）：外部调用方的形状不可控，严格要求 {text} 会把纯文本、别家 webhook 载荷全部拒掉。现在路由自带宽松 body 解析（不依赖全局 express.json，纯文本请求不再被判 400）：text/plain 原样转发并保留换行；任意 JSON 按常见字段名提取（text/content/message/msg/body/payload/summary/description/alert，递归 data/payload/content 一层），title/subject 作为首行加粗；飞书 {msg_type,content:{text}}、Slack/Discord 形状、urlencoded 表单都能接住；结构不认识时把整个对象序列化成正文而不是拒收；声明 JSON 但语法坏掉时按纯文本转发。只有「什么都提取不出」或正文字段显式为空白才 400，且错误消息说明是空内容而不是格式不符。请求体里的 url/target 等字段一律忽略：目标永远来自服务端配置。单条正文上限从 4000 放宽到 20000 字符，超出按目标平台上限截断（回执 truncated:true）而不是拒绝。

## 卡即身份：作废即停用（1.7.8）
作废卡密不再只是「卡失效」：兑换人失去最后一枚有效卡时账户自动停用并失效会话（suspendedUsers 列出被停用者）。
管理端收敛：用户管理移除「可使用场景」授权，积分页移除未生效的调账卡片。

## 已兑换卡密可作废并收回积分（1.7.6）
此前已兑换的码不能作废，退款只能走 adjust_user_credits 手工调账。现在已兑换的码也可作废：默认 reclaim=true，作废与收回同一事务，按面值从兑换人账户扣回并写 cdk_refund 流水；余额不足不阻止作废：扣到余额为 0 为止，未收回的差额在 shortfall（整批还有逐张的 partial）里如实返回，永不出现负余额，也不需要先充值。整批默认 includeRedeemed=true；reclaim=false 只作废不退分。

## 积分精度：厘整数运算与两位小数校验（1.7.5）
此前积分在「厘」整数与浮点分之间混用：计划价与包级定价直接做 `units × credits` 浮点乘加（0.05×3 得 0.15000000000000002），余额直接 `balance − reserved` 相减（0.3−0.05 得 0.24999999999999997），对账合计直接累加分数；调账响应的 `entry.delta/balanceAfter` 还把库里的厘当成分返回（0.05 分显示成 5）。「最多两位小数」的旧判据也会放行 0.145 与 1.005，随后静默截断成 0.14/1.00。
现在金额运算只在整数厘域进行，`backend/domains/credits/units.py` 是唯一换算入口：场景定价、包级定价与逐项计费、账本读写、余额与 available、对账合计、结算与退款都先归整到厘，只在接口、日志与界面边界换算成分并固定两位小数。两位小数判据改为「乘 100 后离整数不超过浮点噪声」：0.145/1.005 在写入前被拒绝而不是四舍五入成另一个价格，场景 pricing 的 base 与单价、包定价、卡密面值共用同一判据。响应契约里 balance/reserved/available/delta/balanceAfter/faceValue/costPlan.total/charged/refunded 从 integer 改为 number（multipleOf 0.01）——它们本来就是两位小数金额。旧数据无需迁移：库里一直是厘整数，只是读出与计算路径不再丢精度。

## core.llm 技能文本引用（1.7.4）
core.llm 新增可选配置 capabilityConfig.skillRef：按 input.<本步骤输入key> / step.<步骤id>.outputs.<输出key>（可带 JSON 路径，多个用换行或逗号分隔）引用一段文本作为**系统指令正文**，典型是 core.code 用 fileAccess 读出的 SKILL.md 正文——多个场景共用一份技能文件，改文件即改下一次运行。技能文本原样发送（不剥 frontmatter、不裁剪），与 systemPrompt 同时填写时固定文本在前合成同一条 system 消息，两者都为空时不发送（与改造前逐字节一致）。引用写法非法在校验/预检阶段失败，目标不存在或指向媒体则在请求前失败，解析为空时继续执行并记录步骤警告。技能文本不进发布快照，换文件不需重新发布；运行记录仍保存当次实际发送的提示词与回复。机器契约 x-llm-step v1 同步更新。

## 卡密明细、明文回读与整批作废（1.7.3）
此前管理端只有 list_redeem_batches（批次计数）与 void_redeem_code（单张作废）：看得到「未用 3 张」，却拿不到任何一张码的 codeId，单张作废在界面上无法触达。新增 list_redeem_codes（GET /api/v1/redeem-batches/{batchId}/codes）返回逐张 codeId、完整明文、状态、面值与兑换人/时间，批次不存在 404 REDEEM_BATCH_NOT_FOUND。
明文存储口径变更：卡密明文现在写入本机 PostgreSQL（新增 code_plain 列，启动时自动迁移），管理员可随时回读与导出，不再依赖创建响应的一次性交付；sha256 哈希与末四位继续保留，兑换校验仍走哈希。明文只在管理员读接口出现，不进用户端、日志、运行记录或发布快照。升级前创建的旧批次没有该列值，读接口返回 recoverable=false 并省略 code，明确标注只能作废重发，不伪造也不回空串。
新增 void_redeem_batch（POST /api/v1/redeem-batches/{batchId}/void）：只把该批 status=unused 的码置为 void，返回本次真正作废的张数与最新计数；已兑换的保持已兑换、余额不回滚——要回收余额必须走 adjust_user_credits。它不是「撤销整批」，重复调用幂等（第二次作废 0 张）。管理端把积分与卡密拆成独立导航页：批次可展开逐张明细（完整卡密、复制、整批导出 .txt）、单张作废、整批作废未使用，调账与账本对账仍在同页。
发码改为**幂等**：同一 batchId 重复提交直接返回既有批次与它的卡密明文，不再返回 409 REDEEM_BATCH_EXISTS。**新建与重复回执都返回 HTTP 200**，只用响应体 created 区分（true=本次新建，false=原批次），不靠状态码分流。这样回执丢失后重试、或在同一页面连点两次，都得到同一份结果而不会多建批次；参数与既有批次不一致时仍以原批次为准，并在 warning 里点名差异。管理端相应在创建成功后轮换新的批次ID，失败重试才沿用原ID。

## 运行记录搜索与 H3 工作流帧率连接自愈（1.7.2）
list_runs 与 list_own_runs 新增可选 q（最长 200 字符）：按字面匹配运行标题、流程名、场景 ID、运行编号、错误与提交人（登录名与显示名），并把分页结果限定在该关键字内；% 与 _ 会被转义为普通字符，不会被当成通配符，因此搜「100%」不会匹配任意内容。管理端在服务端补齐 submitter 快照后参与同一匹配。关键字与 status/sceneId 一起决定结果集。
分页游标现在绑定筛选条件：管理端游标记录 q/status/sceneId，本人端游标记录 q 与归属用户。换筛选条件后继续用旧游标会返回 400（管理端 INVALID_RUN_CURSOR、本人端 INVALID_ACCESS_CURSOR），必须重读第一页；这样不会把两次不同查询的页拼成一份看似连续、实际漏读或重读的列表。未带筛选的旧游标仍然可用。
H3 长视频修复：ComfyUI 新版前端重新保存画布时会按当前节点 schema 重建输入槽，把旧版 VHS_VideoCombine 的 frame_rate 从可连线输入降为纯控件。重存后有两种退化形态——槽位与控件值一并消失，或槽位保留但未连线、只剩一个标量控件值（默认 8，与 H3 实际的 24fps 不符）。两种「没有真实连线」的形态都会在提交前按原设计意图补接到 H3LVUnified 的 fps 输出（帧率权威始终来自一体化节点），不再直接失败。若 frame_rate 已连到别处，或 audio/filename_prefix/length 未接、save_output 未开启，报错会逐条点名是哪一条连接有问题，不再只给一句笼统提示。自愈只补 frame_rate 这一条，不会掩盖工作流被改动的其它部分。

## for_each 逐项瞬时重试（1.7.1）
此前 for_each 步骤没有任何逐项重试：一次上游瞬时抖动（流式空闲超时、429、连接被重置）就让该项失败，配合 onError=stop 直接把整条流水线打断——而实际损失往往只是其中一项。新增两个可选 execution 字段（仅 mode=for_each）：itemRetries=0–3（默认 0）与 itemRetryDelaySeconds=0–60（默认 5，指数退避、上限 60）。省略两者时行为与改动前逐字节一致，已发布快照与历史运行不受影响。
只重试瞬时类，且按错误类型判类而不是匹配文案：Hermes HTTP 408/429/5xx、网络/套接字中断、请求超时（HermesTransientError），以及上游半途断流导致的输出解析失败（HermesOutputParseError.transient，例如「残段 + 从头重出」被截断的形态）。鉴权 401/403、参数/校验、schema/契约不符、业务 4xx、取消（AbortSignal）、直连模型提供商与 ComfyUI 失败都是确定性失败，一律不重试——重发只会重复计费并再次失败。
重试发生在单项内部：项序、reviewAfterItems 调度屏障、iteration.previous/hasPrevious/index 与 carry「连续完成前缀复用」边界都不改变。每次重试在该项 warnings 追加一条可见记录（第几项第几次尝试、原因、等待秒数、最多重试次数，并写明重试会再次调用模型、可能再次计费）；等待使用可中断延时，取消运行会立刻打断等待且不再发起下一次尝试；重试耗尽后走原来未改动的 onError=stop/carry 失败路径，item.error 取最后一次失败原因。成功重试后会清掉上一次尝试残留的 agentResponse/error，不留半截证据。
校验口径：负数、小数、超过上限、非数字，或把这两个字段用在非 for_each 步骤上，在 validate_scene_draft/prepare_scene/submit_scene 返回 400 INVALID_WORKFLOW，不静默回退（配错的重试次数会直接改变成本）。机器契约见 OpenAPI x-for-each-item-retry v1。

## 场景包（1.7.0）
新增场景包：用户面的产品单元，场景降级为包内部件。包草稿=包级输入+有序组件项，每项固定 sceneId+versionId 并声明输入绑定（input/literal/previous，previous 支持 selection all/item）；创建与更新校验项ID唯一、只引用更早项、组件已发布、必填输入已绑定或被默认值覆盖。发布把组件发布版内嵌成自包含快照并固化定价，publicationId 对账不重复发布；组件场景之后改版或删除不影响已发布的包。运行=父协调器+N 个普通子运行：submit_own_package 一次预扣全部上限价（包级资金，子运行不各自扣费），逐项串行提交，复用现有队列/审核/续跑/归档与媒体权限，不新建状态机。confirmAfter 项完成后包运行与该项都进入 waiting_confirm：approve 继续剩余项、redo 重跑本项，已确认前段不重复生成。包级结算按已完成项计费并退还差额。授权单元为 packageIds（set_user_package_access），组件场景无需单独授权。新增工具：list_available_packages、get_available_package、prepare_own_package、submit_own_package、list_own_package_runs、get_own_package_run、confirm_own_package_item、cancel_own_package_run（用户面）与 list_package_drafts、get_package_draft、create_package_draft、update_package_draft、publish_package、set_user_package_access（管理员）。契约 x-packages v1，见手册 §13。

## 积分与卡密（SaaS 计费）（1.6.0）
新增用户面积分账本与卡密兑换（contract x-credits v1，见手册 §12）。定价写在场景草稿 scene.pricing 并随发布快照固化：只能给会调外部服务的步骤定价，per_call 按次、per_item 按成功项（前序来源必须声明 maxItems 作为上限）。提交按上限预扣（402 CREDIT_INSUFFICIENT 不进入队列），终态按实际成功产出结算并退还差额，charged 永不超过预扣、永不补扣；复用步骤与逐项不重复计费。账本 credit_entries 为 append-only 流水、余额为其物化值同事务更新，幂等键 run_reserve:<runId>/run_settle:<runId> 保证响应丢失后按同一 runId 对账不重复扣费。新增工具 get_own_credits、list_own_credit_entries、redeem_own_code（用户面）与 list_redeem_batches、create_redeem_batch（明文只返回一次）、void_redeem_code、adjust_user_credits（管理员）。卡密明文不落库（sha256+末四位），他人已用/不存在/作废统一拒绝以防枚举。新增单账户在跑上限 ZANE_MAX_ACTIVE_RUNS_PER_USER（默认 0=不限制，超出 429 USER_RUN_LIMIT_REACHED）。自助注册默认关闭，ZANE_SELF_SIGNUP=true 才开放，注册账号空场景授权、赠送由 ZANE_SIGNUP_GRANT_CREDITS 控制。管理员运行不计费；历史运行无定价记录不补扣。

## 步骤级 Agent 反馈（带上下文、不重做）（1.5.46）
此前把意见交给模型只有一条路：反馈重做（preview_rerun/rerun 的 changes.feedback、review_run redo 的 feedback）——它会带着反馈重新执行这一步并把新结果写进运行，也会因为这样的重做而重新调用模型、可能重复计费。「只想先问一次、看完再决定要不要重做」过去只能靠人把上下文抄进提示词，或者先付一次重做的钱。
新增 request_step_agent_feedback（POST /api/v1/runs/{runId}/steps/{stepId}/feedback，仅管理员，MCP 工具同名，机器契约 x-step-agent-feedback v1）：把 message（与重做链路共用同一上限 10000 字）与可选 context{artifact,observation,expectation,constraints} 连同**执行期上下文**交给该步骤原本调用的 Agent 一次，返回原文与按该步骤输出契约解析的 outputs。
「执行期上下文」是按运行快照真实重建的，不是重新读一遍运行记录里的外部化值：解析后的步骤输入（媒体包回 runtime 形态）、上游步骤结果、for_each 的逐项来源项与 iteration.item、被修订的原结果、以及该步骤当时的 hermesProfile/hermesProvider/hermesModel 与附件构造路径。因此同一条反馈在这里与在重做链路里会得到一致的结果范围；提示词其余部分（含本机归档媒体路径）不返回。
边界：**不重做**——不排队、不新建运行、不写运行记录、不改场景、不发布、不生成媒体，runId/状态/revision 都不变；也不写入 feedbackHistory，所以不影响之后的续跑。会真实调用模型、可能计费、一次请求不自动重试；解析或输出校验失败返回 502 STEP_FEEDBACK_AGENT_FAILED 并带一段有界原文（不写入任何记录）；响应丢失时本操作没有可对账的记录，核实后由操作者自行决定是否重发（会再次计费）。要采纳修订仍必须显式走反馈重做链路。
与重做链路共用同一份反馈校验与长度上限：目标必须是运行快照里真实存在的 Hermes 步骤，逐项反馈只接受该项已完成且有输出的结果，整步反馈接受任意已完成的项；不满足时返回与重做链路相同的 400 INVALID_FEEDBACK，其余为 STEP_FEEDBACK_STEP_NOT_FOUND（步骤不存在）、STEP_FEEDBACK_STEP_KIND（不是 Hermes 步骤）、STEP_FEEDBACK_CONTEXT_UNAVAILABLE（上游结果缺失导致上下文重建不了）。

## 任务草稿允许缺必填（1.5.45）
任务草稿的保存与确认分成两道校验：create_task/update_task 只校验输入类型、选项、数字范围与固定素材版本/文件，不再要求必填已填；confirm_task 在冻结之前整体判一次必填，仍缺的项直接返回 400 TASK_ITEMS_INCOMPLETE（details.items 逐项给出 itemId/label/message），**不冻结、不提交、不计费**，补齐后用 update_task 保存同一任务再确认。
原因：确认是单向冻结，冻结后任务项不能再改、只能单项重跑，缺必填的项会永远提交不上去；而「一个项目连续出几十张图」的真实录入手顺是先导 CSV、先占行，素材随后补。此前创建时就拒绝缺必填，等于强迫先备齐素材才能存进度。
边界不变：场景 ID、发布版本 ID 仍必填且必须是已发布版；填了的值的类型/选项/范围照旧逐项校验并指出第几项；保存草稿仍然不发布、不生成、不提交运行。已确认的任务依旧拒绝编辑（TASK_ALREADY_CONFIRMED）。
按场景输入契约预检（prepare_scene、prepare_own_scene、提交运行）**一律仍要求必填已填**，只有任务草稿走宽松口径；管理端任务页相应调整：保存草稿只拦「没选场景/发布版」和「契约未读出」，必填在点「确认并批量提交」时按行标出并拦下。

## AI 契约瘦身：工具说明与 OpenAPI 错误矩阵去重（1.5.44）
工具目录与 OpenAPI 的**信息量不变，只去掉重复**。此前每次 MCP 会话固定下发的工具元数据把同一批长文写了两遍（工具说明与 schema 字段说明同在一份 tools/list 里），改一处要改两处、还容易漂移。
工具说明（tools/list 与 docs/ai-tools.md 同源）只保留**调用前就得知道的事实**：用途与路由、前置条件（先保存哪个ID、用哪个revision）、副作用与费用、冲突/丢失回执的恢复方式、机器契约名（x-* 与手册节号）。字段级语义留在 schema 的 `.describe()`——它与工具说明在同一份 tools/list 里下发，且紧跟对应参数；长篇理由留在手册正文与本节。单条上限 900 字节由 contract.test.ts 把关。没有任何操作的名字、路径、方法、effect、权限或 schema 发生变化。
OpenAPI 错误矩阵改为按组件复用：400/401/403/404/409/413/429/500/503 原本每个操作各内联一份，现在只在 `components.responses` 定义一次、各操作 `$ref` 引用；提供商创建的重复ID语义单独占 `ProviderAlreadyExists` 组件。语义逐字不变（契约测试递归解析所有 `$ref`，未解析即失败）。
新增 MCP 资源 `zane://openapi/index`：只给契约版本、`x-*` 机器契约键与逐路径操作事实（方法/operationId/副作用/权限/是否MCP工具），用于导航；完整文档仍在 `zane://openapi`（HTTP 为 /api/v1/ai/openapi.json），只在确实需要逐操作请求/响应schema时读取。手册与 MCP 会话说明都不再暗示要整份载入会话。
常量插值：`anthropic-version` 只在 backend/domains/settings/system_service.py 定义一次，手册散文改为插值引用；Python 契约测试新增门禁，阻止它被重新写成字面量。

## 操作手册伞式目录与分节资源（1.5.43）
会话级 zane://guide 从「整本手册」改为伞式目录：默认只返回目录（契约版本、读取方式、四条最小铁律，以及分节目录表——节号、标题、子节、字节数、读取入口）。正文按节读取：MCP 用 zane://guide/<节号>（如 zane://guide/9、zane://guide/10.2），HTTP 用 GET /api/v1/ai/guide?detail=<节号>。
detail 取值：index 与 handbook（旧默认值）都返回目录；full 返回「目录 + 全部正文 + 历史变更记录」；changelog 仍是历史小节。未知 detail 现在明确返回 400 INVALID_AI_REQUEST，不再静默降级成别的内容。会话级上下文成本从约 60KB 降到约 3.3KB。
分节由手册正文自身派生，不新增第二份源文本：「## 」为节、「### 」为子节；节号取标题前导编号（"9." → "9"、"10.2 日志查看" → "10.2"），无编号子节按父节顺序编号（父节 1 的第一个子节是 1.1）；节号冲突在模块加载时直接报错，不静默改名。父节正文完整包含其子节，读父节号即是该主题整节、读子节号只拿该子节；正文一个字符都没有改写，docs/ai-operator.md 仍是「目录 + 全部正文」的同源快照。
MCP 客户端在 resources/list 里能直接看到每个分节资源（zane://guide/1 … zane://guide/11，含子节），不需要靠模板猜地址；普通用户入口下分节资源与 zane://guide 一样只返回用户手册，不泄露管理员手册。预算检查从单一「手册 ≤ 60000 字节」改为目录、整本手册、各节分别设上限，避免再靠搬走历史小节压总体积。

## 任务质检通道与第三方质检员（1.5.42）
新增仅管理员的任务质检通道（机器契约 x-run-quality v1），把「审一次运行的质量」从排障里分出来，不新增执行器、不改运行状态机、不影响用户入口。
get_run_audit（GET /api/v1/runs/{runId}/audit）：只读证据包。运行身份与固定发布版本、血缘、pendingReview、脱敏且受字节预算的输入值、逐步状态/真实用时/警告/逐项计数/输出元数据，以及该步骤实际发出的提示词与解析失败时才保存的原始回复。提示词与回复按 promptLimit（默认2000、最大8000码点）截断并有整包硬预算，for_each 只内联前 itemSample 项；省略项显式标记并给出续读动作。输出值一律不内联。
submit_run_critique / list_run_critiques / get_run_critique / update_run_critique：结构化质检意见保存在服务端 PostgreSQL（run-critiques 集合），字段为 verdict(pass|warn|fail)、可选 score(0–100)、summary、findings(severity/category/evidence/stepId/itemIndex)、recommendations、reviewer、source(manual|agent|hermes)、model 与状态。critiqueId 预生成、重复返回409 RUN_CRITIQUE_ALREADY_EXISTS；状态机 open→accepted|dismissed、accepted→fixed|dismissed、dismissed|fixed→open，revision 冲突返回409。source=hermes 只能由直连评审写入。
audit_run_with_hermes（POST /api/v1/runs/{runId}/audit/hermes）：直连工作台已启用的 Hermes Profile 做第三方评审，可能计费、一次请求不自动重试。固定提示词 + 固定输出契约（verdict/score/summary/findings/recommendations），按既有严格 JSON 解析与逐字段校验（枚举、0–100整数分、步骤存在性、长度上限）；不符即502 RUN_AUDIT_INVALID_OUTPUT 且不写入记录。成功后写一条 source=hermes 的意见。响应丢失用同一 critiqueId 对账，不换 ID 重投。
边界：全部仅管理员、不进入用户专用入口；质检意见不注入 Agent 提示词、不自动重跑、不发布、不代表用户反馈（用户问题仍走 submit_system_feedback）。

## 循环内确认点与并发引用（1.5.41）
for_each 步骤新增两个可选 execution 字段；仍只用基础步骤组合，不新增场景专用执行器，未声明它们的 for_each、已发布快照与历史运行行为逐字节不变。
execution.reviewAfterItems=N（仅 mode=for_each）：「先出 2 张确认、再出剩余」不再需要把批次拆成两个步骤。它是**调度屏障**——第 N 项完成前不派发第 N 项及其后的项，因此 pendingReview（scope=batch_items、afterItems=N）出现时恰好完成 N 项，并发不会越过该点；该步骤保持 running（不是 completed），剩余项等待确认。approve 复用已完成的前 N 项继续剩余项、不再在该点暂停；redo 只重做截至该点的这一段并再次暂停（新 reviewId）；两种动作都不重复生成已确认的前段，也仍不支持 outputs 编辑（逐项步骤只能退回重做）。它与步骤结尾的 review.enabled 相互独立、可同时配置，确认说明沿用 review.instruction。N 不小于遍历项数时不触发，并在步骤 warnings 记录「审核点第 N 项未触发」；onError=stop 或 carry 出现失败时按原失败路径处理，不伪装成确认点。
execution.maxConcurrencyRef=input.<key>：并发取自本场景已声明的 number 输入，与静态 maxConcurrency 互斥、与 carry 互斥（carry 恒串行）。留空表示**不限制**——取 32，再受 ComfyUI 全局并发预算 ZANE_COMFYUI_MAX_CONCURRENCY 与任务级 ZANE_MAX_ACTIVE_RUNS 约束；0、负数、小数、超过 32 或非数字在 validate_scene_draft/prepare_scene/submit_scene 返回 400 INVALID_ITERATION_CONCURRENCY，不在运行中途静默回退成串行。生效并发恒取 min(解析值, 本次遍历项数)；并发引用在预检与提交期各解析校验一次，配置、预检、发布都不调用模型、不生成、不计费。
配套契约：pendingReview 增加 scope（step|batch_items）与 afterItems；prepare_scene/get_scene 的 reviewSteps 同时列出步骤边界审核（once/batch）与循环内确认点（batch_checkpoint + afterItems）。历史运行不补写这两个字段，按省略解读为原步骤边界审核。已批准的确认点不会被重复拦：approve 后继续剩余项、以及复用该段结果的局部重做/续跑都不再暂停；重新生成该段（整步退回重做或整批 rerun）会再次经过同一个确认点——重新生成的前段需要重新确认，取消运行后续跑也会停回未批准的确认点。

## core.llm 直连多提供商注册表（1.5.40）
1.5.39 的直连设置是一个系统单例（固定文档 direct-llm，字段 enabled/baseUrl/apiKeyEnv/model，只能配一个 OpenAI 兼容端点和一个模型）。1.5.40 把它改成**提供商注册表**：可以配置多个提供商，每个提供商下可以配置多个模型，并且可以向上游查询可用模型辅助填写；core.llm 不再关联 Hermes Profile，选提供商 + 选模型即可。
数据模型：每个提供商是 @zane-system/settings 集合里一条独立文档，文档 ID 为 direct-llm-provider:<providerId>，字段 providerId/name/protocol/baseUrl/apiKey/apiKeyEnv/models/modelsFetchedAt/enabled/revision。protocol 枚举 openai-chat | anthropic。**每个提供商各自 revision 保护**，所以编辑一个提供商不会让另一个提供商的写入误冲突；create 重复 providerId 返回 409 PROVIDER_ALREADY_EXISTS，update/delete/查询模型用旧 revision 返回 409 RESOURCE_REVISION_CONFLICT，列表分页游标变化返回 409 DIRECT_LLM_PROVIDER_PAGE_CHANGED。
密钥口径（本次改动，按用户明确要求）：`apiKey` 支持在页面上**直接填写**，并**以明文保存在本机 PostgreSQL**——用户在被说明三种存法（独立文件 / 主密钥加密入库 / 明文入库）及其风险后明确选择了明文入库。请自行保护数据目录、数据库副本与备份：能读到该文件的人就能读到密钥。护栏不因此省略：读接口（list/get）**永不回显明文**，只返回 credential.configured、credential.source、credential.apiKeyMasked（末尾 4 位）与 hasApiKey；明文不进入日志与进程内日志缓冲（observability/logRedaction 对 apiKey/secret 字段整值替换）、不进入运行记录与运行输入归档（inputs/input.json、runtime.json）、不进入步骤结果与错误消息（上游原样回显的密钥会被显式抹掉）、不进入场景发布快照（快照只存步骤的 providerId/model）以及任何导出/媒体归档清单。apiKeyEnv 保留为**兼容回退**：apiKey 为空时从工作台服务进程环境读它的值，只保存变量名。写入的密钥字段是三态：**省略=保持已保存的密钥**（只改名称或地址不会清空它）、显式空串=清除、非空字符串=替换。1.5.39 的单例从来只存环境变量名，因此迁移出来的默认提供商没有明文密钥字段。
协议适配：openai-chat = POST <baseUrl>/chat/completions，Authorization: Bearer <环境变量值>，body {model,messages,stream:false}，读 choices[0].message.content；anthropic = POST <baseUrl>/messages，x-api-key + anthropic-version 2023-06-01，body {model,max_tokens:4096,system:<顶层字段>,messages}，读 content[] 中全部 type:text 块并拼接。图片按协议分别映射（OpenAI 的 image_url data URL / Anthropic 的 base64 source 块），复用既有抽帧、压缩与 10MB 内联预算，不新增编码。地址允许本机/内网/回环（对「仅公网」限制的有意例外），拒绝内嵌凭证、查询串、片段与非 http(s)。超时沿用单步超时，不自动重试。
模型目录：query_direct_llm_models 按协议 GET <baseUrl>/models，成功后把上游 data[].id 与已有 models 合并去重（上游顺序优先）写回同一文档并更新 modelsFetchedAt；手填的模型永不丢失，上游真正返回空数组也不会清空本地列表。失败必须明确报错——401/403 报认证失败，404/405/501 或信封不可识别报「该协议不支持列模型」，其它带上游状态码与脱敏摘要——**绝不用空列表冒充成功**，也不写坏缓存。查询会真实访问该提供商一次，但只发 GET，不调用模型、不产生生成费用。
core.llm 步骤：capabilityConfig.direct（默认 false，行为与改造前逐字节一致）+ providerId（可选，省略表示保留的默认提供商）+ model（可选，省略用提供商的第一个模型）。direct=true 时**完全不读 Hermes**：不校验 hermesProfile、不解析网关地址或密钥，hermesProvider/hermesModel 只是被忽略的历史字段。
迁移：旧的 1.5.39 单例文档与操作（get_direct_llm/update_direct_llm，路径 /api/v1/settings/direct-llm）被移除。已发布快照与历史运行不被改写：未声明 providerId 的 direct 步骤解析到保留的默认提供商（providerId direct-llm-default），它的值依次取新式存储的默认提供商、仍存在的 1.5.39 单例文档（映射为 openai-chat + models:[model]）、环境默认值 ZANE_DIRECT_LLM_BASE_URL/ZANE_DIRECT_LLM_API_KEY_ENV/ZANE_DIRECT_LLM_MODEL。该保留项 revision 为 0，第一次保存会写成新式文档并删除旧单例（此后 revision 从 1 起），从而避免同一 ID 有两个真相；它不能被删除，只能被清空。给步骤显式选择 providerId 即可离开这个保留默认。机器契约 x-direct-llm 从 v1 升到 v2。

## core.llm 直连模型提供商（1.5.39）
core.llm 新增 capabilityConfig.direct（boolean，默认 false）：开启后 worker 直接 POST 提供商 OpenAI 兼容端点的 <baseUrl>/chat/completions，跳过 Hermes 网关及其 /v1/runs 代理链路——这条链路在长 Agent 回合里可能一直挂到单步超时上限，是本次改动的动因。默认 false 时 core.llm 行为与历史逐字节一致，core.hermes 完全不变，已发布快照与历史运行语义不变。
配置放在系统单例 direct-llm（字段 enabled/baseUrl/apiKeyEnv/model，完整替换、revision 保护、PostgreSQL 权威存储，跨重启生效；环境默认值 ZANE_DIRECT_LLM_BASE_URL/ZANE_DIRECT_LLM_API_KEY_ENV/ZANE_DIRECT_LLM_MODEL 只在从未保存过时生效）。该单例在 1.5.40 被提供商注册表取代，现在只作为保留默认提供商的兼容来源。密钥口径与 core.http_request 的 apiKeyEnv 一致：只保存**环境变量名**，密钥值在请求时才从工作台服务进程环境读取，永不进入场景配置、发布快照、运行输入、步骤结果、日志或接口响应。地址允许本机/内网/回环，这是对 core.http_request「仅公网地址」限制的有意例外，但仍拒绝 URL 内嵌用户名密码、查询串、片段与非 http(s) 协议。
两条路径共用同一套 system/user 消息构造、多模态附件（视频抽帧、图片压缩、base64 内联、10MB 预算与压缩缓存）和同一套严格 JSON 契约与单一家族修复，因此切换模式不改变发出去的内容；开启直连后该步骤的 hermesProfile 不再被读取，直连故障消息明确写「直连模型提供商」而不是 Hermes。与 Hermes 路径一样一次请求、不自动重试：补全不是幂等操作，自动重发可能让上游重复计费。配置与预检不调用模型；只有提交执行才发出请求。机器契约 x-direct-llm v1（1.5.40 起为 v2）。

## 查看运行里的本机媒体（1.5.38）
core.code 的 fileAccess 会把受控根目录内的真实文件路径写进 text/json 输出（characterPath 声明为 text、reference 声明为 json），这些文件不在运行归档里，此前既解析不出可预览地址、也不被 output-media 接受（它只服务声明为媒体类型的输出），所以界面上完全看不到图。新增仅管理员的本地媒体读取通道 GET /api/v1/runs/{runId}/local-media，按 (stepId,itemIndex,outputKey,mediaIndex) 坐标定位：客户端只提交坐标、不提交路径，服务端从运行记录重新解析该值，并要求它落在管理员配置的 local-export 根目录内部，越界与符号链接逃逸都拒绝，未配置根目录报 FILE_ACCESS_DISABLED，文件缺失 404 LOCAL_MEDIA_NOT_FOUND。可读范围与 core.code fileAccess 完全相同，不是任意文件读取代理；仅管理员、不进用户专用入口。支持 HEAD/Range 与 w 显示缩放。前端同时修正了「裸字符串本地路径不参与媒体类型推断」导致的静默丢弃，并保持声明为媒体类型的输出继续走 output-media（手动替换结果不受影响）。机器契约 x-local-media v1。

## 管理端日志查看（1.5.37）

系统日志以 PostgreSQL 为权威存储：迁移 0003 创建 system_logs（sequence、event_id、occurred_at、level、event、fields_jsonb 与关联筛选列）和单行 system_log_meta（store_id、revision、purged_count）。log() 落库前脱敏并裁剪，由独立 LogWriter 有界批量写入；进程缓冲只用于未落库/pending 及读库失败的降级视图，不写 JSONL 文件。已落库记录跨重启保留，admin/public/hotupdate 复用 writer，release 更新不关闭旧 writer。

GET /api/v1/maintenance/logs（get_maintenance_logs；旧名称 get_system_logs）在数据库连接打开时始终查库，即便本进程没有配置 writer。source=database、persisted=true 表示持久化页面；读库异常退回 source=process、persisted=false，并标明 fallback/readFailure。pending 包括排队与在途未提交记录，dropped 表示未落库丢弃，purged 是数据库累计保留清理条数；页面显示“已持久化/仅本进程/待写N/已清理N/降级原因”，不能把降级空页当成没有日志。

筛选支持 level 最低等级、event/excludeEvent 单个前缀、q、requestId、runId（含 sourceRunId/newRunId/parentRunId）、sceneId、packageRunId、releaseId、since/until，limit=1–200。sequence 降序 keyset 游标绑定筛选指纹与持久 store_id，因此跨重启与热更新有效；插入事务 advisory lock 保证 sequence 提交顺序。换筛选返回 400 INVALID_LOG_CURSOR；锚点被保留策略清理返回 409 LOG_CURSOR_STALE（retainedFromSequence/revision），需重读第一页。降级视图的进程游标不能跨重启或与 DB 游标混用。

ZANE_LOG_DB_ENABLED 默认 true；ZANE_LOG_DB_MAX_ROWS 默认 200000（1000–2000000），ZANE_LOG_RETENTION_DAYS 默认 14（1–365），writer 每 900 秒有界清理，更新 purged_count/revision；查询不清理。ZANE_LOG_BUFFER_ENTRIES 默认 2000（100–20000）只影响 pending/降级窗口；ZANE_LOG_STDERR 默认 true，ZANE_LOG_HEALTH 默认关闭，ZANE_LOG_LEVEL 控制采集下限。关闭本进程写入不会禁止读取历史。

凭证、提示词、正文、输入/输出整值 REDACTED；errorCode/status/stepId/runId 保留定位，短 errorSummary 脱敏后裁剪，不能外泄正文或密钥。事件统一 step.* / step.item.* 和 run.completed/run.failed/run.cancelled，provider.* 与 hotupdate.* 有中文分类标签。日志是旁路，不参与状态机。

运维文件仍只读 APP_DATA_DIR 下白名单 watchdog.log、watchdog-server.log、server.stdout.log、server.stderr.log、zane-server.stdout.log、zane-server.stderr.log；不接受任意路径，不写、不轮转、不删除文件。默认尾部 200 行，最大 2000，超过 4MB 只扫末尾并返回 scannedWholeFile/scannedBytes/complete/missing/truncated；totalLines/lineNumber 此时仅相对窗口。普通用户入口不提供日志读取。

## 局域网管理入口（1.5.34）
管理入口(API_HOST)默认只绑回环；要让它同时服务局域网，把API_HOST设为0.0.0.0或本机局域网地址。若同时开启了用户专用入口(ZANE_PUBLIC_USER_PORT)，服务端缺省会拒绝这种组合并要求显式ZANE_ALLOW_LAN_INGRESS=true；该开关只放行监听绑定，不放宽路径/方法白名单、角色校验或管理员初始化，非回环管理入口仍服务完整管理面并接受管理员会话与ZANE_ADMIN_TOKEN，所以必须用防火墙限制到预期网段。
用户专用入口的绑定由ZANE_PUBLIC_USER_HOST单独控制，设为0.0.0.0即可在局域网直接访问用户入口且不需要上述开关（该开关只管管理入口）。get_workbench的security.managementIngress只读返回listener(loopback|lan|all-interfaces)、lanOptIn与setupScope=loopback，不回显实际地址；配置变更需重启生效，AI不能修改监听或限流配置。

## 第三方请求与GPT图片编辑（1.5.29）
基础能力core.http_request通过固定公网HTTP/HTTPS地址（公网域名或公网IP、任意端口）发送请求（默认一次，可配置重试），拒绝本机/内网/回环/链路本地/保留IP与非公网DNS解析结果（DNS重绑定）、重定向、敏感URL参数与手填鉴权头；HTTP为明文传输，API密钥不经TLS保护，能使用HTTPS时优先。默认bodyFormat=json兼容既有场景；bodyFormat=multipart支持标量表单bodyTemplate与multipartImages图片映射。接口配置复用list_capabilities、revision草稿编辑、固定发布和普通/本人运行工具；不新增任意HTTP代理。
multipartImages示例[{inputKey:product_images,fieldName:image[]}]：按输入顺序上传当前运行内已授权归档的PNG/JPEG/WebP原字节；不读取任意路径、其他运行文件、符号链接逃逸路径或previewUrl，不向供应商转发工作台凭据。最多16张、每张20MB、总正文64MB；JSON或表单文本最多256KB。配置/预检/发布均不上传，只有显式执行才向供应商发送图片并可能计费。
multipartLocalFiles（默认false）：显式开启后，multipart图片还可来自管理员配置的本地导出根目录内的真实文件——用于「本地素材目录（core.code fileAccess 列出的批次图片）→ 第三方图生图」这类固定流程。取真实路径校验包含性，越界与符号链接逃逸都拒绝，根目录路径本身不返回；未配置根目录时该来源不可用。它与 core.code 的 localExport/fileAccess 共用同一个管理员授权边界，不新增第二个根目录，也不放宽沙箱隔离。
responseImages示例{path:data,base64Field:b64_json,expectedCount:1}：按JSON路径读取数组并验证数量、base64与真实图片内容，归档后输出可选images:image_list；response中原base64替换为omitted/decoded_to_images/outputKey/index标记，不静默截断。该模式响应上限64MB；普通JSON仍为4MB。不下载响应中的远程图片URL。图片沿用既有按对象/步骤/逐项分页、鉴权预览和HEAD/Range机制。
GPT官方图片编辑配置：url=https://api.openai.com/v1/images/edits，method=POST，bodyFormat=multipart；apiKeyEnv=OPENAI_API_KEY（工作台服务进程环境，不是工作台登录凭据），默认Authorization与Bearer空格前缀；bodyTemplate填写model、prompt、size、quality、n等标量字段，product_images映射为image[]。当前官方示例模型为gpt-image-2.5-sunburst，账号可用性须另行核验；此文档不代替实际供应商协议。官方依据：https://developers.openai.com/api/docs/guides/image-generation 。
apiKeyEnv仅保存变量名，密钥不主动写入场景/运行输入/日志。请求超时1–600秒，只接受2xx；图片解析错误为INVALID_THIRD_PARTY_IMAGE。固定发布versionId后prepare_scene不调用供应商；提交前保存runId，响应丢失按原ID对账，默认不自动重试。外部请求已接受但未checkpoint时无法保证恰好一次，恢复/重做需先核对供应商任务；异步轮询仍需显式编排。既有发布快照不自动替换；新增multipart配置须在草稿中核对、校验后显式发布。
## 任务：跨场景批量执行容器（1.5.33）
任务用于「一个项目连续出几十张图」：一个任务含最多200个任务项，每项独立固定「已发布场景+versionId+输入」，因此同一任务可以跨场景、跨发布版，不必把几十张图塞进一个场景，也不必建几十条互不相关的运行记录。任务是容器，不是新的执行引擎：每项确认后提交为一条独立的普通运行，并发上限、排队、审核门、取消、重启恢复与结果读取全部沿用现有运行机制。
推荐顺序：create_task 建中间态草稿（此时不发布、不生成、不提交运行）→ 需要时 update_task 反复改（名称/说明/items 完整替换，按位置保留 itemId）→ get_task 取当前 revision → confirm_task 确认并批量提交 → 用 get_task/list_tasks 跟踪进度，用现有 get_run/get_run_outputs/get_step_result 读单项结果。
任务项逐项校验：create_task/update_task 会按该场景的固定发布快照校验输入类型、必填、选项与素材版本，媒体仍用 assetId+assetVersion 固定引用；任一项无效即整次拒绝并指出第几项。发布版本用 get_scene 返回的 versionId，不跟随之后的新发布，也不接受草稿。
确认是单向冻结：confirmedAt 落库后任务项输入不可再改（update_task 返回 TASK_ALREADY_CONFIRMED），只能 cancel_task 整体取消或 rerun_task_item 单项重跑。confirm_task 先为每项预分配稳定 runId 并落库，再逐项提交，所以响应丢失后用同一批 runId 对账即可：重复调用返回 alreadyConfirmed:true，已存在的运行被识别为已提交，不会重复提交或重复计费。
单项失败不阻断整批：某一项提交失败（例如场景已重新发布、素材被归档、预检失败）时其余项继续提交，失败项在 failures 中返回并带 lastError，可单独 rerun_task_item。整批跑完后任务状态按各项运行状态投影：全部成功为 completed，部分成功为 completed_with_errors，全失败为 failed；进度是运行状态的投影，不是另一套会漂移的状态机。
重跑与审核：rerun_task_item 追加新运行并把旧 runId 记入 previousRunIds，不覆盖历史结果，便于回溯这一项生成过什么。正在执行（TASK_ITEM_ACTIVE）或等待人工确认（REVIEW_REQUIRED）的项拒绝重跑，不能借重跑绕过审核。
取消与删除：cancel_task 标记取消并尽力取消仍在排队/执行/待确认的项，已完成的项保留结果，单项取消失败由该项真实状态反映，不回滚也不删除运行记录；可重复调用。delete_task 只删除任务记录，不删除历史运行、媒体或素材，仍有在途项时返回 TASK_ITEM_ACTIVE，需先取消。
并发与写入保护：同一任务的确认/重跑/取消串行化，并发返回 TASK_BUSY；revision 冲突返回 409 TASK_REVISION_CONFLICT，重读同一任务再决策，不盲重试。list_tasks 省略 items 与 inputValues 并标记 itemsOmitted，用 get_task 读完整项。
任务与「任务草稿」不同：任务草稿（list_task_drafts/get_task_draft/set_task_draft_favorite）只是保存过的输入表单，没有任务项、没有进度也不批量执行；需要批量执行与进度汇总时用任务。两者命名相近但对象不同，不要混用。
串联数据：任务项互相独立、不自动串联，各项只按自己的发布版快照执行（便于并发与单项重跑）。「下一步依赖上一步」要放进场景内部：步骤用inputs[].sourceRef引用input.<key>或前序step.<id>.outputs.<key>，逐项遍历用execution.carry继承iteration.previous；第N项要用第N-1项输出，须先保存为素材再按assetId+assetVersion引用。

## 通用开始条件（1.5.32）
每个步骤都可直接声明startCondition开始条件：{match:all|any,rules:[{id,leftRef,operator,valueSource,rightValue,rightRef}]}。leftRef/rightRef引用input.<key>或前序step.<id>.outputs.<key>，运算符与旧条件节点一致（equals/not_equals/greater_than/greater_or_equal/less_than/less_or_equal/contains/not_contains/is_empty/is_not_empty），右侧可为字面量或另一个引用；is_empty/is_not_empty不需要比较值，常用于input.reference（媒体列表）非空判断。规则不满足时该步骤整步跳过（逐项模式按项跳过），其声明输出按null参与下游引用，该步骤的模型/外部服务不会被调用也不计费。第三方接口（core.http_request）等所有执行方式同样遵循：规则不满足时不发出请求。逐项执行的步骤引用被遍历的来源输入键（例如input.prompts）时按当前项求值——先按整个列表判断整层门，未满足直接整步跳过；满足后逐项再按当前项判断，空项只跳过该项并按null占位，其余项照常执行且保持原顺序。
开始条件必须在提交前通过校验：引用后续步骤、未知引用、空规则、无效匹配方式都会拒绝（INVALID_WORKFLOW/INVALID_WORKFLOW_REFERENCE）；重做规划按开始条件引用的步骤失效旧结果。旧core.condition条件步骤、runCondition与data.select条件选择已标记compatibilityOnly，仅用于兼容已发布快照；新场景用开始条件+null输出表达分支，例如「有参考图才分析风格，否则用固定默认文案」= 分析步骤声明startCondition(input.reference is_not_empty)，下游用inputs.analyzed ?? 默认值（null安全）。
草稿编辑在任意步骤的「开始条件」区域配置；编辑后仍需validate_scene_draft与publish_scene固定快照才生效，历史运行与旧发布版不自动替换。机器契约随步骤schema下发：match、rules、运算符与leftRef/rightRef均可用list_capabilities返回值schema与create_scene/update_scene_draft请求体核对。

## 自定义代码沙箱步骤（1.5.30，文件读取1.5.35，文本读取1.5.36）
基础能力core.code在隔离沙箱中执行本地JavaScript，用于复杂数据变换、聚合、条件控制或结构化计算；沙箱不读写文件、不联网、不调用模型、不计费。每次执行使用一次性worker_thread + node:vm：没有Node模块、进程、网络、文件、环境变量和定时器，只有ECMAScript内置对象和console（不可逃逸到宿主）；同步死循环被vm超时终止，等待永不完成的Promise、keep-alive失控或外部取消都会强制终止沙箱并记为失败。需要真实文件时只能经宿主代执行的两个可选开关：localExport（提交写盘计划）与fileAccess（只读列出目录/元数据，并可按相对路径读取文本内容）；沙箱本身始终没有文件系统能力，也拿不到根路径。
代码以async function体书写：const inputs读取声明的输入端口（JSON值；媒体输入以只读[{filename}]投影进入，可判断数量/顺序/文件名，不暴露路径、URL与二进制），顶层return返回对象，键对应声明的输出端口，类型限text/number/boolean/json。缺失输出、额外键、类型不符、undefined/函数/BigInt/循环引用、超过1MB的返回都是明确错误；console输出仅失败时作为错误上下文返回，不计入输出。配置/预检/发布都不执行代码，只有提交运行后才执行；取消运行会立即终止沙箱。
草稿编辑复用现有步骤能力配置：inputs按key声明输入（可来自input/前序step/iteration），outputs声明输出端口与类型，capabilityConfig.code填写代码（≤64KB），capabilityConfig.timeoutMs为200–60000毫秒（默认5000）。例：inputs=[{key:items,sourceRef:input.items}], outputs=[{key:count,type:number},{key:summary,type:text}], code=return {count:(inputs.items??[]).length,summary:"共"+inputs.items.length+"项"};。
新场景的数据传递、模板拼装、条件控制、媒体选择/排序/合并、列表对齐与数量/唯一ID校验统一使用core.code；core.manual、core.condition、data.select、data.zip、text.template、media.select_references、media.image_layout、media.video_concat均标记compatibilityOnly，只为旧发布快照与历史运行保留，新步骤不再提供。core.code可声明image_list/video_list/audio_list输出端口：返回值是文件名数组（字符串或{filename}），按顺序从本步骤声明输入端口的既有媒体中选择、重排或合并（允许重复），复用同一批已授权归档文件；沙箱不产生、不改名、不拼接媒体内容，引用不存在的文件或媒体类型不符都是INVALID_CODE_OUTPUT，因此旧的“媒体选择与合并”可由一个core.code步骤表达。执行沿用固定发布快照、普通/本人运行、get_step_result按步骤读取结果与错误码、断点续跑和局部重做；INVALID_CODE_CONFIG/INVALID_CODE_INPUT在预检和提交前失败，CODE_TIMEOUT/CODE_EXECUTION_FAILED/INVALID_CODE_OUTPUT在执行时失败，都不自动重试。机器契约x-code-step。
本地导出（1.5.34）：可选capabilityConfig.localExport={enabled:true,planKey?,onConflict?}。用户代码只返回{items:[{source,target}]}计划，写盘由宿主在沙箱之外完成，沙箱依旧没有文件系统访问、根路径与写权限，隔离不放宽。唯一可写范围是管理员配置的local-export根目录（GET/PATCH /api/v1/settings/local-export与MCP get_local_export/update_local_export共用PostgreSQL单例，revision保护；root须为绝对路径且不能是盘符根，空串关闭）；未配置时启用导出的步骤失败LOCAL_EXPORT_DISABLED。target归一化后必须在根目录内（.. 逃逸报LOCAL_EXPORT_OUTSIDE_ROOT，不静默改写），已存在父级经符号链接指向根外同样拒绝；source须是本步骤声明输入里真实存在的媒体文件名：已归档媒体按本运行及授权来源运行的归档读取（局部重做/续跑复用祖先媒体同样可读），本运行内刚由ComfyUI生成、尚未归档的媒体（归档发生在流程末尾）按配置的comfyuiBaseUrl取回该产物；任意外部URL与其它未归档媒体仍明确失败；单文件32MB、总量512MB、最多144项；写入走临时文件加原子改名，onConflict默认overwrite（重跑取最新），可选skip/fail。配置、校验、预检都不写文件，只有提交执行才落盘，不调用模型、不计费；步骤声明local_export(json)输出端口时记录逐项bytes/sha256/status。机器契约x-local-export。
本地文件读取（1.5.35，文本读取1.5.36）：可选capabilityConfig.fileAccess={enabled:true}。开启后沙箱内出现只读对象zane.fs：zane.fs.list(相对路径)返回按名称排序的[{name,path,isFile,isDir,isSymbolicLink,size}]，zane.fs.stat(相对路径)返回同字段元数据（不存在时exists:false，不抛错），zane.fs.readText(相对路径)返回该文件的UTF-8文本（用于从动作/提示词这类多行文本里挑一行；文件不存在报FILE_NOT_FOUND，超过1MB报FILE_TOO_LARGE）。调用由宿主在沙箱之外代执行、只以JSON文本跨边界，宿主不向沙箱传函数对象，隔离不放宽。读写共用上段同一个管理员配置根目录（未配置时报FILE_ACCESS_DISABLED），边界与.. 逃逸、符号链接规则相同，但开关独立、开一个不会得到另一个的权限；list单次≤500项，超出报FILE_LIST_TOO_LARGE。list/stat只返回文件名、根内绝对路径、类型与字节数；readText只返回文本内容，读到的文本不执行、不解析、不写回，也不写入/删除/重命名任何文件；根内绝对路径可用于下游步骤（例如ComfyUI输入上传）。关闭（默认）时zane不存在。配置/校验/预检不读文件，只有提交执行才真实读取，不调用模型、不计费。机器契约x-local-file-access。

## 第三方接口请求重试（1.5.31，并入1.5.29）

core.http_request新增可选capabilityConfig.retries（0–5次，默认0）与retryDelaySeconds（0–30秒，默认2）；省略或retries=0时保持一次请求，既有发布快照行为不变。须在草稿中配置、validate_scene_draft后显式发布。重试条件严格限定：只重试网络失败THIRD_PARTY_REQUEST_FAILED、超时THIRD_PARTY_REQUEST_TIMEOUT和HTTP 408/429/500/502/503/504/524；4xx业务错误、无效JSON、响应超限、图片解码失败、非公网地址、凭证缺失与配置/输入错误都是确定性失败，立即结束不重试。第n次重试前等待retryDelaySeconds×2^(n-1)秒（单次≤60秒），重新解析DNS并按原配置重发同一请求体；取消运行立即中断等待，不发出后续请求。

524是边缘节点等待源站响应超时的自有状态码（不是工作台超时或网络失败）：源站可能仍在生成，重发有机会拿回图片，但同一张图也可能重复生成与计费；长耗时任务应改用供应商异步任务接口配合core.code轮询。

每次重试前写一条步骤warnings非阻断提示（失败原因、等待秒数、即将发起的重试次数），不改运行状态；最终仍失败返回最后一次的原始错误码，不允许改写成成功、换ID或重放。供应商已接受请求但响应丢失时，无法保证恰好一次。机器契约x-third-party-json-request v2。

## 第三方确定性失败的响应摘要（1.5.35）

非2xx且不可重试的确定性失败（4xx等）在结束时追加一条步骤warnings，前缀“第三方接口返回HTTP <status>的上游响应：”，内容为上游响应体的有界摘要，用于区分“参数或模型被上游拒绝”与“内容策略拦截”这类仅凭状态码无法判断的原因。摘要在读取时先按字节上限（4096字节）截断再解码，因此生图场景即使响应上限为64MB也不会整体解码；随后经redactErrorText脱敏（凭证、token、URL、本机路径替换为标记），再按字符上限（600字符）截断并加“（已截断）”后缀，不静默丢弃。上游响应体为空时不生成该提示。

该摘要只作为诊断信息：抛出的错误消息（第三方接口返回HTTP <status>）、错误码THIRD_PARTY_HTTP_ERROR与details.status保持既有契约不变，运行状态、重试判定、计费与是否重放都不受影响。可重试失败在重试期间与重试用尽后都只保留既有重试提示文案，不追加摘要。已有发布快照与历史运行不自动改写。机器契约x-third-party-json-request v2的diagnostics.deterministicFailureExcerpt。

## 固定音色的基础ComfyUI上传（1.5.23）
基础audio_list绑定支持已由权威素材服务授权并归档的固定音色私有路径；旧media.select_references.bundle与data.zip/for_each中间JSON仍可由历史快照使用。提交器读取同一版本原始音频字节，按引用顺序经ComfyUI /upload/image的image表单上传为input附件，再连接LoadAudio及普通/命名autogrow AUDIO端口；每文件最多100MB。私有path优先，不回退到previewUrl或未经授权的显示元数据，不向上游转发工作台token/cookie；普通用户仍只可提交本人固定引用。已有合法ComfyUI input附件不重复上传；读取、超限、上传失败在提交prompt前停止，不自动重试、不重新调用已完成Writer/AIXG。旧失败快照不改写；上线修复后仍须按原runId核对，再经用户明确确认用新runId断点续跑，可能计费。机器契约x-asset-media-execution.audioConsumers与固定发布inputRequirements.mediaExecution；配置、预检、读取不上传或生成。

## 单工作流静态上下文开关（1.5.22）
同一ComfyUI工作流可在for_each.carry省略initialSourceRef时，首项以iteration.hasPrevious=false关闭上下文，后续以true打开并用iteration.previous传入紧邻上一项视频。不要复制首段工作流或塞示例视频。运行绑定后共享提交器只断开已证明静态选择值的内置ComfySwitchNode未选中输入；不执行节点/表达式、不移除其他消费者或改输出ID；未知/循环/自定义选择器保持原样。显式空可选video绑定清除原图样例；被实际选中的必需输入仍按ComfyUI真实校验失败，不吞错。API与UI格式提交均适用，读取检查不改图；原文件、草稿、固定发布/历史不变。声明但未连线的标量端口按object_info绑定，非法端口拒绝。机器契约OpenAPI x-comfy-static-switch v1。
长文精简配置示例examples/scenes/long-text-context-video.json：Writer一次输出制作级storyboard/shots（不含prompt）→AIXG一次批量将确定的分镜转换为prompts，不重写剧情/台词/seconds/selection→data.zip原始分镜与提示词等长对齐→素材选择和标签映射→data.zip执行记录对齐→单工作流串行carry生成→本地音视频合成，共7步、两次AI调用，data.zip.ordinalField=index在生成前拒绝乱序/重复/跳号，省略不改旧快照行为。逐项来源的嵌套媒体与上游输出用同一归档缓存保存，新链失败续跑可复用已完成前缀，不按媒体文件名猜测相等。减少AI回合与冗余节点，不用AI代替媒体归属/固定版本/确定性映射或状态管理。修改用revision，先校验再显式发布；新配置未经真实视听验收，隔离测试不会调用真实模型。

## ComfyUI前端中继兼容（1.5.21）
UI格式工作流在共享转换器中解析Reroute链及扇出，提交真实源节点/出口，不向ComfyUI提交前端虚拟中继；原工作流文件、场景、发布及API格式图不变。循环、缺失源、多源和非零中继出口为400 INVALID_COMFY_REROUTE，details含nodeId/reason；外部生成前拒绝，不自动改图或重试。按原runId核对失败结果后明确resume_run/rerun，可能计费；配置/校验/发布不等于模型生成，首段视频依赖与模型插件端口仍要另行核验。机器契约见OpenAPI x-comfy-ui-routing v1。

## 版本历史滚动窗口
最早的升级流程细节已转入 docs/guides/production-updates.md，仍保留该手册为运维参考。
