# 文档索引（单一入口）

本文件是 `docs/` 的单一入口。先按下面的分层判断文档归属，再按需进入对应目录；不要凭旧路径猜位置。

## 分层结构与归属规则

| 层 | 放什么 | 判定标准 |
| --- | --- | --- |
| `docs/` 根 | 只有本索引和 6 个 AI 契约生成物 | 手写文档一律不放根目录；生成物路径固定，不要手编或移动。 |
| `guides/` | 运维 runbook、功能使用、安装与配置说明 | 回答“怎么做”，以可执行步骤为主。 |
| `design/` | 架构、总体设计、领域契约与验收规范 | 回答“为什么这样设计、边界是什么”，长期有效。 |
| `archive/` | 历史报告、事故、研究、日期化测量 | 只记录当时事实，不随当前版本更新；不当作现行操作手册。 |
| `superpowers/plans/`、`superpowers/specs/` | 计划与规格等过程产物 | `specs/` 是实施前设计，`plans/` 是实施步骤；新文件用 `YYYY-MM-DD-` 前缀。 |

规则要点：

- 新文档按用途落到上述目录，不新增并行文档目录；归属细节见 [AGENTS.md](../AGENTS.md)。
- `plans/`、`specs/`、`archive/` 的新文件名以 `YYYY-MM-DD-` 开头；旧的无日期文件保留原名。
- 历史归档不追改现状；被归档替代的现行说明应在 `guides/` 或 `design/` 另有入口。
- 仓库根只保留项目配置与入口文件；数据、模板与样例放 `examples/`，文档放 `docs/`。
- 仓库根的任务模板 CSV 已迁至 [`examples/templates/任务模板-电商套图自研版.csv`](../examples/templates/任务模板-电商套图自研版.csv)。

## 使用与运维（`guides/`）

运行、部署与日常操作：

- [production-updates.md](guides/production-updates.md) — Python RuntimeHost 热更新：快照准备、隔离验证、等空闲切换与回退。
- [production-workbench.md](guides/production-workbench.md) — 素材、人工确认与镜头选版的使用说明。
- [run-details.md](guides/run-details.md) — 在“我的任务”中查看运行状态、事件与归档。
- [stability.md](guides/stability.md) — 执行、输入快照与媒体归档的稳定性加固边界。
- [infrastructure.md](guides/infrastructure.md) — PostgreSQL 权威存储、执行边界与本地源码运行基建。
- [mcp-runtime.md](guides/mcp-runtime.md) — 后端进程内 HTTP MCP 的接入、权限与热更新连接边界。
- [ai-handover.md](guides/ai-handover.md) — 本机工作台接入验收：健康检查、身份与契约核对。

部署与上线：

- [public-user-deployment.md](guides/public-user-deployment.md) — 用户入口部署与登录限流、错误脱敏等安全边界。
- [commercial-launch-checklist.md](guides/commercial-launch-checklist.md) — 商业化上线前的迁移、配置与备份检查清单。

场景、功能与配置：

- [drama-concat-export.md](guides/drama-concat-export.md) — R3 宿主 Concat 导出：默认 J-cut、原生裁剪、有效音频参数、明确回退与隔离回执。
- [commerce-pack.md](guides/commerce-pack.md) — 旧版兼容的电商套图 `commerce_pack` 场景说明。
- [commerce-ai.md](guides/commerce-ai.md) — 电商套图由 AI 设计并直接生成完整图片的场景说明。
- [qwen-image-editing.md](guides/qwen-image-editing.md) — Qwen Image 2.1 图生图：Writer 整理 → AIXG 转提示词。
- [long-text-video.md](guides/long-text-video.md) — 长文出视频（原生对白 / 参考音色）场景说明。
- [long-text-context-video.md](guides/long-text-context-video.md) — 长文出视频的上下文续接配置。
- [h3-external-audio-rollout.md](guides/h3-external-audio-rollout.md) — H3 none/native 声音模式、audio.cpp 外轨发布代码 fixture、ffprobe 门禁、R5/R8 部署前置及待授权发布步骤（Draft，不发布）。
- [video-prompt-text.md](guides/video-prompt-text.md) — 视频描述单次整理为完整 H3 提示词：迁移白名单、revision-CAS 发布步骤与风险清单。
- [video-dual-sampling.md](guides/video-dual-sampling.md) — 视频场景双采迁移的操作记录与发布说明（2026-10-02）。
- [video-postproc-runner.md](guides/video-postproc-runner.md) — 独立视频后处理：RIFE 补帧与 Tela RelayVSR 超分。
- [asset-library.md](guides/asset-library.md) — 管理员素材库的存储、去重与使用说明。
- [reference-reconstruction.md](guides/reference-reconstruction.md) — 参考图反推提示词后纯文生图重新生成。
- [source-start.md](guides/source-start.md) — 从同一份源码启动私有工作台切片的回环入口与有界验证。

