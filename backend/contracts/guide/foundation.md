# AI 基础能力

由 bun run docs:ai 生成；契约 1.7.31。当前 163 个业务操作，功能与请求定义同源。

## 功能覆盖

每个功能列出它使用的操作名与副作用。HTTP 方法与路径不再在这里重复：见 ai-operations.md（HTTP 操作目录）与 ai-openapi.json；MCP 实际暴露面见 ai-tools.md。也可用 get_workbench 的 features[].operations 或 list_capabilities 实时读取。

### workflow-step-fallback

通用单次步骤 fallback：按明确错误码与前序条件选择后续回退步骤，主步骤保留 failed 和 fallbackStepId。生图场景的发布流程中，所有本地路径先加载独立 H3 Image skill.md，再由 core.llm 结合用户提示与有序图像附件改写；发布快照固定选择 provider 和 group/my-chat，实际可用性取决于当前注册表。本地提示词步骤失败时终止、不降级到原提示词。1MP 自动路径的明确 GPT 失败经同一提示词技能回退后交给 Tela；2/4MP 跳过 GPT 强制本地；1MP GPT 成功不运行改写步骤。发布前可只读校验，执行可能计费。

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `get_own_step_result` | read |
| `resume_run` | execute |
| `preview_rerun` | read |
| `rerun` | execute |

### qwen3-tts-step

不依赖 ComfyUI 的本机 Qwen3-TTS 通用步骤：管理员配置独立 Python runner，步骤输入文本、预设声线、声音描述及可选当前运行参考音频；auto 模式优先参考音频 voice_clone，其次声音描述 voice_design，最后回退 custom_voice 预设声线；显式模式可覆盖。执行后归档一个 audio_list。配置、检查、草稿、校验和发布不调用模型，只有实际运行才生成；服务端固定 runner 参数与当前运行媒体边界，响应丢失按原 runId 对账。机器契约 x-qwen3-tts v1。

| 工具 | 副作用 |
| --- | --- |
| `get_qwen_tts_settings` | read |
| `update_qwen_tts_settings` | write |
| `check_qwen_tts` | execute |
| `list_capabilities` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### tela-cli

本机 MiniMax H3 的 Tela CLI、角色 LoRA 与 sigma 配置；场景校验、发布和运行复用权威服务。Tela 单次最多一段参考视频和一段参考音频，参考音频作为 --ref 传入；多段参考音频复用 ComfyUI 的 ref_audios 多路绑定。

| 工具 | 副作用 |
| --- | --- |
| `get_tela_settings` | read |
| `update_tela_settings` | write |
| `check_tela` | execute |
| `list_tela_models` | read |
| `list_capabilities` | read |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |

### scene-packages

场景包=用户面的产品单元，场景降级为包内部件。包草稿声明包级输入 + 有序组件项（每项固定 sceneId+versionId + 输入绑定），绑定三态：input（取包输入）、literal（固定值）、previous（取前序项产出 <项ID>.<输出键>，可用 selection all/item 取值）。创建/更新校验：项ID唯一、只能引用更早项、组件必须已发布、组件必填输入必须被绑定或被默认值覆盖。发布时把组件发布版**内嵌**成自包含快照（scene/workflow/optionPresets），因此组件场景之后改版或删除都不会让已发布的包悬空；发布用 publicationId 对账，重复调用不重复发布。运行：一次预扣全部上限价（包级资金，子运行不各自扣费），随后逐项串行提交为普通运行——复用现有队列、审核、续跑、归档与媒体权限，不新建状态机；遇失败/取消即停。confirmAfter 项完成后包运行进入 waiting_confirm：approve 复用该项继续剩余项，redo 重跑本项并再次等待；已确认的前段不重复生成。包级结算按已完成项计费并退还差额。**服务页面**：包草稿的 presentation 随发布快照固化，决定用户打开这个包时看到的页面；layout=page（默认，介绍型整页，page 区块 hero/features/gallery/steps/text/form/results/faq/cta 有序组合，form 最多 1 个）或 layout=workspace（工具型工作台：左控制栏+右结果画布，结果常驻、提交后原地出结果；高频出图/改图类优先用它，此时不能再配 form/results 区块，文案在 workspace 里给）。未知 type、重复 form、布局冲突与非法链接在保存/发布时拒绝；省略 page 时合成默认页。presentation 只影响展示；字段与校验见手册 §13。原始输入见 get_own_package_run_inputs。授权单元是 packageIds；管理员不受限。

| 工具 | 副作用 |
| --- | --- |
| `list_available_packages` | read |
| `get_available_package` | read |
| `prepare_own_package` | read |
| `submit_own_package` | execute |
| `list_own_package_runs` | read |
| `get_own_package_run` | read |
| `get_own_package_run_inputs` | read |
| `get_own_package_outputs` | read |
| `get_own_package_state` | read |
| `confirm_own_package_item` | execute |
| `cancel_own_package_run` | write |
| `list_package_drafts` | read |
| `get_package_draft` | read |
| `create_package_draft` | write |
| `update_package_draft` | write |
| `publish_package` | write |
| `set_user_package_access` | write |
| `get_own_credits` | read |
| `redeem_own_code` | write |
| `list_own_runs` | read |
| `get_own_run` | read |

### credits-and-redeem

积分与卡密（SaaS 计费单位，不是上游成本镜像）。定价写在场景草稿 scene.pricing 并随发布快照固化；只能给会调外部服务的步骤定价（comfyui 非纯拼接 / core.http_request / core.llm）。per_call 按次、per_item 按成功项，前序来源必须声明 maxItems 作为上限。时序：prepare 返回 costPlan 与余额 → submit 按上限预扣（402 CREDIT_INSUFFICIENT 不入队）→ 终态按成功产出结算并退差额，charged 不超过预扣、永不补扣；复用项不重复计费。账本 append-only，幂等键 run_reserve:<runId>/run_settle:<runId>，丢回执按同一 runId 对账。单账户在跑上限 ZANE_MAX_ACTIVE_RUNS_PER_USER 超出 429 USER_RUN_LIMIT_REACHED。卡密明文保存在本机 PostgreSQL，`create_redeem_batch` 幂等（同 batchId 重复提交返回原批次与明文，created=false），`list_redeem_codes` 可随时逐张回读完整卡密与状态（仅管理员，不进用户端/日志/运行记录），旧批次 recoverable=false 只有末四位；作废有单张 `void_redeem_code` 与整批 `void_redeem_batch`：已兑换的码也可以作废（退款场景），默认 reclaim=true 按面值从兑换人账户收回并写 cdk_refund 负向流水（幂等键 cdk_refund:<codeId>）；余额不足不阻止作废，扣到余额为 0 为止，未收回的差额在 shortfall（单张）与 shortfall/partial（整批）返回，永不产生负余额；reclaim=false 只作废不退分，includeRedeemed=false 退回「只作废未使用的」旧行为；卡即身份，兑换人失去最后一枚有效卡时账户自动停用（suspendedUsers 返回）并让既有会话/AI 凭证立即失效，兑换新卡即恢复，多卡用户不受单张作废影响；他人已用/不存在/作废统一 REDEEM_CODE_INVALID 防枚举。自助注册默认关闭（ZANE_SELF_SIGNUP），新账号空场景授权。口径与时序细节见手册 §12 与 x-credits 契约。