## 架构与设计（`design/`）

架构与通用设计：

- [source-architecture.md](design/source-architecture.md) — 当前源码架构权威入口：真实调用链、目录职责、RuntimeHost 生命周期、兼容边界与生产入口。
- [backend-redesign.md](design/backend-redesign.md) — Python + PostgreSQL 总体设计、数据模型与验收依据。
- [logging.md](design/logging.md) — PostgreSQL 持久化日志、关联查询与安全排障契约。
- [capabilities-and-reruns.md](design/capabilities-and-reruns.md) — 能力包与局部重做：复用通用能力，少造场景专用执行器。
- [ai-development.md](design/ai-development.md) — AI 业务验收：用同源 HTTP/MCP 闭环证明 AI 能完成业务。
- [contract-gate-policy.md](design/contract-gate-policy.md) — 契约门禁分级（L0/L1/L2）、生成物自愈与 `compat` 历史兼容层退场规范。

领域与客户端设计：

- [commerce-v2-design.md](design/commerce-v2-design.md) — 电商套图 V2 场景设计。
- [scene-review-workbench.md](design/scene-review-workbench.md) — 场景包审查工作台的宿主契约。
- [editing-boundary.md](design/editing-boundary.md) — AIGC 工作台剪辑边界与 NLE 交接契约：轻量合片封顶、`export_editing_plan` 零渲染交付与 OpenTimelineIO（`.otio`）导出。

管理端/用户端与商业化客户端的原始设计稿保留在历史归档，作为决策背景而非当前实现说明。

## 历史归档（`archive/`）

历史验收与事故记录：

- [2026-12-27-h3-external-audio-measurement.md](archive/2026-12-27-h3-external-audio-measurement.md) — PR357返工精确head的真实PCM/AAC数值、固定参数、tail窗口与产物sha。
- [2026-12-27-h3-external-audio-evidence.md](archive/2026-12-27-h3-external-audio-evidence.md) — H3 none / audio.cpp 外轨 CPU 红绿、PCM/AAC、六组变异证据与未完成门禁；Draft 交付，不合并或部署。

- [2026-12-15-image-generation-failures.md](archive/2026-12-15-image-generation-failures.md) — 近期生图失败分组、默认输入与错误摘要修复、验证和部署边界。

- [production-e2e-2026-10-01.md](archive/production-e2e-2026-10-01.md) — 正式环境端到端测试报告（2026-10-01）。
- [production-real-e2e-2026-10-01.md](archive/production-real-e2e-2026-10-01.md) — 正式环境真实生成 E2E 测试报告（2026-10-01）。
- [production-video-retest-2026-10-01.md](archive/production-video-retest-2026-10-01.md) — 文生视频 / 参考生视频修复与正式补测（2026-10-01）。
- [prompt-regeneration-e2e-2026-10-01.md](archive/prompt-regeneration-e2e-2026-10-01.md) — 反推提示词后纯文生图的真实端到端验收（2026-10-01）。
- [backend-basic-first-2026-10-02.md](archive/backend-basic-first-2026-10-02.md) — 基础优先能力：端到端验收与正式后台切换（2026-10-02）。
- [backend-foundation-2026-10-02.md](archive/backend-foundation-2026-10-02.md) — 基础能力 1.1.0 升级记录（2026-10-02）。
- [backend-upgrade-2026-10-02.md](archive/backend-upgrade-2026-10-02.md) — 正式后台升级完成记录（2026-10-02）。
- [scene-consistency-2026-10-04.md](archive/scene-consistency-2026-10-04.md) — UI / HTTP / MCP 场景一致性验收（2026-10-04）。
- [security-public-deployment-2026-10-06.md](archive/security-public-deployment-2026-10-06.md) — 公网部署安全初审（2026-10-06）。
- [video-postproc-incident-2026-12-06.md](archive/video-postproc-incident-2026-12-06.md) — 视频后处理模型验证蓝屏事件（2026-12-06）。

历史设计与测量：

- [2026-12-12-admin-user-design-history.md](archive/2026-12-12-admin-user-design-history.md) — 管理端/用户端原始设计稿（含旧版实现细节，仅作历史背景）。
- [2026-12-12-commercial-client-design-history.md](archive/2026-12-12-commercial-client-design-history.md) — 商业化客户端原始设计稿（积分/CDK/场景包，含旧版实现细节）。

历史测量与研究：

- [ai-usability.md](archive/ai-usability.md) — AI 接口响应体积测量（2026-10-02）。
- [tela-image-research.md](archive/tela-image-research.md) — Tela v0.4.4 图像生成的一手资料调研。
- [tela-provider-evidence.md](archive/tela-provider-evidence.md) — Tela 与 MiniMax H3 提供方证据对比，含 0.5.21/0.5.22 隔离兼容验证。

## 计划（`superpowers/plans/`）

- 2026-12-28：[仓储原子创建准入描述符](superpowers/plans/2026-12-28-g-b3-create-descriptor.md) — 只做 G/B3：service 固化受信 create-only 授权描述符，repo 事务内只比对描述符与通用不变量，短剧 adapter 保留原动作/目录/字段规则。

- 2026-12-28：[结果确认回迁到业务扩展回调](superpowers/plans/2026-12-28-g-b2-result-proof.md) — 只做 G/B2 结果证明段：平台保留重新授权、权威读取、revision 推进与失败处理，短剧三动作证明迁到 `ExtensionContract.confirm_outcome`；默认空策略/未知动作/未知结果形态 fail-closed。

- 2026-12-28：[Tela 非 H3 显式 none 回执修复](superpowers/plans/2026-12-28-tela-none-receipt.md) — B 级 provider 修复：最终提交 none 的非 H3 视频经真实 ffprobe 后写 none/0 证明；external 校验不放宽，只有 CPU 测试与 Draft PR，不部署或改场景。

- 2026-12-28：[输入兼容 policy 迁入包扩展声明](superpowers/plans/2026-12-28-g-b1-input-compat-policy.md) — 只做 G/B1：平台默认空 `input_compatibility` policy，原短剧/故事白名单、默认动作、别名与字段转换迁到扩展声明；外部 HTTP/MCP/manifest 契约不变，空 policy 与自定义第三包隔离、四入口一致及边界回归。

- 2026-12-28：[业务动作标签迁到 extension contribution](superpowers/plans/2026-12-28-g-action-labels.md) — 只做 G/A2：保留标题算法、旧记录与无 labels helper 兼容回退；默认/自定义标签、各 service fast path 和 MCP digest 等价验证。
- 2026-12-28：[短剧 episode-video 合片 handler 迁入扩展](superpowers/plans/2026-12-28-g-a3-episode-export.md) — 把合片与 editing plan 业务函数机械迁入短剧导出模块，保留 export kind gate、NLE、ZIP/read 和产物行为。
- 2026-12-28：[R3 Concat 宿主导出](superpowers/plans/2026-12-28-r3-concat-backend.md) — 同一 R3 的原生裁剪、默认 J-cut 保持、有效音频回执和 Draft PR 验收；[规格](superpowers/specs/2026-12-28-r3-concat-backend.md)。
- 2026-12-28：[R3 Concat 后续修订](superpowers/plans/2026-12-28-r3-concat-followups.md) — 原生 Concat 持久计划提示、advisory QC 回执与“母版/发布件”边界。
- 2026-12-29：[R3 Concat 默认值与尾部证据](superpowers/plans/2026-12-29-r3-concat-defaults.md) — 默认 concat、默认 J-cut=0、三段 effective 验收与 31ms 音频尾截断回执。

- 2026-12-28：[AI 文档 MCP 入口按 extension contribution 分组](superpowers/plans/2026-12-28-g-docs-contribution.md) — 只做 G/A1：逐 contribution 输出运营 MCP endpoint、工具表与入口说明，用现有元数据替代硬编码短剧标题；零贡献、同名工具、确定性与 digest 回归有测试。