| 工具 | 副作用 |
| --- | --- |
| `get_own_credits` | read |
| `list_own_credit_entries` | read |
| `redeem_own_code` | write |
| `list_redeem_batches` | read |
| `list_redeem_codes` | read |
| `create_redeem_batch` | write |
| `void_redeem_code` | write |
| `void_redeem_batch` | write |
| `adjust_user_credits` | write |
| `get_credit_reconciliation` | read |
| `prepare_own_scene` | read |
| `submit_own_scene` | execute |
| `resume_own_run` | execute |
| `get_scene` | read |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `publish_scene` | write |
| `get_current_user` | read |
| `list_users` | read |
| `get_user` | read |
| `create_user` | write |
| `set_user_scene_access` | write |
| `get_own_run` | read |
| `list_available_scenes` | read |

### generic-start-condition

通用开始条件startCondition：每个步骤（comfyui/手动/能力/旧条件节点）都可声明match(all|any)+rules（左值引用input/前序step输出，运算符equals/not_equals/greater_than/greater_or_equal/less_than/less_or_equal/contains/not_contains/is_empty/is_not_empty，右侧为字面量或另一个引用，字面量 rightValue 可省略并按空串处理）；规则不满足时该步骤整步跳过、逐项模式下按项跳过，其声明输出按null参与下游引用，模型与外部服务不会被调用也不计费。开始条件必须在提交前通过引用存在性与结构校验（引用后续步骤/未知引用/空规则/无效匹配方式均拒绝），重做规划按其引用步骤失效旧结果。旧core.condition条件步骤、runCondition与data.select条件选择保留为compatibilityOnly仅兼容已发布快照，新场景不再需要它们：分支跳过由开始条件+null输出表达。配置不发布不执行，发布快照固定后行为才生效，历史运行不自动替换。

| 工具 | 副作用 |
| --- | --- |
| `list_capabilities` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `preview_rerun` | read |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### custom-code-step

通用自定义代码基础步骤core.code：在隔离沙箱（worker_thread + node:vm，每次执行单worker；上下文为无原型global并禁用字符串代码生成，且宿主不向沙箱传递任何函数对象，因此用户代码无法经constructor/原型链逃逸到宿主process、文件系统或子进程；128MB内存上限、200–60000毫秒超时、同步死循环由vm超时终止、失控Promise与外部取消强制终止）执行本地JavaScript，用于新场景的数据传递、模板拼装、条件控制和结构化计算；沙箱自身不读写文件、不联网、不调用模型、不计费（可选本地导出与可选本地文件读取都由宿主在沙箱之外代执行，见core-code-local-export与core-code-file-access）。用户代码以async function体书写，顶层return对象键对应声明的输出端口；输入按声明端口以JSON进入沙箱，媒体值以只读[{filename}]投影进入（只暴露数量/顺序/文件名）；输出必须齐声明端口与text/number/boolean/json/image_list/video_list/audio_list类型，缺失、额外、不可序列化和超大返回都是明确失败；媒体输出端口返回文件名数组（字符串或{filename}），只按filename选择、排序或合并本步骤声明输入里已有的媒体（可重复、可重排），不产生、不改名、不暴露媒体字节/路径/URL，引用不存在文件或类型不符即失败；console日志仅失败时作为错误上下文。代码/端口/超时通过草稿编辑，发布快照固定后才在提交执行时运行，取消即终止沙箱；配置和预检不执行代码。既有发布快照不自动替换；text.template、core.manual、media.select_references、media.image_layout仅保留旧流程兼容。机器契约x-code-step v1。

| 工具 | 副作用 |
| --- | --- |
| `list_capabilities` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### llm-step

通用大模型调用基础步骤core.llm：始终通过「集成连接 → 直连模型提供商」注册表执行，不读取任何旧网关 Profile 或网关密钥。capabilityConfig.providerId 选择 list_direct_llm_providers 返回的稳定提供商 ID，可选 capabilityConfig.model 覆盖模型；省略 providerId 时使用保留的默认提供商（兼容 1.5.39 单例或环境默认值），省略 model 时使用该提供商的第一个模型，都没有则在请求前明确失败。capabilityConfig.systemPrompt 作为独立 system 消息发送；capabilityConfig.skillRef 可引用 input.<key> 或 step.<id>.outputs.<key> 的文本（可带 JSON 路径，多个用换行/逗号分隔），用于把 core.code 用 fileAccess 读出的 SKILL.md 等技能正文作为系统指令，原样发送不剥 frontmatter、不裁剪；与 systemPrompt 同时填写时固定文本在前。声明为 image_list/video_list 的步骤输入会作为多模态附件发送，沿用有界抽帧、压缩与 10MB 内联预算。capabilityConfig.outputMode 支持 json（默认，严格字段校验与单一家族修复）和 text（恰好一个 text 输出端口，原样返回模型回复；trim 后空白视为失败）。请求按提供商协议发出：openai-chat 为 POST <baseUrl>/chat/completions，anthropic 为 POST <baseUrl>/messages（x-api-key + anthropic-version 2023-06-01）。capabilityConfig.retries 可选 0–2 的整数，默认 0；仅对明确的 HTTP 408/429/500/502/503/504/524 和 text 模式空白回复作额外请求，鉴权、其他 4xx、网络故障、超时和输出解析失败不重试。每次重试共用步骤超时预算并记录不含上游正文/密钥的警告；补全非幂等，重试可能重复计费。密钥明文存本机 PostgreSQL、读接口永不回显明文、只回掩码、不进运行记录/发布快照/日志/导出；apiKey 为空时回退 apiKeyEnv 指向的服务进程环境变量。配置、预检与查询模型不调用模型，只有提交执行才可能计费。机器契约 x-core-llm-retry v1、x-llm-step v1 与 x-direct-llm v3。

| 工具 | 副作用 |
| --- | --- |
| `list_capabilities` | read |
| `list_direct_llm_providers` | read |
| `get_direct_llm_provider` | read |
| `create_direct_llm_provider` | write |
| `update_direct_llm_provider` | write |
| `delete_direct_llm_provider` | write |
| `query_direct_llm_models` | write |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### mcp-tool-step

系统 MCP 服务（Streamable HTTP，允许本机/内网）与通用步骤 core.mcp_tool：配置只存 URL 与令牌变量名（值永不落库/回显/进日志），发现不调用工具、不生成、不计费；步骤按 connectionId+toolName 选工具，arguments 为 JSON 模板，referenceImages 只读本运行图片；异步任务 id 写入运行归档后只查同一任务，续跑不重复生成。详见 §1.7 与 x-mcp-connections v1。

| 工具 | 副作用 |
| --- | --- |
| `list_mcp_servers` | read |
| `get_mcp_server` | read |
| `create_mcp_server` | write |
| `update_mcp_server` | write |
| `delete_mcp_server` | write |
| `discover_mcp_tools` | write |
| `list_capabilities` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### third-party-json-request

通用第三方JSON HTTP/HTTPS请求基础步骤：固定公网地址（HTTP/HTTPS、任意端口，支持公网IP字面量；拒绝本机/内网/回环/链路本地/保留IP和本机/内网域名）、服务端环境变量鉴权、声明输入模板、超时和响应大小边界；DNS解析结果固定并拒绝非公网地址、重定向、敏感URL参数和本地媒体路径；HTTP为明文传输，密钥不经TLS保护，能使用HTTPS时优先；配置/预检不调用第三方，发布快照固定后执行才发出一次请求，状态码/JSON或文本响应按步骤结果读取（可按场景只声明images输出）；默认一次请求，显式retries(0–5)与retryDelaySeconds(0–30)按指数退避只重试网络失败、超时和HTTP 408/429/500/502/503/504/524，重试会重发同一请求、可能重复计费或重复变更第三方状态（524为边缘节点等待源站超时，源站可能仍在生成），确定性错误（4xx、无效JSON、响应过大、图片解码失败、非公网地址、凭证缺失、配置/输入错误）立即失败不重试，取消运行中断等待；确定性失败时以步骤warnings追加有界脱敏的上游响应摘要（先按4096字节截断再解码、redactErrorText脱敏、600字符截断并标记，空响应体不生成），用于区分参数被拒与内容策略拦截，而抛出的错误消息、错误码与details.status保持既有契约；最终失败返回最后一次原始错误码。普通ComfyUI生图优先core.comfyui；multipart扩展按声明映射上传当前运行的已授权图片——本运行归档的图片，或本运行内已上传/上游产出的ComfyUI图片附件（没有运行内归档副本，按配置的ComfyUI地址取回原字节，只接受普通文件名/子目录段），显式开启multipartLocalFiles（默认false）后还可读取管理员本地导出根目录内的真实文件（与core.code的localExport/fileAccess共用同一授权边界，取真实路径校验包含性，拒绝越界与符号链接逃逸，未配置根目录时该来源不可用），拒绝任意路径、其他运行的文件与预览URL；可解码base64响应为可选images并沿用归档/鉴权/分页，原base64明确标记省略。保留JSON旧模式，不做异步轮询、不保存第三方密钥。

| 工具 | 副作用 |
| --- | --- |
| `list_capabilities` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### comfy-static-switch

精简长文基础组合：旧版data.zip可选ordinalField校验1-based连续整数序号（仅兼容已发布快照，新场景用core.code做同类校验）；逐项JSON来源内媒体与上游输出共用归档，保持新运行的carry恢复匹配。单工作流上下文切换：运行绑定后仅对可证明静态Boolean的内置ComfySwitchNode断开未选中可选输入；未知、循环和自定义选择器不处理，保留所有节点/输出和其他消费者，不执行表达式或节点。显式空可选视频清除原图示例路径，选中必需输入仍校验；同服务支持HTTP/MCP、固定发布及恢复，配置不生成、旧版不迁移。机器契约x-comfy-static-switch v1。

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `submit_scene` | execute |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `resume_own_run` | execute |

### comfy-ui-routing

UI格式ComfyUI图在同一转换服务解析前端Reroute链与扇出，保留真实源与出口，拒绝循环/缺失/多来源/非法出口；不修改原文件、场景或发布；API图不变。配置复用现有场景编辑和固定发布执行工具，恢复遵循真实状态且可能计费，错误不自动重试。机器契约x-comfy-ui-routing v1。

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `update_scene_draft` | write |
| `submit_scene` | execute |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `resume_own_run` | execute |

### for-each-carry

通用步骤for_each可选execution.carry串行状态传递，不新增视频专用执行器或状态库；上一项输出保持声明类型，首项可选种子或null，boolean hasPrevious与0基index；失败停止、连续匹配前缀续跑、单项重做/反馈失效后缀，替换保留该项重算后续；结果沿用逐项分页/revision，配置不发布/生成，旧快照不迁移。

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `preview_rerun` | read |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### for-each-checkpoint-and-concurrency

for_each 步骤的两个通用可选配置，仍然只用基础步骤组合、不新增场景专用执行器。①execution.reviewAfterItems=N（仅mode=for_each）：第N项完成后暂停一次等待人工确认，用于「先出2张确认、再出剩余」而不必把批次拆成两个步骤。它是调度屏障——第N项完成前不派发第N项及其后的项，因此pendingReview（scope=batch_items、afterItems=N）出现时恰好完成N项，并发不会越过该点；该步骤保持running而非completed。approve复用已完成的前N项继续剩余项且不再在该点暂停；redo只重做截至该点的那一段并再次暂停（新reviewId）；两种动作都不重复生成已确认的前段，也不支持outputs编辑（逐项步骤仍只能退回重做）。它与步骤结尾的review.enabled相互独立、可同时配置，确认说明沿用review.instruction；N不小于遍历项数时不触发并在步骤warnings记录「审核点第N项未触发」；onError=stop或carry出现失败时按原失败路径处理，不伪装成确认点。②execution.maxConcurrencyRef=input.<key>：并发取自本场景已声明的number输入，与静态maxConcurrency互斥、与carry互斥（carry恒串行）。留空=不限制（取32，仍受步骤级 GPU/通用并发上限与 ComfyUI 全局并发预算 ZANE_COMFYUI_MAX_CONCURRENCY 约束）；0、负数、小数、超过32或非数字在validate_scene_draft/prepare_scene/submit_scene返回400 INVALID_ITERATION_CONCURRENCY，不在运行中途静默回退成串行。生效并发恒取min(解析值,本次遍历项数)。未声明这两个字段的for_each、已发布快照与历史运行行为逐字节不变；配置、预检与发布都不调用模型、不生成、不计费。

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_run` | read |
| `wait_run` | read |
| `get_step_result` | read |
| `review_run` | execute |
| `resume_run` | execute |
| `preview_rerun` | read |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_run` | read |
| `wait_own_run` | read |
| `get_own_step_result` | read |
| `review_own_run` | execute |
| `resume_own_run` | execute |

### for-each-item-retry

for_each 步骤的可选逐项瞬时重试，仍然只用基础步骤组合、不新增场景专用执行器。execution.itemRetries=0–3（默认0=与历史逐字节一致只执行一次）与可选 execution.itemRetryDelaySeconds=0–60（默认5，指数退避、上限60）只对带 transient 标记的 LlmOutputParseError（上游半途断流导致的输出解析失败）生效，按错误类型判类而非匹配文案；鉴权401/403、参数/校验、schema/契约不符、业务4xx、取消、直连模型与其他失败一律不重试。重试发生在单项内部，项序、reviewAfterItems 调度屏障与 carry 连续完成前缀复用边界都不改变；每次重试在该项 warnings 追加一条（第几项第几次尝试、原因、等待秒数、重试会再次调用模型并可能计费），等待用可中断延时，取消运行立即停止且不再发起下一次尝试；重试耗尽后按原 onError=stop/carry 失败路径处理，错误取最后一次。负数、小数、超过上限、非数字或用于非 for_each 步骤在 validate_scene_draft/prepare_scene/submit_scene 返回 400 INVALID_WORKFLOW，不静默回退。未声明这两个字段的 for_each、已发布快照与历史运行行为逐字节不变；配置与预检不调用模型、不生成、不计费。机器契约 x-for-each-item-retry v1。

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `preview_rerun` | read |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### public-user-security