- 2026-12-27：[Package MCP 热更新契约门禁](superpowers/plans/2026-12-27-package-mcp-hotupdate-contract.md) — 真实 generation 路由与工具名称/schema 严格漂移校验；本地 `$ref` 只支持正常 schema 位置，指向 annotation/literal 子树显式 fail-closed；比较前 JSON detach，避免共享对象别名路径漏检，未引用文案仍保持自由。

- 2026-12-27：[H3 none 与 audio.cpp 外轨成片](superpowers/plans/2026-12-27-h3-external-audiocpp.md) — provider 静音硬门禁、完整对白外轨、真实混音与归属验收；仅 Draft，不合并或部署。

- 2026-12-27：[Package 输入/返回校验 BLOCK 修复](superpowers/plans/2026-12-27-package-input-validation.md) — PR #352 的 action、窄转换、递归 schema、管理员 HTTP 与输出安全错误验证报告。

- 2026-12-27：[变更风险等级与返工预防规则](superpowers/plans/2026-12-27-rework-prevention-gates.md) — 在 AGENTS.md 落地 A/B/C 定级与返工预防硬规则，新增两份自检模板并把 PR 模板补成可核验字段，现有门禁不削弱。
- 2026-12-26：[故事工坊反同质化改造](superpowers/plans/2026-12-26-story-video-anti-homogenization.md) — 拆开 `story_video` 各赛道打脸门禁、清理提示词旧案例锚定词，并在 `ideate_topics` / `write_story` 引入基于近期已入库故事的结构级防重复机制（`story_video` v3.7.0）。
- 2026-12-25：[短剧工坊放宽单段支持 3 个声音/说话人](superpowers/plans/2026-12-25-drama-studio-3-voices.md) — 统一 `MAX_SPEAKERS_PER_SEGMENT` / `MAX_VOICES_PER_SEGMENT` 为 3，放宽预检与分镜截断，补齐显式台词资产绑定与 3 路音色优先级。
- 2026-12-25：[故事工坊剧情逻辑与常识质检升级](superpowers/plans/2026-12-25-story-video-logic-review.md) — 新建 `story_logic_review` 场景并接入 `story_video` v3.6.0，修复 `write_story` 丢弃 `constraints`/`audience` 并补充逻辑常识底线与 `review_story` 复审动作。
- 2026-12-25：[短剧工坊对白主导剧情设计升级](superpowers/plans/2026-12-25-drama-studio-dialogue-first.md) — 打通 `story_writer` `style_tone` 硬覆盖，升级对白比例/密度预设与三阶段审计，修复策划到分镜的 `dialogue_or_vo` 继承。
- 2026-12-25：[短剧工坊单集最高支持 10 分钟（600 秒）改造](superpowers/plans/2026-12-25-drama-studio-10min-episode.md) — 解除 5 拍 × 15 秒 = 75 秒封顶，支持自动推导拍数、多幕分批策划、长集分镜续接与后端 10 分钟合片上限扩容。
- 2026-12-25：[系统内置自动轮询热更新与空闲受控自重启](superpowers/plans/2026-12-25-builtin-auto-update.md) — `RuntimeHost` 内置定时 `git fetch`、平滑热切、自动 GC 与空闲受控自重启。
- 2026-12-25：[移除看门狗并改为纯登录自启](superpowers/plans/2026-12-25-remove-watchdog-direct-autostart.md) — 删除 `watch_production_v2.py` 与 `watchdog-v2-hidden.vbs`，由 `start.py --config-file` 直接启动并仅保留单次 `AtLogOn` 自启。
- 2026-12-25：[热更新模块全面升级](superpowers/plans/2026-12-25-hotupdate-overhaul.md) — 一键部署与诊断 CLI、前端跟随热更、向后兼容契约校验与接单闸排空切换。
- 2026-12-25：[短剧工坊连贯性、成片质量与 Agent 易用性改造](superpowers/plans/2026-12-25-drama-studio-coherence-quality-agent.md) — 基于《穿书恶毒女配推文片》第 1 集实证诊断的道具误绑、H3 提示词 1:1 派生、部分合片、Agent 工具与看板升级。
- 2026-12-23：[热更新启动前的任务核验与排空](superpowers/plans/2026-12-23-hotupdate-drain-preflight.md) — 双层任务只读预检、接单闸与故障恢复边界。
- 2026-12-16：[Tela 0.5.23 CU134 隔离验证](superpowers/plans/2026-12-16-tela-0523-upgrade.md) — 单进程 serve 验证与文档 Draft PR；不部署、不合并。
- 2026-12-17：[嵌套场景能力（core.scene）](superpowers/plans/2026-12-17-nested-scene.md) — 场景内联复用已发布场景，默认跟踪最新已发布版并支持固定版本。

- 2026-12-16：[Tela 0.5.22 兼容升级](superpowers/plans/2026-12-16-tela-0522-upgrade.md) — 隔离验证 serve/CLI 兼容，生产切换待批准。
- 2026-12-16：[Tela 托管启动诊断日志](superpowers/plans/2026-12-16-tela-managed-startup-diagnostics.md) — 有界脱敏 stdout/stderr、健康状态白名单与启动计时。
- 2026-12-15：[生图失败修复](superpowers/plans/2026-12-15-image-generation-failures.md) — 只读生产调查、提交默认值与结构化错误摘要回归。
- 2026-12-15：[视频提示词自然语言重写](superpowers/plans/2026-12-15-video-prompt-text.md) — 配置变换、逐镜正文校验与安全发布工具。

- 2026-12-15：[Tela 0.5.21 兼容升级](superpowers/plans/2026-12-15-tela-0521-upgrade.md) — 隔离验证 serve/CLI 兼容，生产切换待批准。
- 2026-12-15：[package-lock 热更忽略改造](superpowers/plans/2026-12-15-package-lock-hotupdate-ignore.md) — 锁文件不再跟踪，真实依赖声明仍阻断热更。
- 2026-12-15：[三个归档场景包适配](superpowers/plans/2026-12-15-restore-scene-packages.md) — 固定发布绑定缺失时明确失败，禁止假成功。
- 2026-12-15：[短剧合片与改用现行场景](superpowers/plans/2026-12-15-scene-compose-new-scenes.md) — 受控 ffmpeg 拼整集，三包绑定现行发布场景。
- 2026-12-15：[代码场景包纳入仓库版本管理](superpowers/plans/2026-12-15-scene-packages-in-repo.md) — 三个代码场景包入库 `scene-packages/`。
- 2026-12-14：[本机文件路径上传素材](superpowers/plans/2026-12-14-aigc-local-asset-upload.md) — AIGC 代理的本机上传伴侣。
- 2026-12-14：[查看视频实际使用的提示词](superpowers/plans/2026-12-14-normalized-video-result.md) — 本人作品的只读展示。

按日期（新文件带日期前缀）：