可选用户专用监听入口，复用同一服务/PostgreSQL；显式用户操作与本人媒体白名单，管理初始化/旧管理API/管理员凭证不可达；get_workbench发现入口和登录策略，进程内有界账户/可信来源窗口与并行密码校验限流，429可操作重试时间；公网/生产错误脱敏保留code/requestId/revision。管理入口默认回环；开启用户入口时把管理入口绑到非回环需显式ZANE_ALLOW_LAN_INGRESS=true（缺省fail closed，只改监听绑定，不放宽白名单/角色/初始化，仍须防火墙限制来源），用户入口自身用ZANE_PUBLIC_USER_HOST=0.0.0.0直接开放。TLS代理、额度、上传与Agent隔离不在本轮。

| 工具 | 副作用 |
| --- | --- |
| `get_workbench` | read |
| `get_current_user` | read |

### core-code-local-export

core.code 可选本地导出：步骤可声明 capabilityConfig.localExport={enabled:true,planKey?,onConflict?}，由用户代码返回 {items:[{source,target}]} 计划，宿主在沙箱之外执行真正的写盘。沙箱本身始终没有文件系统访问，也拿不到写权限或真实根路径，用户代码只能给出「哪个已声明输入的媒体写到哪个目标」；因此这不放宽隔离。写入仅允许落在管理员配置的 local-export 根目录内部：root 经 HTTP/MCP get_local_export/update_local_export 以 revision 保护保存在 PostgreSQL 单例（未配置则整步失败 LOCAL_EXPORT_DISABLED），每个 target 归一化后必须仍在根目录内，.. 逃逸拒绝且报 LOCAL_EXPORT_OUTSIDE_ROOT 而非被中和，已存在父级经符号链接指向根外同样拒绝；source 必须是本步骤声明输入端口里真实存在的媒体文件名：已归档媒体按本运行及授权来源运行的归档读取（局部重做/续跑复用祖先媒体同样可读），本运行内刚由 ComfyUI 生成、尚未归档的媒体（归档发生在流程末尾）按配置的 comfyuiBaseUrl 取回该产物；任意外部 URL 与其它未归档媒体仍明确失败。单文件32MB、单次总量512MB、最多144项，越限即失败。写入走临时文件加原子改名，onConflict 默认overwrite（重跑取最新），可选skip/fail；计划先全量校验再写盘，一项非法不产生半写结果。步骤声明 local_export(json) 输出端口时记录逐项 bytes/sha256/status。配置、草稿校验与预检都不写文件，只有提交执行才落盘，也不调用模型、不计费；历史运行与已发布快照不自动替换。机器契约 x-local-export v1 与 x-code-step。

| 工具 | 副作用 |
| --- | --- |
| `get_local_export` | read |
| `update_local_export` | write |
| `list_capabilities` | read |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### core-code-file-access

core.code 可选本地文件读取：capabilityConfig.fileAccess={enabled:true} 时沙箱内出现只读对象 zane.fs，可 list(相对路径) 列出目录、stat(相对路径) 查看元数据、readText(相对路径) 读取文本内容；调用由宿主在沙箱之外执行，沙箱本身始终没有文件系统访问与写权限。读取与写入共用同一个管理员配置的 local-export 根目录（唯一授权边界，经 get_local_export/update_local_export 以 revision 保护保存；未配置报 FILE_ACCESS_DISABLED），两者独立开关。路径相对根目录解析，越界与指向根外的符号链接都拒绝。list/stat 只返回文件名、根内绝对路径、类型与字节数；readText 只返回 UTF-8 文本（用于从动作/提示词这类多行文本里挑一行），单次上限1MB、超出报 FILE_TOO_LARGE，读到的文本不执行、不解析、不写回，也不写入/删除/重命名任何文件；list 按名称排序、单次最多500项，stat 对不存在路径返回 exists:false。返回的根内绝对路径可供下游步骤使用（例如作为 ComfyUI 输入上传）。宿主不向沙箱传函数对象，不放宽既有逃逸隔离；关闭（默认）时 zane 不存在。配置、校验与预检都不读文件，只有提交执行才真实读取，不调用模型、不计费。机器契约 x-local-file-access v1。

| 工具 | 副作用 |
| --- | --- |
| `get_local_export` | read |
| `update_local_export` | write |
| `list_capabilities` | read |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `resume_run` | execute |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### system-task-concurrency

系统单例按 revision 配置步骤级并发：GPU 步骤池涵盖 ComfyUI、Tela、Qwen3-TTS 与视频后处理，其余提示词/远程 LLM/HTTP/代码步骤使用通用池；任务本身可同时推进，只有实际步骤申请名额。上限即时影响后续 admission，已取得名额的步骤不被打断；等待步骤不写 startedAt。保存回执丢失后读取同一单例对账。

| 工具 | 副作用 |
| --- | --- |
| `get_task_concurrency` | read |
| `update_task_concurrency` | write |

### run-event-webhook

管理员通过 UI、HTTP 或 MCP 读写同一份运行事件通知配置。revision 保护保存，Webhook 地址只回掩码。可选 Discord、Slack、飞书或通用 JSON，指定事件白名单与 5–300 秒聚合窗口。保存配置后可向已保存地址发送固定测试消息，读取配置可查看本进程投递统计。机器契约 x-notification-webhook v2，手册 §10.4。

| 工具 | 副作用 |
| --- | --- |
| `get_notification_webhook` | read |
| `update_notification_webhook` | write |
| `test_notification_webhook` | write |

### local-media-view

查看运行结果里已记录的本机媒体文件（仅管理员）：GET /api/v1/runs/{runId}/local-media，按 (stepId,itemIndex,outputKey,mediaIndex) 坐标定位，浏览器据此把 core.code fileAccess 写进 text/json 输出的角色图、参考图等直接显示。此前这类值既解析不出可预览地址、也不被 output-media 接受（它只服务声明为媒体类型的输出），所以界面上完全看不到图。客户端只提交坐标、不提交路径：服务端从运行记录重新解析该值，并要求它落在管理员配置的 local-export 根目录内部（越界与符号链接逃逸都拒绝，未配置根目录报 FILE_ACCESS_DISABLED，文件缺失 404）。因此它不是任意文件读取代理，可读范围与 core.code fileAccess 完全相同，也不进入用户专用入口。支持 HEAD/Range 与 w 显示缩放（图片返回 WebP 派生图，非图片或缩放失败回退原字节）。只读：不写文件、不生成媒体、不调用模型、不计费。机器契约 x-local-media v1。

| 工具 | 副作用 |
| --- | --- |
| `get_local_export` | read |
| `update_local_export` | write |
| `get_step_result` | read |
| `get_run_outputs` | read |
| `get_run` | read |
| `list_runs` | read |
| `list_capabilities` | read |

### workbench-metrics

管理员只读运行时指标快照：进程内存/运行时长与运行队列（步骤上限 maxActiveGpuSteps/maxActiveGeneralSteps；运行生命周期 activeRuns/queuedRuns/preparingRuns；步骤资源计数 gpuActiveSteps/gpuQueuedSteps/generalActiveSteps/generalQueuedSteps；已弃用别名 active/queued/preparing 与 comfyuiActive/comfyuiQueued/generalActive/generalQueued 分别等同运行与步骤计数；accepting/ready、未完成状态计数），diagnostics=1 时附带 PostgreSQL PRAGMA quick_check。只读、不分页、不暴露场景内容、运行明细或凭据，不执行任何变更；供监控面板与 AI 巡检使用。