- 2026-12-04：[tela-cli-provider-plan.md](superpowers/plans/2026-12-04-tela-cli-provider-plan.md) — Tela CLI Provider Implementation Plan
- 2026-12-05：[image-generation-local-prompt-skill-plan.md](superpowers/plans/2026-12-05-image-generation-local-prompt-skill-plan.md) — Local Image Prompt Skill
- 2026-12-05：[image-generation-unified-plan.md](superpowers/plans/2026-12-05-image-generation-unified-plan.md) — 生图场景三合一
- 2026-12-05：[qwen3-tts-mode-selection-plan.md](superpowers/plans/2026-12-05-qwen3-tts-mode-selection-plan.md) — Qwen3-TTS Scene Mode Selection
- 2026-12-05：[qwen3-tts-step-plan.md](superpowers/plans/2026-12-05-qwen3-tts-step-plan.md) — Qwen3-TTS Step
- 2026-12-05：[streamable-http-mcp-plan.md](superpowers/plans/2026-12-05-streamable-http-mcp-plan.md) — Streamable HTTP MCP
- 2026-12-05：[tela-reference-media-plan.md](superpowers/plans/2026-12-05-tela-reference-media-plan.md) — Tela 参考音视频
- 2026-12-06：[core-llm-retry-plan.md](superpowers/plans/2026-12-06-core-llm-retry-plan.md) — Core LLM Retry
- 2026-12-06：[video-postproc-plan.md](superpowers/plans/2026-12-06-video-postproc-plan.md) — Independent Video Post-processing
- 2026-12-07：[image-generation-gpt-size.md](superpowers/plans/2026-12-07-image-generation-gpt-size.md) — Image Generation GPT Size
- 2026-12-07：[image-generation-input-experience.md](superpowers/plans/2026-12-07-image-generation-input-experience.md) — 生图场景输入舱体验
- 2026-12-07：[image-generation-page-redesign.md](superpowers/plans/2026-12-07-image-generation-page-redesign.md) — 生图场景包页面重设计
- 2026-12-07：[step-level-concurrency.md](superpowers/plans/2026-12-07-step-level-concurrency.md) — Step-Level Concurrency
- 2026-12-07：[tela-serve-workbench-plan.md](superpowers/plans/2026-12-07-tela-serve-workbench-plan.md) — Tela Serve 常驻与显存让渡
- 2026-12-07：[video-scene-merge.md](superpowers/plans/2026-12-07-video-scene-merge.md) — AI Video Scene Merge
- 2026-12-11：[tela-0519-upgrade.md](superpowers/plans/2026-12-11-tela-0519-upgrade.md) — Tela 0.5.19 兼容升级
- 2026-12-11：[docs-files-governance.md](superpowers/plans/2026-12-11-docs-files-governance.md) — 文档与文件治理
- 2026-12-12：[image-workflow-compat.md](superpowers/plans/2026-12-12-image-workflow-compat.md) — 生图工作流契约兼容与长任务续租
- 2026-12-11：[backend-hot-update.md](superpowers/plans/2026-12-11-backend-hot-update.md) — 后端热更新：稳定 RuntimeHost 与版本化 Generation
- 2026-12-12：[v2-windows-provider-e2e.md](superpowers/plans/2026-12-12-v2-windows-provider-e2e.md) — v2 Windows provider E2E
- 2026-12-12：[refine-agents-and-ci-local.md](superpowers/plans/2026-12-12-refine-agents-and-ci-local.md) — 优化 AGENTS.md 约定与补齐 ci:local 门禁
- 2026-12-12：[cleanup-legacy-node-scripts.md](superpowers/plans/2026-12-12-cleanup-legacy-node-scripts.md) — 清理旧版 Node 运维与一次性修复脚本
- 2026-12-12：[workflow-speedup.md](superpowers/plans/2026-12-12-workflow-speedup.md) — 工作流提速：worktree 一键初始化与 reviewer 等待约定
- 2026-12-12：[decommission-legacy-node-server.md](superpowers/plans/2026-12-12-decommission-legacy-node-server.md) — 旧版 Node 服务退役与 Python/Bun 工具链迁移

旧计划（无日期，保留原名）：

- [aac-export-notification-race.md](superpowers/plans/aac-export-notification-race.md) — AAC media delivery and notification cancellation
- [indexed-reads-size-pilot.md](superpowers/plans/indexed-reads-size-pilot.md) — Indexed reads and compatibility pilot
- [package-submit-reconcile-plan.md](superpowers/plans/package-submit-reconcile-plan.md) — 套餐提交回执恢复计划
- [private-source-qwen-admin.md](superpowers/plans/private-source-qwen-admin.md) — Private source-mode Qwen administration
- [python-auth-private-pg.md](superpowers/plans/python-auth-private-pg.md) — Python 私有 PostgreSQL 身份权威
- [python-qwen-settings-private-patch.md](superpowers/plans/python-qwen-settings-private-patch.md) — Python 私有 Qwen 设置 PATCH
- [python-qwen-settings-read.md](superpowers/plans/python-qwen-settings-read.md) — Python 只读纵切：Qwen TTS 设置
- [python-qwen-settings-write-repository.md](superpowers/plans/python-qwen-settings-write-repository.md) — Python Qwen 设置：PostgreSQL 写仓储试点
- [python-run-queue-claim.md](superpowers/plans/python-run-queue-claim.md) — 免费合成运行：PostgreSQL 领用与重启恢复
- [staged-runtime-persistence.md](superpowers/plans/staged-runtime-persistence.md) — 分阶段重构：Python 后端、Bun 前端、PostgreSQL 单写
- [windows-node26-only-plan.md](superpowers/plans/windows-node26-only-plan.md) — Run AIGC CI only on Windows Node 26
- [workbench-reliability-plan.md](superpowers/plans/workbench-reliability-plan.md) — 工作台运行可靠性与性能修复计划
- [workbench-reliability-handoff.md](superpowers/plans/workbench-reliability-handoff.md) — PR #15 工作台修复交接