| 工具 | 副作用 |
| --- | --- |
| `get_system_metrics` | read |

### bottleneck-observability

管理员只读瓶颈报告按资源池与provider汇总有界运行与队列耗时，不读内容明细不写库。详见手册 §10.5。

| 工具 | 副作用 |
| --- | --- |
| `get_bottleneck_report` | read |

### system-logs

系统日志以 PostgreSQL 为权威存储：迁移 0003 创建 system_logs（sequence、event_id、occurred_at、level、event、fields_jsonb 与关联筛选列）和单行 system_log_meta（store_id、revision、purged_count）。log() 落库前脱敏并裁剪，由独立 LogWriter 有界批量写入；进程缓冲只用于未落库/pending 及读库失败的降级视图，不写 JSONL 文件。已落库记录跨重启保留，admin/public/hotupdate 复用 writer，release 更新不关闭旧 writer。

GET /api/v1/maintenance/logs（get_maintenance_logs；旧名称 get_system_logs）在数据库连接打开时始终查库，即便本进程没有配置 writer。source=database、persisted=true 表示持久化页面；读库异常退回 source=process、persisted=false，并标明 fallback/readFailure。pending 包括排队与在途未提交记录，dropped 表示未落库丢弃，purged 是数据库累计保留清理条数；页面显示“已持久化/仅本进程/待写N/已清理N/降级原因”，不能把降级空页当成没有日志。

筛选支持 level 最低等级、event/excludeEvent 单个前缀、q、requestId、runId（含 sourceRunId/newRunId/parentRunId）、sceneId、packageRunId、releaseId、since/until，limit=1–200。sequence 降序 keyset 游标绑定筛选指纹与持久 store_id，因此跨重启与热更新有效；插入事务 advisory lock 保证 sequence 提交顺序。换筛选返回 400 INVALID_LOG_CURSOR；锚点被保留策略清理返回 409 LOG_CURSOR_STALE（retainedFromSequence/revision），需重读第一页。降级视图的进程游标不能跨重启或与 DB 游标混用。

ZANE_LOG_DB_ENABLED 默认 true；ZANE_LOG_DB_MAX_ROWS 默认 200000（1000–2000000），ZANE_LOG_RETENTION_DAYS 默认 14（1–365），writer 每 900 秒有界清理，更新 purged_count/revision；查询不清理。ZANE_LOG_BUFFER_ENTRIES 默认 2000（100–20000）只影响 pending/降级窗口；ZANE_LOG_STDERR 默认 true，ZANE_LOG_HEALTH 默认关闭，ZANE_LOG_LEVEL 控制采集下限。关闭本进程写入不会禁止读取历史。

凭证、提示词、正文、输入/输出整值 REDACTED；errorCode/status/stepId/runId 保留定位，短 errorSummary 脱敏后裁剪，不能外泄正文或密钥。事件统一 step.* / step.item.* 和 run.completed/run.failed/run.cancelled，provider.* 与 hotupdate.* 有中文分类标签。日志是旁路，不参与状态机。

运维文件仍只读 APP_DATA_DIR 下白名单 watchdog.log、watchdog-server.log、server.stdout.log、server.stderr.log、zane-server.stdout.log、zane-server.stderr.log；不接受任意路径，不写、不轮转、不删除文件。默认尾部 200 行，最大 2000，超过 4MB 只扫末尾并返回 scannedWholeFile/scannedBytes/complete/missing/truncated；totalLines/lineNumber 此时仅相对窗口。普通用户入口不提供日志读取。

| 工具 | 副作用 |
| --- | --- |
| `get_system_logs` | read |
| `get_ops_log` | read |

### ai-commerce-basic-composition

AI电商套图仅复用基础Writer/AIXG完整视觉设计、已授权媒体输入、严格列表对齐、ComfyUI与审核；直接生成包含所需文字/图形/版式的完整图片，交付模型原始成图，不含add_text、layout、无字底图限制、后置文案、条件排版或程序合成。商品和风格参考分离，固定计划ID、样张先确认、剩余逐张生成。列表配对与数量/唯一ID校验由core.code自定义代码完成（旧版data.zip仅兼容已发布快照）；参考图合并与成图交付由core.code媒体输出端口按filename选择本次输入的既有媒体（不产生新媒体、不暴露路径/URL），模板不再使用已退役的media.select_references步骤；已授权媒体输入直接绑定到模型/ComfyUI步骤，steps.inputs.referenceType显式标注JSON内媒体供审核恢复后真实附件使用，基础ComfyUI的outputMediaCounts逐次校验准确媒体数量，不用总数掩盖错配；草稿不自动发布，旧电商快照/历史不迁移。

| 工具 | 副作用 |
| --- | --- |
| `list_capabilities` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |
| `review_run` | execute |
| `preview_rerun` | read |
| `rerun` | execute |
| `submit_own_scene` | execute |
| `get_own_step_result` | read |
| `review_own_run` | execute |

### generic-run-media-export

按最终/步骤/逐项媒体输出读取终态归档ZIP信息，HTTP/MCP/UI共用只读导出服务；只读已授权本运行及祖先归档，不读取任意路径或下载远程媒体，不调用模型。返回revision、计数、incomplete和需鉴权下载地址；旧revision409。普通用户实时身份/场景授权/归属，HEAD与下载同权限；元数据不塞媒体列表，详细结果复用分页工具。MCP get_run_image/get_own_run_image 用相同 revision 和归属边界读取单张归档图片并返回 image 内容块，单张上限20MB。新增 GET /api/v1/self/runs/{runId}/media-file：按同一 revision/归属校验直接返回单张图片或音频原始字节（附件名、ETag、sha256），供调用方自行保存，不产生ZIP；新增管理员 land_run_media：把单张图片/音频原子写入 local-export 根目录内（扩展名必须与归档一致，onConflict 默认skip，相同内容幂等返回skipped_identical），供自动化取文件本体。

| 工具 | 副作用 |
| --- | --- |
| `get_run_media_export` | read |
| `get_own_run_media_export` | read |
| `land_run_media` | write |
| `get_run_outputs` | read |
| `get_step_result` | read |
| `get_own_outputs` | read |
| `get_own_step_result` | read |

### safe-workbench-upgrade

本机专用升级管理脚本在隔离源码快照先执行完整check，再等待queued/running/preparing/waiting归零，核验新鲜实例、通过现有生命周期备份PostgreSQL并正常切换。UUID运维回执不另建业务任务库；未知停机/激活回执按原ID对账、不重放。候选启动先隔离业务请求，健康就绪后明确激活；不重启模型/ComfyUI、不审批、不自动续跑。HTTP/MCP管理员只读升级状态；用户只读当前release并提示手动保存后刷新。运维执行限定本机CLI，不暴露HTTP/MCP任意执行代理。

| 工具 | 副作用 |
| --- | --- |
| `get_workbench_upgrade` | read |
| `get_runtime_release` | read |

### h3-prompt-section-format