## 规格（`superpowers/specs/`）

按日期：

- 2026-12-04：[tela-cli-provider-design.md](superpowers/specs/2026-12-04-tela-cli-provider-design.md) — Tela CLI Provider Design
- 2026-12-05：[image-generation-local-prompt-skill-design.md](superpowers/specs/2026-12-05-image-generation-local-prompt-skill-design.md) — Local Image Prompt Skill Design
- 2026-12-05：[image-generation-unified-design.md](superpowers/specs/2026-12-05-image-generation-unified-design.md) — 生图场景三合一设计
- 2026-12-05：[qwen3-tts-mode-selection-design.md](superpowers/specs/2026-12-05-qwen3-tts-mode-selection-design.md) — Qwen3-TTS Scene Mode Selection
- 2026-12-05：[qwen3-tts-step-design.md](superpowers/specs/2026-12-05-qwen3-tts-step-design.md) — Qwen3-TTS 通用步骤设计
- 2026-12-05：[streamable-http-mcp-design.md](superpowers/specs/2026-12-05-streamable-http-mcp-design.md) — Streamable HTTP MCP 接入设计
- 2026-12-05：[tela-reference-media-design.md](superpowers/specs/2026-12-05-tela-reference-media-design.md) — Tela 参考音视频设计
- 2026-12-06：[core-llm-retry-design.md](superpowers/specs/2026-12-06-core-llm-retry-design.md) — Core LLM Retry Design
- 2026-12-06：[video-postprocess-design.md](superpowers/specs/2026-12-06-video-postprocess-design.md) — 独立视频补帧与超分设计
- 2026-12-07：[image-generation-gpt-size-design.md](superpowers/specs/2026-12-07-image-generation-gpt-size-design.md) — 生图场景 GPT 画幅映射设计
- 2026-12-07：[image-generation-page-redesign-design.md](superpowers/specs/2026-12-07-image-generation-page-redesign-design.md) — 生图场景包页面重设计
- 2026-12-07：[step-level-concurrency-design.md](superpowers/specs/2026-12-07-step-level-concurrency-design.md) — 步骤级并发调度设计
- 2026-12-07：[tela-serve-workbench-design.md](superpowers/specs/2026-12-07-tela-serve-workbench-design.md) — Tela Serve 常驻与显存让渡设计
- 2026-12-07：[video-scene-merge-design.md](superpowers/specs/2026-12-07-video-scene-merge-design.md) — 合并 AI 视频生成场景
- 2026-12-11：[docs-files-governance-design.md](superpowers/specs/2026-12-11-docs-files-governance-design.md) — 文档与文件治理设计
- 2026-12-11：[backend-hot-update-design.md](superpowers/specs/2026-12-11-backend-hot-update-design.md) — 后端热更新设计
- 2026-12-17：[step-level-concurrency-runtime-design.md](superpowers/specs/2026-12-17-step-level-concurrency-runtime-design.md) — 步骤级并发运行时设计（Python 后端）

## 生成物（不要手编）

以下 6 个文件固定在 `docs/` 根，由 `bun run docs:ai` 从 `backend/` 单一契约源生成，**不要手动编辑或移动**。路径固定是因为它们由 `bun run docs:ai` 生成，并由 `bun run docs:ai:check` 校验（部分文件还被 MCP 指南或契约测试引用）；改契约应改 `backend/contracts/` 生成源后重新生成，并用 `bun run docs:ai:check` 校验漂移。

- [ai-foundation.md](ai-foundation.md) — AI 基础能力与业务操作覆盖。
- [ai-operator.md](ai-operator.md) — AI 工作台操作手册（伞式目录）。
- [ai-operator-changelog.md](ai-operator-changelog.md) — AI 操作手册的历史版本变更记录。
- [ai-tools.md](ai-tools.md) — MCP 工具面：实际挂载的入口与工具清单。
- [ai-operations.md](ai-operations.md) — HTTP 操作目录（含每个操作的 MCP 投影字段）。
- [ai-openapi.json](ai-openapi.json) — 机器可读的 OpenAPI 契约。

## 归属规则与脚本

- 文档与文件的归属、命名和根目录白名单：[AGENTS.md](../AGENTS.md)。
- 脚本职责分组与命名约定见 [scripts/README.md](../scripts/README.md)。