H3生成前用通用段落标题归一化处理英文大小写/水平缩进与明确详细描述别名，六段缺失/重复/顺序不一致只给warnings，不阻断执行；步骤/逐项通用warn在外部执行前持久化，UI显示⚠，HTTP/MCP按同一记录分页读取；不猜缺失段落、不改正文/镜头内容，原AIXG输出不变、实际prompt与prompt_warnings写入既有applied_shot，缺段不截掉可能包含动作/对白的尾部，追加禁音乐策略；固定快照和授权沿用原服务，读取不生成，显式续跑复用完成Writer/AIXG只重做未完成生成步骤，原runId不重投

| 工具 | 副作用 |
| --- | --- |
| `get_run` | read |
| `get_step_result` | read |
| `resume_run` | execute |
| `preview_rerun` | read |
| `get_own_run` | read |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### model-output-json

所有基础模型步骤共用完整JSON解析与声明字段校验；仅一个提前闭合顶层对象的多余括号或字符串内原始LF/CR/TAB可确定性修复，不组合修复；全回复解析且禁止未知/缺失/重复顶层字段，保留全部解码值并记录不含正文的修复日志；不截断、不提取首对象、不重试模型、不改历史运行，类型仍按既有输出契约校验。失败读原runId对账，显式续跑仍可能重新调用未checkpoint步骤

| 工具 | 副作用 |
| --- | --- |
| `submit_scene` | execute |
| `get_run` | read |
| `get_step_result` | read |
| `resume_run` | execute |
| `submit_own_scene` | execute |
| `get_own_run` | read |
| `get_own_step_result` | read |
| `resume_own_run` | execute |

### system-feedback

普通用户提交/按ID对账/分页查看本人系统反馈；仅管理员完整读取、revision保护回复和处理状态，不注入Agent或触发模型；普通审核不接受Agent反馈

| 工具 | 副作用 |
| --- | --- |
| `submit_system_feedback` | write |
| `list_own_system_feedback` | read |
| `get_own_system_feedback` | read |
| `list_system_feedback` | read |
| `get_system_feedback` | read |
| `handle_system_feedback` | write |

### mcp-runtime-sync

用户执行start:prod时新鲜进程核验、持久化待审核/在途请求门禁、PostgreSQL备份和正常关闭；仅新后台就绪后替换本项目MCP适配子进程，保留既有 HTTP/MCP 调用连接并通知目录刷新；在途调用排空，回执丢失明确unknown且不重放。首次旧进程需客户端重载一次，不重启直连模型提供商或ComfyUI，也不向AI开放任意运维执行代理

| 工具 | 副作用 |
| --- | --- |
| `get_workbench` | read |

### identity-and-users

管理员/用户身份；PostgreSQL账户与会话，启停/角色/密码重置使旧凭证失效；稳定ID、revision冲突、分页；管理员直接配置用户sceneIds，不复制场景

| 工具 | 副作用 |
| --- | --- |
| `get_current_user` | read |
| `list_users` | read |
| `get_user` | read |
| `create_user` | write |
| `update_user` | write |
| `set_user_scene_access` | write |
| `reset_user_password` | write |

### user-scene-operation

本人授权且已发布场景的业务目录与输入契约；服务端构造执行快照和归属，允许额外输入键透传且仍校验已声明字段，禁止任意流程与本机路径；本人输入草稿/运行/结果分页；按身份读取本人素材目录（客户端不提供素材库页面或选择入口，媒体输入只上传本次文件）；版本变化显式冲突，审核/续跑遵守真实状态

| 工具 | 副作用 |
| --- | --- |
| `list_available_scenes` | read |
| `get_available_scene` | read |
| `prepare_own_scene` | read |
| `submit_own_scene` | execute |
| `list_own_drafts` | read |
| `get_own_draft` | read |
| `save_own_draft` | write |
| `list_own_runs` | read |
| `get_own_run` | read |
| `get_own_outputs` | read |
| `get_own_step_result` | read |
| `wait_own_run` | read |
| `cancel_own_run` | write |
| `review_own_run` | execute |
| `resume_own_run` | execute |
| `list_own_assets` | read |
| `upload_own_asset` | write |
| `get_own_asset` | read |

### task-draft-favorites

任务草稿/本人输入草稿收藏与取消收藏，服务端PostgreSQL权威持久化；收藏置顶、组内最近保存、同时间稳定ID排序，旧草稿未收藏；编辑保留收藏，收藏不更新保存时间/发布/执行；管理员全局草稿原归属不变、本人草稿身份隔离，显式目标值与revision保护，列表变更游标失效，回执丢失按原ID读后决策

| 工具 | 副作用 |
| --- | --- |
| `list_task_drafts` | read |
| `get_task_draft` | read |
| `set_task_draft_favorite` | write |
| `list_own_drafts` | read |
| `get_own_draft` | read |
| `save_own_draft` | write |
| `set_own_draft_favorite` | write |

### run-status-subscriptions

本人对 scene_run 与 package_run 建立/读取/取消持久状态订阅；服务端按已验证用户身份选择唯一的通知接收路由，客户端不能提交URL或凭证。状态通知要求新会话按原runId重新读取后再行动；持久outbox有界重试。

| 工具 | 副作用 |
| --- | --- |
| `create_own_run_subscription` | write |
| `get_own_run_subscription` | read |
| `list_own_run_subscriptions` | read |
| `cancel_own_run_subscription` | write |

### business-run-details

UI/HTTP/MCP同源业务详情：固定运行快照的步骤进度、未执行步骤和逐项计数、每步真实startedAt/durationMs及首次真实开始/排队/总历时；for_each步骤durationMs是墙钟时间，逐项用时按步骤结果分页读取；按字段/字符串/数组/对象分页原始输入，sequence增量业务动态，明确省略与revision冲突；无提示词、连接、内部错误payload，不生成

| 工具 | 副作用 |
| --- | --- |
| `get_own_run` | read |
| `get_own_run_inputs` | read |
| `get_own_run_activity` | read |
| `get_own_step_result` | read |

### user-ai-credentials

本人90天AI凭证，密钥只返回一次；stable tokenId、revision吊销、元数据分页；失去回执先读取同一ID元数据并显式吊销，不能盲重放

| 工具 | 副作用 |
| --- | --- |
| `list_own_tokens` | read |
| `create_own_token` | write |
| `revoke_own_token` | write |

### discovery

实时工作台、项目和能力发现；统一能力目录的适用范围与旧版兼容边界，目录revision绑定分页；core.code的新场景数据处理契约；媒体选择与合并、图片画布与排版等旧能力的兼容边界与值schema。navigate_workbench按目标只读匹配下一步并标注effect/access，不执行、不改变权限。发现负载分级：get_workbench的detail（默认summary）只返回路由、副作用与权限事实并显式标记省略的说明文本，detail=full返回完整说明；zane://guide默认只下发伞式目录（节号、标题、子节、字节数与最小铁律），正文按节读取zane://guide/<节号>（HTTP /api/v1/ai/guide?detail=<节号>，父节正文已含子节），整本走detail=full，历史版本小节在zane://guide/changelog；每节是独立资源，可单独列出与读取，目录本身不夹带正文。分级不改变业务语义。

| 工具 | 副作用 |
| --- | --- |
| `get_workbench` | read |
| `navigate_workbench` | read |
| `list_capabilities` | read |

### workspace

仅服务端一套场景/流程/发布/预设/草稿，轻量revision同步、显式空工作区初始化与高级三方合并；网页不维护本地业务场景库，重载只读服务端，防丢outbox须明确恢复且冲突保护，不自动补场景或发布

| 工具 | 副作用 |
| --- | --- |
| `get_workspace_status` | read |
| `get_workspace` | read |
| `initialize_workspace` | write |
| `merge_workspace` | write |

### scene-input-defaults

流程输入可设置类型匹配的workflow.inputs[].defaultValue（select必须属于options）；number输入可定义包含minimum/maximum范围，两者可省略，配置后由表单、inputSchema和服务端校验；required=false允许不输入。hidden=true可从管理创作页和用户端网页输入表单隐藏字段，但仍保留在inputSchema、输入值和流程执行中；隐藏必填字段需要有效默认值。json输入可声明inputMode=object_array和itemFields，把规格等对象数组渲染成用户可增删行填写的表单，并按每行字段类型、数字范围、必填和下拉选项校验；草稿revision写入后由validate_scene_draft检查，显式发布后只影响该固定发布版的新输入表单和prepare契约，用户显式输入覆盖默认值；UI/HTTP/MCP复用同一契约，不自动发布或执行

| 工具 | 副作用 |
| --- | --- |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |
| `get_available_scene` | read |
| `prepare_own_scene` | read |

### scenes

与网页同源同序的revision绑定分页目录，显式草稿/发布名称与差异；场景展示取对应scene.title，不以独立workflow.name代替，不改历史；场景草稿创建/编辑/校验/发布/恢复/删除，固定版本输入契约和预检，允许额外输入键透传并保留，已声明字段仍按类型/必填校验；用基础步骤组合新场景，不为场景另造执行器；Qwen Image 2.1图生图以基础模型 writer整理有序图片与想法，再由aixg将text edit_brief转为text prompt连接正向端口；仅图片/想法/seed/ratio/mp五项输入，画幅与MP走目标画布且参考图片仍参与条件编码，其余参数用固定配置，revision保护编辑后显式发布；双采视频复用workflowFile和bindings的草稿编辑/校验/显式发布，长文精简草稿采用Writer一次写制作级视频分镜（storyboard/shots无prompt）→基础模型 aixg一次批量转换prompts、不重编剧情→data.zip等长对齐与确定性素材映射→同一个ComfyUI上下文开关工作流for_each.carry串行续接→拼接，共7步、两次AI调用，保留Writer时长/对白/选择与整镜JSON/24fps；业务分类留在上游，ComfyUI仅接收图片/音频/视频列表；基础引用选择images/audios/videos输出按分组顺序合并，H3本镜分类素材先选择并合并为references.images/audios，保留全局标签到连续局部编号的映射；场景输入不再配置素材用途子类（mediaRole只兼容旧发布快照），分类写在输入名称里，固定发布契约原样回传旧值；revision编辑不自动迁移或发布

| 工具 | 副作用 |
| --- | --- |
| `list_scenes` | read |
| `create_scene` | write |
| `get_scene_draft` | read |
| `update_scene_draft` | write |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `restore_scene_draft` | write |
| `delete_scene` | write |
| `get_scene` | read |
| `prepare_scene` | read |

### scene-diff

流程配置与当前固定发布版的只读差异预览；权威服务按稳定ID/key比较场景、输入、步骤/提示词/ComfyUI绑定、输出和关联预设，增删改/顺序变化；发布同源能力规范化但不代替校验，草稿哈希核对、diff revision绑定分页/大值Unicode分段、变更409重读；不保存/发布/生成

| 工具 | 副作用 |
| --- | --- |
| `get_scene_draft_diff` | read |
| `get_scene_draft_diff_value` | read |

### option-presets

共享选项依赖与revision保护

| 工具 | 副作用 |
| --- | --- |
| `list_option_presets` | read |
| `save_option_preset` | write |
| `delete_option_preset` | write |

### runs

固定发布版执行、管理员分页历史/详情含服务端验证并记录的提交人身份快照；list_runs与list_own_runs可用q按字面搜索标题/流程/场景/编号/错误/提交人，游标绑定筛选条件（换q或status/sceneId须重读第一页，管理端400 INVALID_RUN_CURSOR、本人端400 INVALID_ACCESS_CURSOR）；步骤和for_each各项保存startedAt/durationMs；get_run保存已执行模型步骤实际发送提示词agentPrompt，解析或输出校验失败时保存完整未trim原始回复agentResponse，for_each按item.agentPrompt/agentResponse保存；get_step_result可分页读逐项用时与原始回复；有界等待、事件、取消和恢复

| 工具 | 副作用 |
| --- | --- |
| `submit_scene` | execute |
| `list_runs` | read |
| `get_run` | read |
| `wait_run` | read |
| `get_run_events` | read |
| `cancel_run` | execute |
| `resume_run` | execute |

### results

最终输出/单步/逐项按需读取和媒体引用；可选textOffset/textLimit按Unicode码点读取长文本，模型失败原始回复agentResponse同样分页且明确valuePage与页预算，不静默截断

| 工具 | 副作用 |
| --- | --- |
| `get_run_outputs` | read |
| `get_step_result` | read |

### revision-and-review

局部重做预览、执行和显式审核；通用 review redo 会重做当前步骤并产生新的 reviewId，但不接受模型反馈，系统问题走 submit_system_feedback。preview_rerun/rerun 只接受输入、步骤配置与显式重跑范围，changes 中的对象/数组是完整替换；重做和续跑必须遵守真实状态，不绕过审核，不自动重放丢失回执。

| 工具 | 副作用 |
| --- | --- |
| `preview_rerun` | read |
| `rerun` | execute |
| `review_run` | execute |

### asset-execution-access

UI/HTTP/MCP复用权威素材服务；assetId+assetVersion固定版本解析为同一任务私有归档，模型/AIXG读取字节构造inline图片、ComfyUI按参考图顺序上传同一来源；基础audio_list从已授权固定音色私有路径读取原字节，按引用顺序上传再连接LoadAudio；旧media.select_references/data.zip中间JSON仍可被历史快照使用；每文件100MB、合法既有附件不重传、preview不回退、失败在prompt前停止且不自动重试，机器契约audioConsumers；模型保留现有预算/压缩，不改选版本，不依赖受保护previewUrl或转发工作台token；管理员兼容本后台同源/相对固定素材URL，预检提前拒绝错误版本/类型/丢失文件；普通用户仍仅本人固定引用；原运行不变、显式断点续跑不盲重放

| 工具 | 副作用 |
| --- | --- |
| `get_scene` | read |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_asset` | read |
| `get_asset_version` | read |
| `prepare_own_scene` | read |
| `submit_own_scene` | execute |
| `get_own_asset` | read |
| `resume_run` | execute |

### assets

素材库：管理端 upload_asset、本人 upload_own_asset。用 createId 和首个文件新建，用 assetId + revision 续版；MCP 只收 fileName 和 contentBase64（解码单文件最多 8 MiB），不读取路径或 URL。检索、分组、版本和固定引用共用现有素材库；本人目录按登录身份隔离。

| 工具 | 副作用 |
| --- | --- |
| `list_assets` | read |
| `list_asset_projects` | read |
| `get_asset` | read |
| `list_asset_versions` | read |
| `get_asset_version` | read |
| `upload_own_asset` | write |
| `upload_asset` | write |
| `update_asset` | write |
| `list_own_assets` | read |
| `list_own_asset_projects` | read |

### clip-selections

选版清单、修订家族候选与成片顺序整理

| 工具 | 副作用 |
| --- | --- |
| `list_clip_selections` | read |
| `create_clip_selection` | write |
| `get_clip_selection` | read |
| `get_clip_candidates` | read |
| `update_clip_selection` | write |
| `compose_clip_selection` | execute |

### run-receipt

只读运行回执（含 quality 分层）；详见手册。

| 工具 | 副作用 |
| --- | --- |
| `get_own_run` | read |
| `get_run` | read |

### run-quality-audit

仅管理员的任务质检通道，不新增执行器、不改运行状态机、不进用户入口。get_run_audit 给出有界证据包（逐步状态/用时/警告/输出元数据 + 实际发出的提示词与解析失败时的原始回复；按 promptLimit 截断、for_each 只抽样前 itemSample 项、省略项显式标记），输出值一律不内联——值走 get_step_result/get_run_outputs，提示词全文走 get_run。submit/get/update/list_run_critique 在服务端 PostgreSQL（run-critiques，revision 保护）保存结构化结论：scope(spec|content|delivery，默认content)、verdict/score/summary/findings/recommendations/reviewer/source(manual|agent)；critiqueId 预生成、重复409，状态机 open→accepted|dismissed、accepted→fixed|dismissed、dismissed|fixed→open，非法跳转与revision冲突都是409，列表只给索引。工作台不内置模型评审工具；外部 AI 读取证据后按同一契约自行 submit_run_critique。质检意见不注入Agent、不自动重跑、不发布、不代表用户反馈（用户问题走 submit_system_feedback）；按建议改流程仍必须 preview_rerun→rerun。机器契约 x-run-quality v1。

| 工具 | 副作用 |
| --- | --- |
| `get_run_audit` | read |
| `submit_run_critique` | write |
| `list_run_critiques` | read |
| `get_run_critique` | read |
| `update_run_critique` | write |

### video-postprocess

core.code 可声明 {type:'video_postprocess',version:2}，由宿主执行 RIFE 补帧与 Tela 0.5.19 原生 RelayVSR x2 超分并归档两个视频，不新增专用步骤。RelayVSR 优先走 Tela serve，仅能力级不支持时回退固定 CLI。旧 version:1 RelayVSR 计划因蓝屏事件保持停用。

| 工具 | 副作用 |
| --- | --- |
| `get_video_postproc_settings` | read |
| `patch_video_postproc_settings` | write |
| `check_video_postproc_readiness` | read |
| `list_capabilities` | read |
| `get_scene_draft` | read |
| `validate_scene_draft` | read |
| `publish_scene` | write |
| `prepare_scene` | read |
| `submit_scene` | execute |
| `get_step_result` | read |

## 最小使用闭环

- 已有场景：get_workbench → list_scenes → get_scene（固定版本的输入schema/默认值/示例）→ prepare_scene → submit_scene（先保存UUID runId）→ wait_run → get_run_outputs/get_step_result。
- 能力选型：list_capabilities 读取统一目录，能力不分基础/专用等级；数据传递、模板拼装与结构化控制用core.code本地沙箱（不联网、不计费，契约x-code-step），已授权媒体直接绑定到模型或ComfyUI步骤，逐项计划/素材/提示词的对齐与唯一ID校验也用core.code。core.code可选 localExport（写盘计划，x-local-export）与 fileAccess（只读列目录，x-local-file-access），都以管理员配置的local-export根目录为唯一边界，沙箱本身没有文件系统权限。media.select_references、media.image_layout、text.template、core.manual、core.condition、data.select、data.zip、comfyui.h3_long_video、comfyui.long_text_video、comfyui.commerce_pack 均为 compatibilityOnly（仅兼容旧快照与历史运行）分支跳过用任意步骤的startCondition开始条件（被跳过步骤输出为null）；精确JSON值schema随目录返回。不再新增场景专用步骤；场景特有的数据编排用core.code表达。
- 新业务：create_scene（先保存scene.id）→ get_scene_draft → update_scene_draft（当前revision）→ validate_scene_draft → publish_scene（先保存UUID publicationId）→ get_scene读取真实发布版；发布不执行生成。
- 服务（包）运行：prepare_own_package → 保存packageRunId → submit_own_package → get_own_package_run/outputs；原始输入用 get_own_package_run_inputs 读取，可直接作为新提交的 inputValues。
- 共享选项：list_option_presets查看revision/使用场景 → save_option_preset；恢复旧发布版时共享选项冲突会克隆，已发布快照不变。
- 局部修订：preview_rerun确认影响范围 → rerun（先保存新runId）；审核用最新reviewId，不绕过waiting。
- 结果：摘要看状态，输出按key/stepId/itemIndex读取；目录/镜头cursor分页，数组值分段；valueOmitted和valuePage.complete必须检查。媒体返回HTTP地址和稳定source，不塞二进制；终态媒体打包用get_run_media_export核对revision与下载地址。

## 一致性与恢复

网页/HTTP/MCP仅服务端一套PostgreSQL场景/流程/发布/预设/草稿；网页不维护本地业务库，空初始化不导入浏览器缓存，重载不自动应用或重放防丢outbox。get_workspace_status核对来源revision；list_scenes按浏览器目录顺序分页，title为草稿、publishedTitle为发布版，draftMatchesPublished明确差异。游标跨revision返回409 SCENE_PAGE_CHANGED；创作get_scene不跟随草稿。网页在空闲时自动同步，在未同步写入/字段编辑/对话框/创作表单中仅提示更新；不覆盖编辑、不自动发布。
内容revision只针对目标场景及其预设/发布目录，无关场景编辑不误冲突；所有写入复用现有工作区锁和PostgreSQL事务。旧revision返回当前revision/冲突对象，重新读取再决策。
发布以publicationId为versionId，在最近10版保留范围内同请求不会重复发布；旧回执不会把新发布指针切回旧版。响应丢失先用同ID读回，不自动换ID重投。
输入schema描述数据结构，不保证素材文件/远程服务/业务质量；最小示例需看requiresUserInput和missingRequiredInputs，媒体不会伪造素材ID。
删除场景不会删除运行/素材/媒体，删除有草稿引用的共享预设会拒绝。高级整工作区操作仍可用三方合并，但不是普通单场景配置的必经步骤。

## 后续功能要求

新业务功能必须同步交付AI操作面、schema/响应/恢复规则、功能矩阵、手册及真实 HTTP/MCP 隔离回归；完成条件见 [AI开发规范](design/ai-development.md)，仓库根AGENTS.md和PR检查表已纳入约定。
详细参数见 [OpenAPI](ai-openapi.json)，操作与恢复见 [操作手册](ai-operator.md)，MCP 工具面见 [MCP 工具面](ai-tools.md)，HTTP 操作目录见 [HTTP 操作目录](ai-operations.md)。
