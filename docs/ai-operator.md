# AI 工作台操作手册（伞式目录）

契约版本：1.7.31。面向使用工作台的 AI，不是让 AI 直接改数据库或代替人点击网页。
本手册是伞式目录：会话级只下发本目录，正文按节读取。MCP 用 zane://guide/<节号>（如 zane://guide/9），HTTP 用 /api/v1/ai/guide?detail=<节号>；detail=full 一次返回目录、全部正文与历史变更记录，detail=changelog（MCP zane://guide/changelog）是历史版本小节，只在核对旧版本行为时读取。
正文共 95264 字节、30 个节号（↳ 是父节的细分，父节正文已完整包含子节）；只读当前任务需要的那几节，不要把整本手册当成每次会话的入场券。

## 最小铁律（摘要，细节见对应节）

- 写入/提交响应丢失只查事先保存的同一 ID/对象：不换 ID、不自动重放、不把 409 当幂等成功（第 9 节）。
- waiting 是等人工审核，不是失败：只用最新 reviewId 决策，续跑/重做不能绕过审核（第 5 节）。
- 只读发现、编辑草稿、校验、发布都不执行生成；只有 submit/resume/rerun/approve 可能调用模型并计费，必须在用户授权范围内（第 3 节）。
- 场景、流程、发布版本、预设只有服务端一套权威存储：不改 PostgreSQL 或镜像 JSON，不重启正式后台（第 2 节）。

## 分节目录

| 节号 | 标题 | 字节 | 读取入口 |
| --- | --- | --- | --- |
| 1 | 接管前先检查（整节，含下列子节） | 23816 | zane://guide/1 |
| 1.1 | ↳ 基础优先，不按场景造步骤 | 2473 | zane://guide/1.1 |
| 1.2 | ↳ 视频补帧与超分（core.code，RIFE + Tela RelayVSR） | 2841 | zane://guide/1.2 |
| 1.3 | ↳ 大模型调用步骤 core.llm | 1993 | zane://guide/1.3 |
| 1.4 | ↳ 直连模型提供商（core.llm，1.5.40；x-direct-llm v3） | 4414 | zane://guide/1.4 |
| 1.5 | ↳ MCP 服务与 core.mcp_tool（1.7.17） | 4290 | zane://guide/1.5 |
| 1.6 | ↳ Qwen Image 2.1 图生图：Writer 整理 → AIXG 转提示词 | 3182 | zane://guide/1.6 |
| 1.7 | ↳ 长文出视频：Writer 分镜 → AIXG 提示词 → 单工程整片顺序续接（原生有声、无音乐） | 3593 | zane://guide/1.7 |
| 2 | 入口与部署 | 2153 | zane://guide/2 |
| 2.1 | 网页、HTTP、MCP 的场景一致性 | 3735 | zane://guide/2.1 |
| 2.2 | 流程配置差异预览（1.5.5） | 3035 | zane://guide/2.2 |
| 3 | 正常生产顺序 | 3216 | zane://guide/3 |
| 4 | 状态机与有限等待 | 1510 | zane://guide/4 |
| 5 | 审核不能绕过（整节，含下列子节） | 3411 | zane://guide/5 |
| 5.1 | ↳ 循环内确认点与并发引用（1.5.41） | 2267 | zane://guide/5.1 |
| 6 | 局部修改与断点恢复 | 1210 | zane://guide/6 |
| 7 | 素材与媒体 | 7478 | zane://guide/7 |
| 8 | 选片与成片整理 | 938 | zane://guide/8 |
| 9 | 响应丢失与冲突恢复（最重要） | 1425 | zane://guide/9 |
| 10 | 配置场景与发布业务 | 9644 | zane://guide/10 |
| 10.1 | 输入契约与轻量结果 | 1274 | zane://guide/10.1 |
| 10.2 | 日志查看（管理员，1.5.37）（整节，含下列子节） | 6755 | zane://guide/10.2 |
| 10.2.1 | ↳ 日志内容的可读性（1.7.9） | 2968 | zane://guide/10.2.1 |
| 10.3 | 查看运行里的本机媒体（管理员，1.5.38） | 2061 | zane://guide/10.3 |
| 10.4 | 运行事件通知 Webhook（管理员，1.7.25） | 1961 | zane://guide/10.4 |
| 10.5 | 资源池与提供商瓶颈观测（管理员，1.7.22） | 2401 | zane://guide/10.5 |
| 11 | 接管验收清单 | 1954 | zane://guide/11 |
| 13 | 场景包（1.7.0） | 6266 | zane://guide/13 |
| 12 | 积分与卡密（1.6.0） | 6546 | zane://guide/12 |
| 14 | Tela CLI 本地生成 | 4455 | zane://guide/14 |

机器契约：docs/ai-openapi.json（AI操作面与高级提交/媒体/SSE）；MCP 工具面：docs/ai-tools.md；HTTP 操作目录：docs/ai-operations.md；契约导航 zane://openapi/index（完整文档约0.6MB，按需读取）。本目录与 docs/ai-operator.md（目录 + 全部正文）同源，生成 bun run docs:ai，校验 bun run docs:ai:check。


## 1. 接管前先检查

1. 读取 get_workbench，确认 contractVersion 与本手册兼容，worker.ready/accepting 为 true，projectConfigured 为 true。
2. 优先读取 list_capabilities，不凭旧印象猜能力包版本、配置或端口；能力目录统一、不分基础/专用等级，场景差异用配置与 core.code 自定义代码表达，核对 usage.whenToUse 与 compatibilityOnly。
3. list_scenes 选择场景；get_scene 读取完整发布快照。publishedVersionId:null 的场景不能执行。
4. 保存 sceneId、versionId、version、输入说明、默认值和审核点。versionId 是快照 ID，version 是内容短哈希，两者不能混用。
5. 如果接口404或返回HTML，通常是后台还没加载新版本或地址指向前端。不要直接改 PostgreSQL 或反复调用生成接口。

用户专用端口未发布独立MCP重启代次，本轮不承诺该地址自动热更新目录；升级后在空闲状态手动重载用户MCP客户端。私有入口原有同步机制保留。
### 基础优先，不按场景造步骤

场景差异优先配置 Profile、提示词、输入输出、ComfyUI 工作流/节点绑定；遍历、条件执行、审核和恢复复用通用流程机制。普通文生图/商品图/分镜视频不要仅因场景名称新增专用执行器。
新步骤：core.llm、ComfyUI、core.code 自定义代码、core.audiocpp_tts 本机 audio.cpp TTS、for_each 通用逐项、startCondition 通用开始条件、core.http_request、core.mcp_tool 与 Tela core.tela 等。core.audiocpp_tts 经本机 audio.cpp CLI（不依赖 ComfyUI）：family 支持 auto / voxcpm2 / ming3_tts / qwen3_tts（auto 按系统设置 defaultFamily，缺省优先 voxcpm2ModelPath 再回退 ming3TtsModelPath；配置了 qwen3TtsModelPath 时 voice_design 走 qwen3_tts，voice_clone / custom_voice 仍走 voxcpm2）；qwen3_tts 为 24kHz 单次调用（--instruct 一等参数 + 固定 seed 12345，不可复现噪声更低），仅 voice_design，其他 mode 返回 400；输入 text，可声明 mode、voice_id、voice_description、instruct、emotion、reference_audio；mode=auto 优先参考音频→voice_clone，声音描述或 instruct→voice_design，否则 custom_voice。voxcpm2 原生 48kHz，通过内联括号前缀实现 voice_design 与可控克隆（传 emotion 或 instruct 时不启用 ultimate_clone）；无 style 且提供 reference_text 时启用 ultimate_clone=true；voxcpm2 不支持 voice_id（返回 400）。ming3_tts 保留 IP 白名单 voice_id、reference_text≤120 字、参考音≤20s 与 80 字 endline 切块兼容。配置与检查不调用模型。以下 compatibilityOnly:true 仍可执行（旧快照与历史运行正常），但不向新步骤提供或推荐：core.manual、core.condition、data.select、text.template、media.select_references、media.image_layout、media.video_concat、data.zip、comfyui.h3_long_video、comfyui.long_text_video、comfyui.commerce_pack；替代为 core.code 表达编排/传递/条件/列表对齐，已授权媒体直接绑定模型或 ComfyUI，图中文字/版式由图像模型生成，独立 system 或纯文本输出用 core.llm。
旧版兼容的重申（只对已有快照生效，不迁移、不自动替换）：media.select_references仍按selection/groups解析素材并保留selected、bundle、prompt与reference_map契约；media.image_layout仍支持一张image与layout输入、输出images与layout_manifest；media.video_concat仍按本机FFmpeg顺序拼接并保留原生声音，输出video/download/manifest（新场景的成片顺序用core.code整理，整片由ComfyUI工作流或导演台直接输出）；comfyui.commerce_pack保留旧图包下载协议（迁移必须显式核对清单与Amazon白底/无字等政策）。长文H3把已选人物→场景→道具合并为iteration.item.references.images、音色合并为iteration.item.references.audios，仅两条媒体列表分别绑定192.ref_images/ref_audios，不向节点发送四个业务分类；旧分类绑定仍兼容、不自动迁移，视频节点只接收单项时须显式选择/逐项，不能静默取第一项。
### 视频补帧与超分（core.video_interpolate / core.tela / core.code，RIFE + Tela RelayVSR）
视频补帧基础场景（video_interpolate）使用原生独立能力 core.video_interpolate（gpu_mode=exclusive，纳入全局 GPU 步骤池并在执行前强制释放 Tela/ComfyUI 显存，无需 core.code 自定义代码）：输入 video（video_list）、target_fps（1–120，默认 30）、trim_frames（可选，默认 0）、keep_audio（可选，默认 true），输出 interpolated（video_list）。独立视频超分场景（video_upscale）直接使用 core.tela（capabilityConfig.role="upscale"），无需 core.code 自定义代码，静态独占 GPU 锁（不跳过让渡）并内置 GPU 密集计算护栏（默认源 ≤ 2.10 MP、目标 ≤ 8.30 MP、时长 ≤ 180s、帧数 ≤ 5400，可通过 maxSourcePixels/maxTargetPixels/maxDurationSeconds/maxFrames 调整）。历史双阶段快照继续兼容 core.code 的 capabilityConfig.videoPostprocess={type:"video_postprocess",version:2}（mode="interpolate"|"both"|"upscale"）。
沿用 GPU 独占队列跑 RIFE 与 Tela 0.5.19 原生 RelayVSR x2，默认短边 1080p（竖屏 1080×1920、横屏 1920×1080）；显式 output 保持源宽高比且短边不小于源视频。get/patch_video_postproc_settings 管启用开关、Python、RIFE runner/根目录/权重、ffprobe、超时；Tela 可执行、模型根目录、设备与 serve 开关在 get/update_tela_settings，不重复保存。409 或回执丢失后重读同一设置对账。check_video_postproc_readiness 只读检查依赖、Tela >=0.5.19 与 DiT/Flash VAE 权重，返回 relayVsr.ditFound/vaeFound/executableExists/versionSupported，不启动推理；DiT 在模型根目录 diffusion_models/ 或 upscale_models/，Flash VAE 在 vae/ 或模型根目录。
RIFE 固定 runner 只产出 interpolated.mp4，宿主调 Tela 超分。超分只走 serve 的独立接口（refs 为输入绝对路径，无 prompt/model，options 固定 upscaler=relayvsr:x2）；serve 未启用、管理器缺失、权重/checkpoint 缺失或任何启动、超时、状态、进程错误都明确失败，不回退固定 CLI。原始输出为 RIFE 输入的 2 倍；与目标不同时用 ffprobe 同目录 ffmpeg 缩放到目标宽高（libx264 CRF 14 / slow），从原始输出复制音轨回封装，宿主校验宽高、帧率、帧数、时长与音轨；原始输出与后处理单文件上限均 8 GiB。
旧 version:1 RelayVSR 因本机两次蓝屏停用（VIDEO_POSTPROC_VALIDATION_BLOCKED）；Tela 新 C++/CUDA 路径不同但不解除阻断，新场景必须 version:2。本次未在真实 GPU 验证推理，也未部署生产或迁移已发布场景；机器契约见 x-video-postprocess v2。
list_capabilities 默认 limit:50（最大100），目录按安装注册顺序返回，不再分基础/专用等级；hasMore 时用同一目录的 nextCursor 继续读取，单能力声明不截断。目录 revision 变化返回 409 CAPABILITY_PAGE_CHANGED，重新读取第一页；无效参数或失效游标返回400。
只读目录/筛选不修改任何草稿、已发布快照或历史运行。已标记 compatibilityOnly 的旧步骤仍可出现在已有草稿里并继续执行，只有核对语义后才用当前 revision 显式编辑草稿，校验并重新发布。

### 大模型调用步骤 core.llm
core.llm 始终通过「集成连接 → 直连模型提供商」注册表执行：不读取旧网关 Profile、网关地址或网关密钥。capabilityConfig.providerId 选择稳定提供商 ID，capabilityConfig.model 可选覆盖模型；省略 providerId 时使用保留的默认提供商（兼容旧单例或环境默认值），省略 model 时使用提供商列表的第一个，都没有则在请求前明确失败。
capabilityConfig.systemPrompt 作为独立 system 消息；capabilityConfig.skillRef 可引用 input.<key> 或 step.<id>.outputs.<key> 的文本，把 SKILL.md 等技能正文原样作为系统指令，不剥 frontmatter、不裁剪；与 systemPrompt 同时填写时固定文本在前。image_list/video_list 输入作为多模态附件发送。outputMode=json（默认）严格按声明端口校验；outputMode=text 要求恰好一个 text 输出并原样返回模型回复，但空白回复会在 trim 后判为失败，防止空 prompt 流入下游。capabilityConfig.retries 是额外重试次数，整数 0–2、默认 0；只重试明确 HTTP 408/429/500/502/503/504/524，以及 text 模式空白回复；401/403、其他 4xx、网络故障、本地超时与 JSON 输出解析失败不重试。524 是边缘节点等待源站超时，重发可能取回结果，也可能重复生成并重复计费。请求体在重试间逐字节相同，所有尝试共用本步骤超时预算；每次重试只记录状态码或空文本原因、次数与等待，不记录上游正文或密钥。模型补全非幂等，重试可能重复计费；契约 x-core-llm-retry v1。
请求按提供商协议直接发出：openai-chat 为 POST <baseUrl>/chat/completions；anthropic 为 POST <baseUrl>/messages（x-api-key + anthropic-version 2023-06-01）。补全非幂等；仅按 retries 显式重试明确的临时 HTTP 失败，其他错误不重试。配置、预检与查询模型不调用模型，只有提交执行才可能计费。
### 直连模型提供商（core.llm，1.5.40；x-direct-llm v3）
core.llm 的直连选择始终生效；旧快照中的 direct=false 只作为历史字段忽略，不会回退到其他网关。选中 providerId + 可选 model 后，worker 按该提供商的 protocol 直接请求。省略 providerId 时使用保留的默认提供商（providerId direct-llm-default，兼容旧单例或环境默认值），省略 model 时用提供商 models 列表的第一个；都没有则在发出任何请求之前明确失败，不会猜默认模型。
配置唯一来源是提供商注册表 list_direct_llm_providers / get_direct_llm_provider / create_direct_llm_provider / update_direct_llm_provider / delete_direct_llm_provider（路径 /api/v1/settings/direct-llm/providers[/{providerId}]）：可以配置多个提供商，每个提供商有自己的 protocol（openai-chat | anthropic）、baseUrl、apiKey、apiKeyEnv、models 与 enabled。每个提供商是 PostgreSQL 里一条独立文档（文档ID direct-llm-provider:<providerId>），各自 revision 保护，因此编辑一个提供商不会让另一个的写入变冲突；create 重复 providerId 返回 409 PROVIDER_ALREADY_EXISTS，update/delete 用旧 revision 返回 409 RESOURCE_REVISION_CONFLICT。
**密钥优先用页面上直接填写的明文 apiKey，它会被明文保存进本机 PostgreSQL**（这是产品明确选择的存储方式）：请自行保护数据目录、数据库副本与备份，能读到该文件的人就能读到密钥。apiKey 为空时回退 apiKeyEnv 指向的工作台服务进程环境变量（只保存变量名）。**读接口永不回显明文**：只返回 credential.configured、credential.source、credential.apiKeyMasked（末尾 4 位）与 hasApiKey；明文不进日志、运行记录、运行输入、发布快照、步骤结果或导出清单。写入的密钥字段是三态——**省略=保持已保存的密钥**（只改名称或地址不会把它清空）、显式空串=清除、非空字符串=替换；enabled=true 要求 name/baseUrl 齐全且最终有一份可用密钥，否则 400。地址允许本机/内网/回环（这是对「仅公网」限制的有意例外，直连常见形态就是本机代理或自建网关），但拒绝 URL 内嵌用户名密码、查询串、片段与非 http(s)。
步骤侧使用 capabilityConfig.providerId（注册表里的稳定 ID）+ 可选 capabilityConfig.model。旧快照没有 providerId 时解析保留的默认提供商；升级前已发布的步骤继续按同一提供商配置可用。该保留项不能删除，第一次保存它会写成新式文档并删除旧单例，避免同一 ID 有两个真相。
请求形状按协议：openai-chat = POST <baseUrl>/chat/completions，Authorization: Bearer <环境变量值>，body {model, messages, stream:false}，读 choices[0].message.content；anthropic = POST <baseUrl>/messages，x-api-key + anthropic-version 2023-06-01，body {model, max_tokens:4096, system:<顶层字段>, messages}，读 content[] 中全部 type:text 块并拼接；图片按协议分别映射（OpenAI 的 image_url data URL / Anthropic 的 base64 source 块），复用同一套抽帧、压缩与 10MB 内联预算。超时沿用单步超时；默认不重试，capabilityConfig.retries=0–2 时仅重试 HTTP 408/429/500/502/503/504/524，共享该步骤超时预算，重发可能重复计费。
可用模型：query_direct_llm_models（POST /api/v1/settings/direct-llm/providers/{providerId}/models）按该提供商协议 GET <baseUrl>/models，成功后与已有 models 合并去重（上游顺序优先）写回同一 revision 保护的文档并更新 modelsFetchedAt；**手填的模型永不丢失**。失败一律明确报错（401/403 认证失败；404/405/501 或信封不可识别报「该协议不支持列模型」；其它带上游状态码与脱敏摘要），**绝不用空列表冒充成功**，也不写坏缓存；查询期间该提供商被并发改动返回 409，本次结果不写入。配置、草稿编辑、校验、发布与查询模型都不调用模型；只有提交执行才发出补全请求。机器契约 x-direct-llm v3。
修改提供商配置或历史运行快照都不会被本步骤改动。
选择模型不等于可执行：只有实际执行（submit_scene/resume_run/rerun）才会调用模型并可能计费；读取目录、编辑草稿、校验和发布都不调用模型。

### MCP 服务与 core.mcp_tool（1.7.17）
系统级 MCP 服务配置在「集成连接 → MCP 服务」，HTTP/MCP 同一套：list_mcp_servers / get_mcp_server / create_mcp_server / update_mcp_server / delete_mcp_server / discover_mcp_tools（/api/v1/settings/mcp-servers[/{serverId}]，发现端点为 /tools）。每个服务是 PostgreSQL 一条独立文档（id mcp-server:<serverId>），各自 revision 保护；create 重复 serverId 返回 409 MCP_SERVER_ALREADY_EXISTS，update/delete/发现用旧 revision 返回 409 RESOURCE_REVISION_CONFLICT。只接受 Streamable HTTP：POST <url>（Content-Type: application/json，Accept: application/json, text/event-stream），JSON 或 SSE 响应都解析；initialize 返回的 Mcp-Session-Id 会带入后续请求，结束时尽力 DELETE。支持 tools/list 分页与 tools/call。
地址只接受 http/https，允许本机/内网/回环（Magpie 这类本机服务正是这种形态，这是对 core.http_request“仅公网”限制的**有意例外**；core.http_request 本身不放宽），但拒绝 URL 内嵌用户名密码、查询串与片段。可选 tokenEnv 只保存环境变量名（必须以 MCP_ 开头），Authorization: Bearer 的值在调用时从工作台进程环境读取；**令牌值不落库、不回显、不进日志/运行记录/运行输入/发布快照/导出清单**。读接口只返回 tokenEnv、hasToken 与 tokenAvailable 存在性。
工具发现只发 initialize → notifications/initialized → tools/list（最多 200 个工具、单个 inputSchema 不超过 128KB），成功后写回工具缓存；**不调用任何工具、不生成媒体、不计费**。失败（连接、HTTP、JSON-RPC、超时、无效目录）返回 502 MCP_DISCOVERY_FAILED，不写空列表、不清空旧缓存。禁用的服务不能被步骤选中（MCP_SERVER_DISABLED）。
步骤：执行方式选 core.mcp_tool（能力包 v1），capabilityConfig.connectionId + toolName 选择服务与工具；先用 get_mcp_server 读取 tools[].inputSchema，把需要的字段写成步骤输入，再用 arguments JSON 模板以 {{输入key}} 引用（独占字符串位置保留对象/数组/数字类型，嵌入文本只接受标量）。图片用 referenceImages=[{inputKey,argument,mode:data_url|url|path,maxItems}] 映射：只读本次运行已归档的已声明图片，默认 data URL，最多 16 张、单张 20MB、合计 64MB；不会读取任意本地路径或其他运行的文件。输出 result（structuredContent / 文本 JSON / {text}，可用 resultPath 取一段）、text（全部 text 块或 textPath）、images（MCP image 内容块、resource blob、imagePaths 指向的 URL 解码后归档到本次运行的 outputs/media，仅返回本运行鉴权媒体 URL）与 task。
Magpie 示例：服务 URL http://127.0.0.1:3425/mcp/magpie/image，发现后工具为 generate_image / generate_video / generation_result。generate_image 同步返回图片时直接归档；返回任务 id 时按 taskIdPath（或 structuredContent.id/taskId/generationId，含 Magpie 的 call generation_result with id '…'）识别，**发送 tools/call 前先把 status=submitting 的标记写入本次运行归档（mcp/<stepId>.json）；标记写不进去就不发送**，随后只用 taskResultTool=generation_result + taskIdArgument=id 轮询。轮询结果 status=queued/running/pending 时必须继续等待，不能当成完成。续跑/重做生成新 runId，先继承来源标记：已完成结果复用；已提交任务继续查同一 taskId；只剩“提交中”时上次结果未知，默认 MCP_SUBMIT_UNCERTAIN 阻止重发，只有 onTaskUnavailable=regenerate 才重新生成。结果过期时 onTaskUnavailable=fail 默认明确失败。结果图片只从服务同源或 imageHosts 下载，不跟随重定向，单张≤20MB、合计≤64MB；可选 connectionRevision 钉住服务 revision，变化后明确失败。只归档文本/JSON 与图片；generate_video 以 MCP_VIDEO_UNSUPPORTED 失败。生成调用不自动重试；取消会中断请求与轮询。
配置、工具发现、草稿编辑、校验与发布都不调用工具、不生成、不计费；只有提交执行才发出 tools/call，并可能在上游产生费用。机器契约 x-mcp-connections v1 与 core.mcp_tool。

### Qwen Image 2.1 图生图：Writer 整理 → AIXG 转提示词
复用两次 core.llm 直连调用 → ComfyUI，不安装专用执行器。先 get_scene_draft 保存 sceneId/revision/当前 publishedVersionId；完整 workflow 中先加 image_edit_writer（kind:capability、capabilityId:core.llm，capabilityConfig.providerId/model 选择 Writer 使用的提供商与模型），接收 input.reference_images 与 input.prompt（用户想法），输出非空 text edit_brief。Writer 只整理目标、各参考图角色、修改与保持约束，忠实保留原意及指定文字，不生成参数或媒体。
仅开放五项场景输入：reference_images（图片，有序 image_list，必填）、prompt（想法，textarea，必填）、seed（随机种子，可选 number）、ratio（画幅，select，默认 1:1 (Square)）、mp（像素，number，单位 MP，默认 1）。内部 prompt key 仍代表用户想法，不要求用户自行写模型提示词。移除 negative_prompt、steps、cfg、resolution、empty 等公开字段时，同时清除相应步骤引用；负向与采样等保留 ComfyUI 固定配置，不增加隐藏用户输入。
AIXG 步骤 qwen_image_prompt 的 inputs.prompt 及模板均引用 step.image_edit_writer.outputs.edit_brief，而非绕过 Writer 的 input.prompt；同时绑定完整 input.reference_images 为真实附件。提示词按真实附件顺序使用 <image1>/<image2> 等，明确编辑目标、其他参考图角色、改动和保持、文字及空间/融合关系；不虚构图片编号，不把局部编辑改成纯文生图，不注入独立生成参数。只输出非空 text prompt，遵循统一 JSON 返回契约。
生成步骤的 inputs.prompt 与 ComfyUI 正向 binding.sourceRef 都引用 step.qwen_image_prompt.outputs.prompt。reference_images 保持完整有序列表用于同一次编辑。Zane/i2i_UI.json 的 ratio/mp 绑定 481.aspect_ratio/megapixels；479.switch 固定 true 选择由 481 → 480 建立的目标画布，图像仍进入 471 的 Qwen 图像编辑条件编码，不能把参考图丢掉。seed 绑定 476.seed；负向、步数及 CFG 不再由用户输入。节点和分支必须以本机真实工作流核对，不能盲套其他文件。
用 update_scene_draft 当前内容revision保存，再 validate_scene_draft；这些操作不执行模型/ComfyUI。共享选项预设保持不变，历史运行/已发布快照不自动迁移。保存响应丢失先 get_scene_draft 对账，不自动重放或覆盖；只有用户明确确认发布后才预存 publicationId 并 publish_scene，再 get_scene 固定新 versionId。get_scene/get_available_scene 的五项输入契约只来自该固定发布快照，不能从新草稿或共享预设拼装。
可显式导入 examples/scenes/image-to-image-qwen21.json，但不能让浏览器回填默认场景。两个直连提供商选择、视觉模型和 Zane/i2i_UI.json 必须在本机已配置；模型文件/节点版本需核对。Writer/AIXG失败时停止，不回退原始想法偷偷生成。真实图像质量需要用户授权另验；运行后用 get_step_result 按步骤读取 edit_brief 与 prompt，避免搬整份运行。

### 长文出视频：Writer 分镜 → AIXG 提示词 → 单工程整片顺序续接（原生有声、无音乐）
显式导入 examples/scenes/long-text-to-video.json，或用 get_scene_draft/update_scene_draft 在当前revision下编辑已有草稿；不要从浏览器默认场景回填服务端，也不自动修改旧发布/历史运行。Writer、AIXG 复用基础 core.llm；分镜对齐、素材映射与多轨时间线由 core.code 步骤完成，ComfyUI 步骤只绑定节点，不造任何长文专用步骤（编辑、拼接、上下文续接均由 Easy-Media 工程节点内部处理）。README 与文档以 ComfyUI-Easy-Media 的 easy multiTrackEditor / easy multitrackProject / easy makeAudioList 为准。
Writer 只输出可读 storyboard 和结构化 shots（index/seconds、characters/scenes/props/voices、purpose/visual_description、逐字 dialogue 与 continuity_in/out），不负责 H3 提示词。AIXG 以 for_each 逐镜转换：每次调用只转换当前镜头，输出单对象契约 {"prompt":"六段完整H3提示词"}，逐项结果按镜头顺序汇总为与 shots 等长的数组，不改写镜头元数据；单镜调用不需要模型拼装 JSON 数组（批量数组实测反复出现边界标点缺陷，已弃用），某镜失败即停止、续跑复用已完成项。项目配置须在服务端显式创建（create_scene/update_scene_draft），不从草稿拼接。
prepare_console 是 core.code 步骤：读 Writer shots、AIXG prompts 与四类媒体列表的只读 [{filename}] 投影，先校验分镜连续性、5..15秒、编号存在与不重复、每镜最多 9 图 3 音，再把 <Character n>/<Scene n>/<Prop n>/<Voice n> 全局标记编译为本镜头的 <Picture n>/<Audio n> 局部编号，生成导演台 TRACK_DATA、按运行隔离的 project_name 和计划 manifest。沙箱不接触本地路径、URL 与二进制；图片/音频文件由最终 ComfyUI 步骤直接绑定原始输入。任何越界都是明确失败，不静默漏图或漏音色。
console 是单次运行的 ComfyUI 步骤：track_data 绑定编辑器 track_data，画幅/生成像素绑定其 resolution.aspect_ratio/megapixels，project_name/segment_start_number/segment_count 绑定工程节点；人物、场景、道具图片按绑定顺序合并进编辑器 image 输入（槽位 image1..imageN），参考音色按上传顺序占用 easy makeAudioList 的 audio1..audio10 后汇入编辑器 audio 输入（槽位 audio1..audio10）。槽位顺序即全局资产顺序，与 <Picture n>/<Audio n> 局部编号一一对应；首镜 continuity_mode 为 shot，其余为 context。
场景输入不再配置素材用途（mediaRole）子类：图片/音频/视频列表只有媒体类型，人物/场景/道具/音色写在输入名称里（如“人物资产”“参考音色”）；设计器没有该下拉，新的create_scene/update_scene_draft也不要传。旧发布快照仍可能带mediaRole，固定发布版 get_scene 会原样回传 inputRequirements.mediaRole 与 inputSchema x-media-role；它不改变类型、权限、固定版本或执行行为，编辑草稿时不必也不应补配。
先保存并validate_scene_draft，得到用户明确确认后预存publicationId再publish_scene。必须已有两个直连提供商选择、含音频列表桥接的导演台ComfyUI工作流；配置或发布不执行模型。真实生成须另获用户授权并固定versionId/runId；按get_step_result读取Writer脚本、AIXG提示词与prepare_console的manifest（分段帧数、衔接模式与槽位映射），响应丢失先按原ID对账。

## 2. 入口与部署

后台开发端口默认8798、正式端口默认8799。MCP 默认连接正式后台，可通过 ZANE_BASE_URL 指向开发/测试后台。
MCP 是 Python 后端的进程内 Streamable HTTP `/mcp`，与 HTTP 业务接口共用同一 `OperationRegistry` 和身份服务；不启动额外 worker、不直接读写业务库、不读取后台配置文件、不自动重启后台。`/api/v1/ai` 只是业务发现接口，不是 MCP transport URL。
POST <后台地址>/mcp，必须用 Authorization: Bearer <ZANE_API_TOKEN>；请求 Content-Type 为 application/json，Accept 同时包含 application/json 与 text/event-stream。响应可以是 JSON 或 SSE；没有服务端 MCP 会话，GET/DELETE 会话操作返回 405。工具、资源、提示词、身份和场景授权与 HTTP 业务调用完全一致。凭证缺失或无效先返回 401 AUTH_REQUIRED 与 WWW-Authenticate: Bearer，不会进入 MCP 工具调用。
客户端配置示例见 `examples/mcp/codex.toml`（URL `http://127.0.0.1:8799/mcp`）和 `examples/mcp/http.json`；没有自动修改任何客户端的全局配置。修改后台地址后在客户端重新加载 MCP。
`bun run ai:doctor` 只读核对后端契约与生成物是否同源，不启动服务、不执行生成。大型素材上传/长时间提交准备可增大客户端工具超时；超时不是任务失败。

## 2.1 网页、HTTP、MCP 的场景一致性

三者共用同一 WorkspaceService/PostgreSQL，场景、流程、发布版本、预设和任务草稿只维护服务端一套。浏览器不读写本地业务场景库，不从旧localStorage初始化、不补默认或已删除场景、不改写已发布快照；未初始化时网页只提供显式空工作区初始化。管理端编辑只保存在内存并立即提交 /api/workspace/merge，浏览器不再保存待提交副本：刷新页面后未取得回执的编辑会丢失，界面用「编辑待同步」与服务端revision如实提示；提交失败保留失败基线，重试不会跳过它。
get_workspace_status（GET /api/workspace/status）轻量返回 authority:postgresql、initialized、workspaceRevision、catalogView:draft、executionView:published。网页显示当前来源地址和共享配置 revision；与get_workspace/list_scenes核对时，先确认后台地址，再确认同一revision。
list_scenes 与网页场景目录保持同一顺序，title/summary为草稿名称，publishedTitle/publishedSummary为当前发布快照名称。draftRevision与get_scene_draft.revision一致，draftMatchesPublished标记内容差异；草稿重命名不会改掉创作页/get_scene的旧发布名称。
场景目录默认limit:50（最大200）；hasMore:true时按nextCursor续读，不能将第一页当作全部场景。游标绑定工作区revision；跨页编辑、删除、排序或其他配置变更返回409 SCENE_PAGE_CHANGED，重读第一页以避免拼出混合目录。无效游标400 INVALID_SCENE_CURSOR，无效参数400 INVALID_AI_REQUEST。空目录返回scenes:[]、total:0、hasMore:false，不补内置场景。
场景展示标题只取对应scene.title，不能用workflow.name代替：后者是独立流程配置名，复制/导入后可以沿用原名。创作表单和版本列表使用各自发布快照的场景标题；空输入任务草稿的摘要回退到该场景标题。场景改名不自动改流程配置名、不自动发布、不重写历史运行workflowName；运行记录中的workflowName仍表示当时的流程名，不是最新场景标题。
get_scene_draft 的 view:draft 对应流程配置；get_scene 的 view:published 对应创作页，按明确versionId读取不可变发布快照；正在创作的网页可能保留打开时的旧versionId，须用该ID核对，不自动切到新版。目录统一不等于自动发布草稿；历史运行保持原快照。
网页每3秒检查轻量revision，回到页面/网络恢复时也检查；未编辑时自动加载新增、编辑、排序、发布与删除。存在未同步写入、正在编辑字段/打开对话框或处于创作表单时只显示配置更新，保留内容；退出编辑后再同步，创作页先保存任务草稿再显式刷新。创作打开时固定发布快照，保存任务草稿的回执也不会暗中切换版本或重置输入；新发布版会单独提示。读取期间产生的新编辑或保存回执也会阻止旧快照覆盖。
网页通过get_workspace_status每3秒读取权威revision；端点404/5xx时直接显示同步错误并保留当前编辑，不降级到localStorage，也不读取旧后台快照。目录分页与视图字段由当前后端契约提供，不能因为前端/MCP文件已构建就声称已上线。重启只切换工作台，不需要重启直连模型提供商或ComfyUI。
写入409时仍需重读并决策；不要清除浏览器缓存/未同步队列、自动换ID重放、写镜像JSON、修改PostgreSQL或强行重启来解决场景差异。手动放弃本机配置必须明确确认，且只有成功读取、无在途保存时才清除队列；读取失败保留原修改。

## 2.2 流程配置差异预览（1.5.5）

网页流程配置的差异预览与 get_scene_draft_diff（GET /api/v1/scenes/{sceneId}/draft/diff）共用 SceneDraftService/PostgreSQL。对比对象是服务端已保存草稿与当前publishedVersionId的不可变快照；不是上一条历史版本，也不从浏览器缓存或实时共享预设替换发布基线。尚未发布时baseline:null，明确按空基线展示首次发布内容。
comparisonBasis:publication-ready 表示步骤复用发布时本地prepareStep规范化，避免能力版本固定和默认配置产生虚假差异；旧网页/历史未固定能力版本的步骤仅在对比副本中做同样规范化，已固定的历史版本不替换，原快照绝不改写；不能代替validate_scene_draft。规范化失败仍展示草稿并返回preparationWarnings，须修复后校验再显式发布。预览不写入、不发布、不执行模型、不创建任务。
changes按场景、流程设置、输入、步骤、输出及关联预设分组，按稳定ID/key对齐（ComfyUI绑定为direction:key）。kind为added/removed/changed/reordered；数组插入不会将后续对象误判为改动，排列顺序单独显示。path是语义对象定位，不是可执行JSON Patch；changeId稳定用于按需读取。baseline包含versionId/version/publishedAt，draftRevision供后续校验/发布，revision仅用于此差异快照。
默认limit:50，最大100；单页值文本预算65536码点，可能提前分页/分段而不是静默截断；summary/total涵盖所有差异，hasMore时使用nextCursor并沿用revision继续读取。每项before/after默认最多4000 Unicode码点（valueLimit最大32768），present区分不存在和null/空串，format区分文本/格式化JSON，complete:false与nextOffset明确标记未读完，不能把摘要当完整值。用get_scene_draft_diff_value传sceneId、revision、changeId、side、offset:nextOffset、limit继续读取；complete:true才结束。
界面仅在保存确认后预览，可传contentHash核对服务端与当前编辑一致；409 SCENE_DRAFT_CHANGED须等待保存/重读get_scene_draft。草稿、发布指针或能力配置变化导致409 SCENE_DIFF_CHANGED，丢弃旧分页拼接并从第一页重读。无关场景编辑不使差异失效。无效/跨场景游标400 INVALID_SCENE_DIFF_CURSOR，未知changeId为404 SCENE_DIFF_CHANGE_NOT_FOUND，值offset越界400 INVALID_SCENE_DIFF_OFFSET；HTTP未知键/错误类型400 INVALID_AI_REQUEST。读取响应丢失可重读同revision，不能换ID重放写入。
预览后仍按get_scene_draft → update_scene_draft → get_scene_draft_diff → validate_scene_draft → 保存publicationId → 用户明确确认后publish_scene；没有差异不意味着已经执行，预览不授予发布或生成权限。两个差异工具仅管理员可用，普通用户不能读取流程配置/提示词。后台须升级到1.5.5才能使用此入口，仅构建前端/MCP不代表已部署；无需重启直连模型提供商或ComfyUI。

## 3. 正常生产顺序

get_workbench → list_scenes → get_scene（inputSchema/默认值/示例）→ prepare_scene → submit_scene → wait_run → get_run_outputs/get_step_result → 审核/收藏/选片/合成。

保存的 runId 可随时用 get_own_run（本人）或 get_run（管理员）回读同一运行快照里的 `receipt`：它是小型可回读回执，给出真实 scene/version（历史无版本元数据时显式 unknown，不回退当前场景）、有界输入字段与记录中的固定素材 assetId/assetVersion（字段来源可核则标明，旧 locator 未知则明确列出）、当前身份实际可用的产物选择器及 revision 语义、真实记录过的复用/续跑来源，以及状态与原有 nextAction。
回执只读，不等于完整输入/结果；值仍按 get_own_run_inputs/get_own_outputs/get_own_step_result 或管理端对应工具分页读取，媒体下载仍以 media-export 返回的 revision 为准。response 丢失时只按原 runId 再读，不重新提交。

prepare_scene 参数：sceneId、versionId、inputValues。它填默认值；允许额外输入键透传并保存在运行输入中，但额外键不属于场景表单字段，也不参与workflow.inputs字段级类型/必填校验。已声明字段仍按固定发布版本的选项预设校验输入类型、素材版本/文件和已安装能力配置；步骤引用仍由发布工作流中的显式绑定决定。
它不调用 模型/ComfyUI、不创建任务或复制运行归档。返回 validationScope 和 externalServicesChecked:false；不承诺外部服务在线、全部引用可执行、最终费用或生成质量。
submit_scene 会重新预检，并复制发布快照进运行。之后场景改版不会改变这个运行。
历史发布版本可以通过 versionId 使用，但版本最多保留10个，过期返回 SCENE_VERSION_UNAVAILABLE；不能静默换成新版本。
workflow.publishedScene 保存来源快照 ID/哈希/日期；局部重做可能编辑工作流，所以它是来源标记，不代表修改后仍等于发布版。

执行前明确用户授权范围：允许什么生成、多少镜头、哪些审核可代决、是否允许重做。只读与预览不产生生成费用；submit/resume/rerun/approve/redo 可能生成并付费。
没有内置费用精算或预算强制上限，不要声称工具已经限制花费。

HTTP 示例（scene-demo 需替换成 list_scenes 实际返回的 ID，version-demo 同理）：

~~~http
GET /api/v1/scenes/scene-demo
POST /api/v1/scenes/scene-demo/prepare
Content-Type: application/json

{"versionId":"version-demo","inputValues":{"brief":"商品展示短片"}}
~~~

提交之前先在 AI 的任务记录中持久保存 UUID，不能直到收到响应才保存：

~~~http
POST /api/v1/scenes/scene-demo/runs
Content-Type: application/json

{"runId":"0b2ddab7-5c7c-4c66-9e62-56bf6d083f3b","versionId":"version-demo","runTitle":"商品展示·第一版","inputValues":{"brief":"商品展示短片"}}
~~~

成功返回202：

~~~json
{"runId":"0b2ddab7-5c7c-4c66-9e62-56bf6d083f3b","status":"queued","createdAt":"2026-10-01T00:00:00.000Z","sceneId":"scene-demo","versionId":"version-demo","version":"12ab34cd"}
~~~

## 4. 状态机与有限等待

| 状态 | AI 应做的事 |
| --- | --- |
| queued / running | 等待或读取事件；禁止重复提交 |
| cancelling | 等待取消收尾；外部已经提交的任务/费用未必撤回 |
| waiting | 读取 pendingReview 与当前节点结果，使用最新 reviewId 决策；不是失败 |
| completed | 读取输出与 archiveWarnings；完成不代表每个 foreach 子项成功，仍检查 items |
| failed | 查看 error、失败步骤/子项、事件；优先预览局部重做 |
| cancelled | 不自动恢复；授权后才创建新 runId 续跑或局部重做 |
| stale | 中断运行；读取检查点后显式恢复，不能假设外部请求未执行 |

wait_run 默认等待20秒、最多30秒；到 waiting 或终态立即返回。timedOut:true 仅表示等待窗口耗尽，不是运行失败。
返回摘要包含 nextAction、pendingReview、步骤状态与输出数量；先get_run_outputs/get_step_result按需读结果，需要完整运行时才get_run。目录和事件都分页。
MCP 调用被取消、HTTP断开或AI停止等待，不会取消后台任务。真正取消用 cancel_run。

GET /api/v1/runs/{runId}/events/history?after=0&limit=100 返回 events、nextSequence、hasMore。
每次保存 nextSequence，下次作为 after；事件可能分页，不把一次返回当完整历史。
实时客户端可用 GET /api/v1/runs/{runId}/events，SSE重连带 Last-Event-ID；MCP用有限等待/持久化事件，不保持无限工具调用。

## 5. 审核不能绕过

先 get_run 得到 pendingReview.id、stepId、instruction，再读取对应 steps 的结果。

~~~json
{"runId":"0b2ddab7-5c7c-4c66-9e62-56bf6d083f3b","reviewId":"本次pendingReview.id","action":"approve"}
~~~

approve 可带 outputs 替换单次节点的部分结果；服务端会校验结果类型。逐项节点默认整批审核，不支持 outputs 编辑或逐镜独立暂停；需要「先出前 N 项、确认后再出剩余」时在草稿里给该 for_each 步骤配置 execution.reviewAfterItems=N（见 5.1）。
通用 review redo 会重做当前节点并产生新的 reviewId，但不接受模型反馈；系统问题用 submit_system_feedback 提交给管理员。
redo 可带 stepChanges 修改 promptTemplate、capabilityConfig、inputs；对象/数组配置是完整替换，不是深度merge。
approve 可能启动后续生成，redo 会重做当前节点并产生新的 reviewId。旧/重复reviewId 返回409 REVIEW_CONFLICT，重读后检查是否已执行，不自动再次批准。
waiting 时普通 resume/rerun 返回 REVIEW_REQUIRED。取消后恢复也不承诺绕过未批准关卡。

### 5.1 循环内确认点与并发引用（1.5.41）

「先出 2 张确认、再出剩余」不用把批次拆成两个步骤：给同一个 for_each 步骤加 execution.reviewAfterItems=2。它是**调度屏障**——第 2 项完成前不派发第 3 项，所以确认时恰好是这 2 张，并发不会越过该点；此时 pendingReview.scope=batch_items、afterItems=N，该步骤保持 running 而不是 completed。approve 复用已完成的前 N 项继续剩余项、不再在该点暂停；redo 只重做截至该点的这一段并再次暂停（新 reviewId）；两者都不重复生成已确认的前段，也仍不支持 outputs 编辑（逐项步骤只能退回重做）。它与步骤结尾的 review.enabled 相互独立、可同时配置，确认说明沿用 review.instruction；N 不小于遍历项数时不触发并在步骤 warnings 记录「审核点第 N 项未触发」；onError=stop 或 carry 出现失败时按原失败路径处理，不伪装成确认点。
并发可以跟随输入：execution.maxConcurrencyRef=input.<key> 指向本场景已声明的 number 输入，留空表示**不限制**（取 32，仍受 ComfyUI 全局并发预算 ZANE_COMFYUI_MAX_CONCURRENCY 与任务级上限约束）；0、负数、小数、超过 32 或非数字在预检/提交阶段返回 400 INVALID_ITERATION_CONCURRENCY，不会静默回退成串行；与静态 maxConcurrency 互斥，carry 恒串行。生效并发恒取 min(解析值, 本次遍历项数)。
单项瞬时失败可以重试：execution.itemRetries=0–3（默认 0，与历史一致只执行一次）与可选 itemRetryDelaySeconds=0–60（默认 5，指数退避、上限 60）。只重试瞬时类——模型 HTTP 408/429/5xx、网络/套接字中断、请求超时，以及上游半途断流导致的输出解析失败；鉴权、参数/校验、schema/契约、业务 4xx、取消、直连与 ComfyUI 失败一律不重试。重试发生在**单项内部**：项序、reviewAfterItems 屏障与 carry 前缀复用都不受影响；每次重试在该项 warnings 记一条（第几次、原因、等待秒数），等待期间取消立即中断，重试耗尽后走原 onError/carry 失败路径。每次重试都重新调用模型、可能再次计费，所以默认关闭。

## 6. 局部修改与断点恢复

已完成结果可用通用 redo 重做；通用 redo 不带模型反馈，系统问题用 submit_system_feedback 提交给管理员。原模板和旧运行不变；历史运行中已有的 feedbackHistory 只作为历史记录读取，不宣称新写入。
优先 preview_rerun，检查每步 action:reuse/run/replace、reason 及镜头索引。输入变化可能影响整个下游，不只一个节点。
同一份 changes 预览确认后再 rerun，使用新的、已保存的 runId。预览不是持久化锁定计划；提交时重算并校验来源状态。

~~~json
{
  "sourceRunId":"0b2ddab7-5c7c-4c66-9e62-56bf6d083f3b",
  "changes":{"rerunSteps":[{"stepId":"video-generation","itemIndexes":[2]}]}
}
~~~

itemIndexes 从0开始；stepId 必须来自实际工作流；不要把显示名或镜头编号当 ID。
stepOverrides 修改提示词/绑定/配置，outputOverrides 代替上游文本/JSON结果，inputOverrides 修改场景输入；未改部分由服务端判断可复用。
resume_run 复用已持久化完成步骤，但尚未checkpoint的远程请求可能重做。系统不保证 exactly-once，不得把“断点续跑”描述成绝不重复计费。

## 7. 素材与媒体

管理员可管理全局素材目录。本人凭证可以用 list_own_assets、get_own_asset 读回本人素材，upload_own_asset 上传的素材归属从已验证身份取得。本人目录不返回他人或未归属历史。UI、HTTP、MCP 共用 AssetService 与 PostgreSQL，没有 AI 旁路库。
媒体执行输入首选真实assetId+assetVersion；previewUrl只是需鉴权的浏览器/HTTP显示接口，不是执行端读取凭证。后端在预检/入队阶段校验固定版本，提交时从权威素材服务归档同一任务私有副本。模型/AIXG把归档字节转换为inline图片附件，ComfyUI读取并上传同一来源，参考图顺序保持一致；不会把本机路径文本当图片，也不让两端自行取最新版。模型保留现有inline图片预算、必要时压缩；不会改变固定素材版本，ComfyUI继续使用原归档字节。不向ComfyUI/外部URL转发工作台token。管理员已有本后台同源（同协议/端口、loopback等价）或相对固定版本媒体地址也按同一服务解析；跨源地址仍为外部源，不取得本机素材权限，代理地址请用固定ID引用。普通用户仍只接受本人固定引用、不接受路径或URL。第三方multipart步骤（core.http_request的multipartImages）除本运行归档图片外，也接受本运行内已上传的ComfyUI图片附件：表单上传的图与同一次运行上游步骤产出的图都没有运行内归档副本，按配置的comfyuiBaseUrl从ComfyUI取回原字节后按引用顺序上传，只接受普通文件名/子目录段；显式开启multipartLocalFiles（默认false）后还可读取管理员本地导出根目录内的真实文件，与core.code的localExport/fileAccess共用同一授权边界并取真实路径校验包含性，拒绝越界与符号链接逃逸，用于「本地素材目录→第三方图生图」的固定流程。INVALID_ASSET_REFERENCE/ASSET_FILE_MISSING在排队前拒绝，不重传素材、不改提示词；读原runId确认真实失败后，显式resume_run保存新的runId并复用已完成步骤，不自动触发付费生成。OpenAPI x-asset-media-execution和媒体inputRequirements.mediaExecution提供机器契约。
list_assets默认24条、最多100条，可用q检索名称/description/分组/项目/标签，用kind/category/group/tag/project筛选；archived:true包含归档。摘要含currentVersion/versionCount/revision/versionsOmitted，不携带历史与大参数。hasMore时用同一筛选的nextCursor继续；游标绑定项目、身份、筛选与目录快照。ASSET_PAGE_CHANGED重读第一页，不拼接不同快照。项目值trim后最多160字符；缺失/空串是未分类。list_asset_projects返回非空项目的去重素材数，按count降序、项目名localeCompare升序；list_own_asset_projects只统计本人未归档素材。
get_asset读取一个摘要和当前固定reference；list_asset_versions分页读取新到旧的历史，每版含固定reference和parametersOmitted。get_asset_version读取一个版本；includeParameters:true按parametersOffset/parametersLimit读取JSON字符片段（默认8000、最多16000）。hasMore时沿nextOffset续读，完整拼接后解析，不能把片段当完整参数。
固定输入示例：

~~~json
{"reference_images":[{"assetId":"素材UUID","assetVersion":2}]}
~~~

不要只传 assetId，也不要运行时自动改成 currentVersion。归档不删除历史版本。
MCP 管理端用 upload_asset，本人用 upload_own_asset。传纯文件名 fileName 和标准 contentBase64（非空、解码最多 8 MiB，不含 data: 前缀）。不接收 filePath、URL 或 owner。指定 kind（image/video/audio/other）与可选 project；省略时新建默认为 other/default。使用结果的 reference 固定版本，解码后的字节数和 SHA-256 在 versions 中。
新建前生成并保存唯一 createId；新建与首次上传一次完成，不建空记录。续版传本人已有的 assetId 和当前 revision，不传 createId，未给出的名称、标签、说明等保留，kind 和 project 不可借续版变更。普通用户上传按本人限频与字节配额计算。
回执丢失先用 get_asset 或 get_own_asset 对账（参数 asset_id 填原 createId 或 assetId），核对 revision、currentVersion 和对应版本 sha256。ASSET_ALREADY_EXISTS 或 ASSET_REVISION_CONFLICT 都不是成功回执；不要换 ID 或盲目追加版本。 本人已成功写入后再按原 createId 或旧 revision 重发，不会重复扣上传配额；并发请求仍由数据库判定唯一成功者，不能假定竞争失败的一方不计配额。
更大文件（最多 250 MiB）用原始 HTTP POST /api/v1/assets/upload 或 /api/v1/self/assets/upload，查询参数如 ?createId=预先保存的UUID&kind=image&category=material，Content-Type: application/octet-stream，X-File-Name 用 encodeURIComponent 编码；请求体是文件字节，不是 JSON 或 multipart。
MCP 上传支持 name（160 字）、description（2000 字）、group 和 project（各 128 字）、category（64 字）、tags（最多 64 个，每个 128 字）；提供 tags 时完整替换。HTTP 可用 JSON 数组查询参数传 tags。
素材写入只保留按身份隔离的未确认操作ID/基线revision记录，用于按原ID对账；不缓存或恢复素材快照，重载仍读取服务端。
update_asset 必须带当前revision；project省略表示保持，空串显式清除、非空覆盖；409后重读，不能盲覆盖。

媒体访问：GET/HEAD /api/v1/assets/{assetId}/versions/{version}/media 支持Range。
缩放预览（显示用）：GET /api/v1/runs/{runId}/media/{filename}/preview?w=512，或在 output-media 上加 w。仅图片返回 WebP 派生图，非图片或缩放失败回退原字节；鉴权、HEAD/Range 与原媒体一致，不修改原媒体，也不用于执行/导出。需要原始字节时省略 w。
运行媒体用 GET /api/v1/runs/{runId}/output-media?stepId=...&itemIndex=...&outputKey=...&mediaIndex=0；最终输出不传stepId/itemIndex。本地归档（包括局部重做复用的祖先归档）支持HEAD/Range，不触发下载外部媒体或生成。
也可使用归档结果中已有的 /api/v1/runs/{runId}/media/{filename} URL；不要自行构造本地绝对路径。
相对 /api 地址应以工作台 ZANE_BASE_URL 为基址拼接；不要以MCP协议URI为基址。
当前 MCP 返回媒体位置与元数据，不把大视频/base64塞进工具结果，也不自动下载成片到AI机器。
看图（MCP 专用）：get_run_image / get_own_run_image 返回已完成运行中的单张归档图片。先读 get_run_media_export / get_own_run_media_export 取 revision，再传 runId+outputKey+revision+mediaIndex，可选 stepId/itemIndex；本人入口实时核验归属与场景权限，管理员入口要求管理员。服务端重新解析运行记录并复核revision与文件状态；不接收路径/URL、不下载外部媒体、不调用模型。非图片返回400，归档变化409，单张上限20MB。
单文件读取：GET /api/v1/{self/}runs/{runId}/media-file 加 outputKey、revision、mediaIndex（可选stepId/itemIndex）返回原始图片或音频字节、MIME与哈希，权限沿用媒体导出，支持HEAD。管理员 land_run_media 将单张媒体原子写入local-export根目录；target受根目录限制且扩展名须一致。onConflict默认skip，相同内容幂等；不同内容可skip/fail/overwrite。回执含路径、字节数和SHA256。视频继续用ZIP导出。

## 8. 选片与成片整理

1. create_clip_selection：sourceRunId、视频foreach stepId、outputKey、name；来源必须终态。
2. get_clip_selection 取全部 shotId/revision；get_clip_candidates 查询同一家族、相同分镜内容的候选。
3. update_clip_selection 用当前revision替换某shotId的source，或传完整shotOrder调整顺序；每次写入后保存返回的新revision。
4. 所有镜头有固定素材版本后，compose_clip_selection 用当前revision与新的已保存runId提交。
5. 整理只执行本地 core.code 自定义代码，按选片镜头顺序输出成片媒体序列与清单 JSON，不调用生成模型、不生成新媒体文件。等待新runId，读取成片与清单。

缺镜头会拒绝合成，不静默漏镜。清单本轮不提供裁切、转场、字幕时间线等完整剪辑器功能。
候选刷新不覆盖已选版本；更新和合成的过期revision返回409。

## 9. 响应丢失与冲突恢复（最重要）

| 现象 | 正确恢复 |
| --- | --- |
| GET409 RUN_PREPARING | 遵守Retry-After，继续查询原runId |
| POST409 RUN_ALREADY_EXISTS | 查询该runId并核对来源；它不是相同payload幂等重放成功 |
| POST超时/连接中断/5xx/非JSON | 结果未知，只查事先保存的runId；不换ID，不自动重新POST |
| 未知提交后GET404 | 可能仍在准备或请求尚未处理完，继续有界查询；不能马上当成未提交 |
| REVIEW_CONFLICT | 重读run，核对新reviewId/状态，旧决定不可重放 |
| WORKSPACE_CONFLICT / ASSET_CONFLICT / CLIP_SELECTION_CONFLICT | 重读对象与revision，重新合并/选择；不要覆盖并发更改 |
| CAPABILITY_VERSION_MISMATCH | 重新发现能力与场景配置，再决定是否重新发布 |
| SCENE_VERSION_UNAVAILABLE | 重读场景并重新确认新版本；不能静默升级 |

MCP 工具结果外层为 {ok,data?,error?,requestId?}，HTTP原始API通常返回业务对象或 {error,code}。
失败的 MCP 工具会带 isError:true；error 含 code/message/status/outcome/recovery，提交相关还带 runId。
调用参数不符合schema时由SDK拒绝，未到业务API；不要把它当生成失败。
outcome:unknown 明确表示变更可能已发生。即使AI没有收到 runId 的成功响应，也不能擅自重提。
可用 requestId 对照后台日志；它不是幂等键。

## 10. 配置场景与发布业务

单场景读取get_scene_draft，返回scene/workflow、它引用的预设、内容revision、contentHash和保留版本目录；不会搬整工作区。
创建使用create_scene，先保存scene.id；空工作区原子初始化。响应丢失先读同一sceneId，SCENE_ALREADY_EXISTS不是同请求自动成功，不换ID重建。
update_scene_draft必须带当前内容revision，提供的scene/workflow是完整部分替换（不是深层patch），省略部分保持不变。可随场景添加引用的新预设，不能暗中改已有共享预设。
流程输入可设置workflow.inputs[].defaultValue；按字段类型填写，select默认值须在options中。validate_scene_draft会校验默认值；发布后固定版本的inputDefaults/inputSchema和prepare使用它预填输入，提交人明确填写的值优先。默认值修改仍需用当前revision保存并显式发布，不会自动执行。workflow.inputs[].hidden=true会从管理创作页与普通用户网页输入表单隐藏字段，输入契约和流程执行仍保留该字段；隐藏必填字段必须有有效默认值。hidden只控制网页展示，AI/HTTP/MCP仍可按发布契约提交该字段，请勿用来存放需要保密或禁止用户提交的值。
number类型的场景输入可配置minimum和maximum，都是包含边界且可分别省略；required=false表示提交人可以留空，填写时UI与服务端都会检查范围。数字默认值也必须在范围内。get_scene的inputSchema及inputRequirements会返回范围；普通用户get_available_scene返回同样的发布快照限制。对象数组itemFields中的number也支持minimum/maximum，表单和服务端按每个行字段校验。反向范围会被草稿校验拒绝。
需要用户以普通表单填写对象数组（如规格列表）时，输入字段配置示例：{key:'specs',label:'规格数组',type:'json',required:true,inputMode:'object_array',itemFields:[{key:'size',label:'尺寸',type:'select',required:true,options:['S','M','L']},{key:'stock',label:'库存',type:'number',required:false,minimum:0,maximum:999}] }。itemFields的key唯一，type支持text/number/boolean/select，select必须提供options；数字行字段可分别设包含minimum/maximum，不设置的一侧不限制。表单显示可增删行的“尺寸/库存”控件，运行值为{specs:[{size:'S',stock:24}]}这样的类型化对象数组，不要把JSON文本传给用户表单。服务端按固定发布快照校验行结构、类型、数字范围、必填和选项，最多100行。get_scene/get_available_scene返回itemFields/inputMode和对应inputSchema；步骤仍可把该数组作为JSON引用或逐项遍历。用当前draft revision更新并显式validate/publish，不自动修改现有发布版本。
双采视频是现有ComfyUI配置：合并后的AI视频生成用core.code计算参考数量，并由startCondition在同一场景内选择Tela FL2VA、Tela Ref2VA或ComfyUI多音频分支。文生无设计版用Zane/video_双采.json；长文用Zane/video_双采_json.json。2条及以上参考音频走ComfyUI，不能同时带参考视频。改workflowFile必须同步核对bindings，不能只换文件名。
文本入口192.prompt、秒数155.value、分辨率115、视频92.video；参考图仍接192.ref_images。长文shot_json把完整iteration.item序列化为text写201.String；196现在是SelfLiftAvatarH3Sampler，不可写String；197是H3SigmaRefiner。长文保留逐项执行、192.length=iteration.item.frames、152.fps=24、素材ref_images/音色ref_audios、原生对白和无音乐策略以及原有拼接。
合并后的AI视频生成不再包含 writer/aixg 提示词步骤：输入 prompt 原样送入 Tela FL2VA/Ref2VA 或 ComfyUI 多音频分支，参考图按上传顺序传入（第1张对应 <Picture 1>）。参考图编号补丁只适用于合并前的历史流程，对已合并流程运行会明确报错而不是静默无改动；历史流程仍用 get_scene_draft/update_scene_draft 当前revision → validate_scene_draft → 显式publish_scene，不自动改已发布快照或历史运行，也不在执行层临时拼编号。
电商套图（自研版与第三方版）的 套图方案 / 转提示词 系统提示词同样必须写明参考图编号：商品图附件按上传顺序编号为 图1、图2……（附件前的“第 N 张”即 图N），每个方案都必须写明产品外观依据哪几张 图N；没有编号时只有前两张沾光的方案有外观依据，后面的方案会凭空长外观。规划要求里的“第 1 张/后续图片/每张图”必须写成“第 1 个方案/后续方案/每个方案”，否则模型会把输出序号当成附件序号。商品图输入标签用“商品主图”，与提示词里的称呼一致，不要留“新输入”。改法同样是 get_scene_draft/update_scene_draft 当前revision → validate_scene_draft → 显式publish_scene；草稿有未发布改动时先人工核对，不用脚本强改。
只迁移已确认场景的草稿，保留其他配置与旧发布/运行快照；核对已有未发布编辑后，用revision校验并显式publish_scene。配置迁移不submit_scene；需要外部客户端安装双采节点/工作流，草稿结构校验不会探测其安装。
validate_scene_draft固定revision，无生成副作用地校验结构、已声明引用、默认值、预设与能力；不检查实际业务输入/素材，也不调用远程服务。
publish_scene固定revision，先保存UUID publicationId作为versionId，服务端生成内容短哈希、发布快照并固定能力版本；发布不提交运行。然后用get_scene读取真正的发布版。
发布同publicationId/同revision在保留范围内不会创建第二版；旧请求回执不会把新发布版指针切回旧版。不同请求复用ID返回PUBLICATION_ID_CONFLICT。只保留最近10版，超出范围不能无限承诺去重。响应丢失优先get_scene(sceneId,versionId=publicationId)和草稿目录对账，不盲目换ID重发。
restore_scene_draft把指定保留版本恢复到草稿，不自动发布；共享预设冲突会克隆并重映射，其他场景和既有发布快照不变。
delete_scene需要当前revision和明确删除目标；删除工作区场景/草稿/版本目录，不删除运行、素材或媒体。只在用户要求删除时调用。
list_option_presets分页读取共享预设、revision和usedBySceneIds；save_option_preset新建省略revision，替换已有必须带当前revision。修改会影响引用它的草稿，历史发布选项不变。delete_option_preset有草稿引用时拒绝并返回sceneIds。
RESOURCE_REVISION_CONFLICT返回resource、expectedRevision、currentRevision和conflicts；重新读目标对象再决策。无关场景的变化不会让单场景写入误冲突；共享预设和发布目录变化会使关联场景revision失效。
只有高级批量工作区操作才get_workspace→保存完整base→编辑完整workspace→merge_workspace。base不能是摘要或被截断的JSON；不直接写PostgreSQL、JSON镜像或陈旧localStorage。
HTTP高级POST /api/v1/runs仍可提交完整workflow；常规生产优先固定发布版submit_scene。
单次步骤可声明 fallback={stepId,on:'definite_failure',errorCodes,condition?}。stepId 是后续单次步骤，不能使用旧版 runCondition。condition 仅引用场景输入和前序步骤输出，调用主步骤前求值。匹配指定错误码的明确执行失败使主步骤保留 failed、fallbackStepId 和空输出，目标按原顺序执行，其 startCondition 仅控制常规入口。下游直接读目标输出。省略 fallback 时沿用原失败即终止语义。取消、输入或配置错误、上游结果未知不触发。
生图场景 provider=auto/gpt/local，MP=1/2/4（默认 auto/1），images 可留空决定文生图或图生图。2/4 MP 强制本地 Tela H3 Image。所有本地路径先读取受控根目录的 H3 Image 提示词技能，再经 core.llm 直连 group/my-chat 改写；参考图按顺序作为图片附件供模型观察。技能或 LLM 失败即终止，不会把原提示词直接发给 Tela。1 MP 的 GPT 成功用原提示词；auto 明确 HTTP 失败（4xx/500/502/503）回退到改写和 Tela，408/499/504/524 或超时断线不回退。Tela 以 <Picture N> 作图像参考条件，不承诺像素保留或局部遮罩编辑。使用 get_scene/prepare_scene 核对发布版，提交可能计费。

运行状态订阅（本人）
create_own_run_subscription 只接受 runKind（scene_run/package_run）、原 runId、关注的状态和可选业务context。ownerUserId、projectDirectory、接收URL与secret均由服务端身份、当前项目和部署映射决定；不存在或含糊的接收配置会拒绝创建。创建前权威PostgreSQL会核验运行存在且归属本人；包运行也必须在两个包运行集合中唯一且归属本人。读取用 get_own_run_subscription，除订阅状态与revision外还返回该订阅的派发摘要（已投递时间、累计尝试次数、下次重试时间、最后错误码，最多20条事件明细，超出以hasMore标记）；摘要不含接收URL、secret、请求体或堆栈。取消用当前revision的 cancel_own_run_subscription。状态通知经持久outbox有界派发；模型收到的事件声明为新会话，并要求先按同一runId经工作台读取最新状态再行动。配置ZANE_RUN_SUBSCRIPTION_ROUTES为仅服务端环境的JSON对象，键为认证用户ID，值含url、secret、timeoutMs及可选durableAgentDuplicate；不得放进客户端配置或仓库。

## 10.1 输入契约与轻量结果

get_scene返回固定发布版本的inputSchema、inputDefaults、inputRequirements、missingRequiredInputs和inputExamples；prepare填默认值并再次验证真实输入及素材。schema描述结构，不证明素材存在、服务在线或业务内容已验收。
inputExamples标记requiresUserInput、missingRequiredInputs和syntacticallyComplete；示例文本须替换为实际内容，必需媒体不会伪造assetId。缺少素材时先list_assets/upload_asset并保存固定版本。
已知runId进度用wait_run(timeoutSeconds:0)即时摘要，不反复拉完整运行。最终输出用get_run_outputs，可按outputKey选择；单步结果用get_step_result，可按outputKey/itemIndex定位foreach镜头。
结果目录/foreach列表按cursor/limit分页，数组值按valueOffset/valueLimit分段。includeValues:false只看元数据；超过maxValueBytes明确valueOmitted/omissionReason/valueBytes，不能把缺省值当成完整结果。媒体提供精确source和HTTP预览地址，不嵌入二进制。
结果响应revision与cursor绑定到当前查询/结果版本；运行结果在分页中变化返回RESULT_PAGE_CHANGED，重新读第一页。输入、提示词和完整流程不会夹带在单步结果里。

## 10.2 日志查看（管理员，1.5.37）

系统日志以 PostgreSQL 为权威存储：迁移 0003 创建 system_logs（sequence、event_id、occurred_at、level、event、fields_jsonb 与关联筛选列）和单行 system_log_meta（store_id、revision、purged_count）。log() 落库前脱敏并裁剪，由独立 LogWriter 有界批量写入；进程缓冲只用于未落库/pending 及读库失败的降级视图，不写 JSONL 文件。已落库记录跨重启保留，admin/public/hotupdate 复用 writer，release 更新不关闭旧 writer。

GET /api/v1/maintenance/logs（get_maintenance_logs；旧名称 get_system_logs）在数据库连接打开时始终查库，即便本进程没有配置 writer。source=database、persisted=true 表示持久化页面；读库异常退回 source=process、persisted=false，并标明 fallback/readFailure。pending 包括排队与在途未提交记录，dropped 表示未落库丢弃，purged 是数据库累计保留清理条数；页面显示“已持久化/仅本进程/待写N/已清理N/降级原因”，不能把降级空页当成没有日志。

筛选支持 level 最低等级、event/excludeEvent 单个前缀、q、requestId、runId（含 sourceRunId/newRunId/parentRunId）、sceneId、packageRunId、releaseId、since/until，limit=1–200。sequence 降序 keyset 游标绑定筛选指纹与持久 store_id，因此跨重启与热更新有效；插入事务 advisory lock 保证 sequence 提交顺序。换筛选返回 400 INVALID_LOG_CURSOR；锚点被保留策略清理返回 409 LOG_CURSOR_STALE（retainedFromSequence/revision），需重读第一页。降级视图的进程游标不能跨重启或与 DB 游标混用。

ZANE_LOG_DB_ENABLED 默认 true；ZANE_LOG_DB_MAX_ROWS 默认 200000（1000–2000000），ZANE_LOG_RETENTION_DAYS 默认 14（1–365），writer 每 900 秒有界清理，更新 purged_count/revision；查询不清理。ZANE_LOG_BUFFER_ENTRIES 默认 2000（100–20000）只影响 pending/降级窗口；ZANE_LOG_STDERR 默认 true，ZANE_LOG_HEALTH 默认关闭，ZANE_LOG_LEVEL 控制采集下限。关闭本进程写入不会禁止读取历史。

凭证、提示词、正文、输入/输出整值 REDACTED；errorCode/status/stepId/runId 保留定位，短 errorSummary 脱敏后裁剪，不能外泄正文或密钥。事件统一 step.* / step.item.* 和 run.completed/run.failed/run.cancelled，provider.* 与 hotupdate.* 有中文分类标签。日志是旁路，不参与状态机。

运维文件仍只读 APP_DATA_DIR 下白名单 watchdog.log、watchdog-server.log、server.stdout.log、server.stderr.log、zane-server.stdout.log、zane-server.stderr.log；不接受任意路径，不写、不轮转、不删除文件。默认尾部 200 行，最大 2000，超过 4MB 只扫末尾并返回 scannedWholeFile/scannedBytes/complete/missing/truncated；totalLines/lineNumber 此时仅相对窗口。普通用户入口不提供日志读取。

### 10.2.1 日志内容的可读性（1.7.9）

管理端日志页不再只显示事件名与一整块原始 JSON：每行是「时间（含毫秒）+ 等级 + 分类 + 中文事件名 + 一行摘要 + 原始事件名」，下面一行是关键事实标签（请求方法与路径、状态码、错误码、运行/场景/步骤、耗时），失败条目再加一行完整原因并用红色标出。展开后按重要性逐项列出字段（错误字段最前，对象/数组格式化为 JSON），可单字段复制或复制整条；页头汇总本页失败条数并提供「只看警告与错误」。中文事件名与摘要是**展示层派生**（src/lib/logPresentation.ts），不改服务端契约、不做页面内二次过滤；未登记的事件原样显示事件名并用标量字段摘要兜底，绝不猜一个可能错的名字。运维日志的 JSON 行同样结构化展开，非 JSON 行（stdout 的普通输出）保留原文，并可切回「原始文本」逐行核对文件本身；被长度预算裁剪的行不再当作可解析 JSON。
http.error 现在记录 method、path、status、code 与错误码（原始异常文本整值脱敏，不含查询串），因此新日志能直接回答「哪个请求失败了」。此前只有 requestId 与状态码；对这类历史条目，页面用同窗口内相同 requestId 的 http.request 条目关联出方法与路径——关联不到时明确留空，不编造路径，也不修改历史条目。
页面以一句中文正文为主：每行只说「发生了什么」（如「步骤「出图」失败：上游 500」「任务已完成，用时 2 分 5 秒」），接口路径、requestId、字段名与事件名默认不进正文，收在展开后的「技术信息」折叠区；运行ID只作为可点击的短标签出现。
默认不请求纯接口调用：页面用 excludeEvent=http.request 在服务端排除（该参数为单个前缀，与 event 同时给出时先包含再排除），避免只有路径和状态码的条目占满窗口；需要时点「显示接口调用」取回。失败按「请求+状态码+原因」聚合，同一次失败的 request/error 两条先按 requestId 合并；成功的心跳轮询折成×N。展开一条会补同请求全部记录、运行上下文（状态/起止/用时/提交人/血缘/逐步状态，只读接口）与前后各三条。
运行执行现在会把步骤生命周期写进同一 PostgreSQL 日志表：step.started / step.completed / step.completed_with_errors / step.failed / step.skipped / step.cancelled 与 step.item.*（含 runId、stepId、stepName、capabilityId、itemIndex、durationMs、message、warningCount、error）。因此 get_system_logs 用 runId 过滤时能看到一次运行的逐步过程，而不是只有 run.queued / run.completed 两条。这些条目与 run.checkpoint 一样**只是观察面**，不进入运行状态机、不改变审核/恢复语义，也不会因为日志缓冲被挤出而影响任何状态判断。

## 10.3 查看运行里的本机媒体（管理员，1.5.38）

core.code 的 fileAccess 会把受控根目录内的真实文件路径写进 text/json 输出（例如 characterPath 声明为 text、reference 声明为 json）。这些文件不在运行归档里，因此 output-media 读不了它们——它只服务声明为 image/video/audio[_list] 的输出。结果是界面上这类图完全看不见。
读取方式：GET /api/v1/runs/{runId}/local-media?outputKey=...&stepId=...&itemIndex=...&mediaIndex=...&w=...。**只提交坐标，不提交路径**：服务端按 (stepId,itemIndex,outputKey) 从运行记录取出该值，按本地媒体路径的首次出现顺序（去重）取第 mediaIndex 个。省略 stepId 表示最终输出；最终输出不接受 itemIndex。省略 w 返回原文件，指定 w 返回显示用 WebP 派生图（非图片或缩放失败回退原字节）。
判定规则（前后端共用同一份实现，两边必须一致，否则第 N 张图会错位）：整串必须是绝对路径（Windows 盘符、UNC、或 / 开头且非 /api/），且以媒体扩展名结尾。普通文本、非媒体文件（.txt）以及「文本里提到某个路径」都不算媒体，不会被误显示成图片。
授权边界只有一条：解析出的路径必须落在管理员配置的 local-export 根目录内部（与 core.code localExport/fileAccess 共用同一个根，经 get_local_export/update_local_export 配置）。越界与指向根外的符号链接/联接点都拒绝；未配置根目录返回 FILE_ACCESS_DISABLED；文件已被移动或删除返回 404 LOCAL_MEDIA_NOT_FOUND。**因此它不是任意文件读取代理**，可读范围就是管理员显式授权的那一个根目录，客户端无法用它读取根外任何文件。
该通道仅管理员可用，且不出现在用户专用入口；普通用户看本人结果时不会经此读取本机文件。只读：不写文件、不生成媒体、不调用模型、不计费。机器契约 x-local-media v1，OpenAPI 中为 media_local / head_local。

## 10.4 运行事件通知 Webhook（管理员，1.7.25）

「集成连接 → 运行事件通知」与 get/update_notification_webhook 共用同一 PostgreSQL 单例（revision 保护）：白名单事件（run.queued/started/waiting/completed/failed/cancelled/stale、step.failed、step.completed_with_errors、review.approve/redo）按 aggregateSeconds（5–300 秒）合并后投递；每消息最多 10 个事件，正文上限取全局 1900 与平台上限的较小值，超出明确截断。
中间层把**聚合**与**平台适配**分开：聚合层只产出统一文本与事件数组，平台差异集中在 domain/notificationFormats.ts 的适配器——discord {content,allowed_mentions:{parse:[]}}（不触发 @everyone，1900）、slack {text,unfurl_links:false,unfurl_media:false}（2900）、feishu {msg_type:"text",content:{text}}（3500）、generic {source,text,events[]}（1900）。换平台只改 webhookFormat；formats 给出各平台上限。
这是**观察面**，不是运行状态机的一部分：入队同步无 I/O、发送异步；失败只计入 delivery（failedMessages/droppedEvents/lastError），不阻塞也不改变运行、审核、结算与归档。429 按 Retry-After 或响应体 retry_after 退避（上限 5 秒）后重试一次；失败批不重排队，队列上限 200，重启后未发送事件丢失（不落库）。
地址含平台 token：明文存本机 PostgreSQL，**读接口只回 urlMasked**，明文不进日志、运行记录、输入、发布快照或导出。url 三态：省略=保持、空串=清除、非空=替换；启用要求已有地址且至少 1 个事件，清空地址同时关闭转发。保存/启用/读取都不发送；只有 test_notification_webhook 按当前适配器发一条固定消息，失败返回 sent:false。排障看 delivery 与 notification. 日志；运行状态仍以 get_run 为准。普通用户入口不提供这三个操作。契约 x-notification-webhook v1。

## 10.5 资源池与提供商瓶颈观测（管理员，1.7.22）

管理端「瓶颈观测」与 get_bottleneck_report（GET /api/v1/maintenance/bottleneck-report）共用同一只读服务，对已有运行记录、生命周期事件、当前执行队列与进程内通知失败记录进行有界汇总投影：
1. 窗口与边界：windowHours 默认 24，最大 168（7天），超限返回 400 INVALID_BOTTLENECK_QUERY；最多扫描 1000 条运行记录、每条运行最多扫描 1000 个事件、最多返回 50 组、响应体积控制在 64 KiB 以内。超限时截断并显式标记 scanCapReached 与 omitted。
2. 指标定义（本地观察）：排队耗时（queue）定义为 run.queued/recovered_queued 到 run.started；执行耗时（execution）定义为 run.started 到终态（completed/failed/cancelled/stale）。当事件缺失时回退到运行快照的 startedAt/finishedAt 并标记 snapshot 来源。所有耗时均为本地观测耗时，不代表上游模型/ComfyUI服务的实际延迟。
3. 样本门槛与分位值：少于 2 个样本时显式返回 insufficient_data: true，绝不伪造百分位（p50/p95/max 为 null）；样本充足时按最近秩法计算 p50/p95/max。
4. 归属与排除：提供商基于步骤 recorded settings 识别为 direct:<providerId>、mcp:<providerId> 或 comfyui；无法归属时计入 unattributed 并统计 missingProviderAttribution；时间戳缺失或无效时计入 missingQueueTimestamp/missingExecutionTimestamp/invalidTimestamp。通知投递失败统计进程内失败消息与事件数。
5. 可选 view=steps：省略 view 或使用 view=runs 时仍按整次运行归属。stepTimings.groups 的每个样本是一次真实步骤调度或逐项重试；gpu/general 是实际步骤池，旧 pool 过滤 comfyui 在此映射为 gpu。queue 只量进入队列至取得许可，execution 只量调用执行器至返回或抛出，排队后被取消的实测等待另见 abandonedWait，不产生执行样本。跳过/复用项和循环父容器不多算；旧数据没有实测端点时只报缺失，不拿运行或步骤快照时长补值。事件/尝试达到扫描边界见 stepTimings.coverage，缺失和不足两样本时不会填零。
6. 只读约束：本接口完全只读，不写数据库、不新增常驻采集守护进程、不访问提示词/输入/输出明细、不向外部提供商发送请求。

## 11. 接管验收清单

- 质检：get_run_audit → submit_run_critique（scope=spec|content|delivery；省略按 content）；模型评审由外部 AI/操作者读取证据后自行提交，工作台不内置模型评审端点。get_run/get_own_run 的 receipt.quality 只汇总本 run 每层最新一条评审的 state 与 overall，不内联 summary/findings：执行 completed 不代表规格/内容/交付已验证，缺失显示 unverified，不推断通过。细节见 changelog 1.7.20。
- 后台 /api/v1/ai 返回当前契约；worker就绪，场景已发布，能力版本匹配。
- bun run ai:doctor 只读核对后端 OperationRegistry 与生成的 AI 文档、HTTP 路径、MCP 工具和指南资源是否同源，不启动服务、不执行生成。
- bun run ci:local 在临时测试数据上完成静态门禁与 Bun 单测，不连接正式数据。
- AI任务日志保存 runId、scene版本、输入、事件游标、素材版本、reviewId 和清单revision。
- 需要排查后台问题时用 get_system_logs 按 runId/sceneId 聚日志，用 get_ops_log 读 watchdog/server 日志尾部；先看 buffer.dropped 与 complete/scannedWholeFile，不要把裁剪窗口当成完整历史。
- 已确认何时需要人工审核、允许的生成规模和重做范围。
- 提交响应丢失演练不会出现第二个运行；客户端断开不会取消后台运行。
- 正式后台升级由用户安排；本实现不自动重启正式服务或调用真实模型/ComfyUI。

机器契约：docs/ai-openapi.json（AI操作面与高级提交/媒体/SSE）；MCP 工具面：docs/ai-tools.md；HTTP 操作目录：docs/ai-operations.md。MCP 里契约导航读 zane://openapi/index（契约版本、x-* 契约键与逐路径操作事实），完整文档 zane://openapi 约0.6MB，只在确实需要逐操作请求/响应schema时读取，不要整份载入会话。
生成命令 bun run docs:ai，校验命令 bun run docs:ai:check；修改schema或手册源文件后一起更新，避免文档漂移。

## 13. 场景包（1.7.0）

**包是用户面唯一的产品单元**，场景降级为包内部件。包草稿 = 包级输入 + 有序组件项；每项固定 `sceneId+versionId` 并声明输入绑定（`input` / `literal` / `previous`）。校验：项 ID 唯一、只引用更早项、组件已发布、必填输入已绑定。

**发布自包含**：`publish_package` 内嵌组件快照并固化定价，组件改版或删除都不会让包悬空。`publicationId` 对账，不重复发布；不执行生成。

**服务自己定价**：包草稿可声明 `pricing`（`base` + `items` 按项 ID），发布固化为 `source=package`，替换内部场景或场景无定价都不影响收费；省略回退组件定价。

**运行**：`submit_own_package` 一次预扣全部上限价，逐项串行提交为普通子运行（不各自扣费）。失败、取消或确认点即停。`confirmAfter` 项完成后进入 `waiting_confirm`：approve 继续、redo 重跑本项，前段不重复生成。结算按已完成项计费并退还差额。

**用户面只给服务视图**：`get_own_package_run`/`list_own_package_runs` 只返回 `stage`、`progress`、确认点、失败重试入口与结算，不含组件名、步骤名、子运行ID或错误原文；产出用 `get_own_package_outputs`，本次运行的原始输入用 `get_own_package_run_inputs`。

**工程状态只读**：`get_own_package_state` 原样返回包自己在运行期用 `framework.store.set` 写下的账（例如「这一集已出了哪几段」），宿主不投影、不改写；`key` 省略时返回最近更新的那条并回显实际读出的 `key`。值超过 1MB 报 400 而不是截断；只能读本人已授权包，未授权 403、包还没写过账 404（当作「没有」而不是错误）。写入口只有包自己的 `run()`，本工具绝不写。

**原始输入可复用**：`get_own_package_run_inputs` 的字段取该次运行固化的包发布快照、值取提交时快照，之后改版或重新发布都不影响；分页、省略标记与媒体投影与 `get_own_run_inputs` 一致。返回值可直接作为 `prepare_own_package`/`submit_own_package` 的 `inputValues` 起点（媒体仍是本人固定 `assetId+assetVersion`），网页「再做一次」走的就是这条路径。

**授权单元是 `packageIds`**；组件场景不需要单独授权，只有组件授权而无包授权也不能提交。

**客户端入口（1.7.12）**：用户端没有独立首页，打开直接落在服务页；导航只有「服务」和「作品」（账户与反馈走顶栏图标）。只被授权一个服务时自动进入该服务的工作台，点顶部「服务」仍可回到目录且不会再次自动跳转。工作台里可「用这组参数」把某次运行的原始输入就地填回左侧表单（复用 `reusableInputs` 校验：只填当前发布版仍声明且合法的字段，媒体复用固定素材引用），不跳页、不提交、不影响计费路径；画布上的图是 512 预览，点开可看原图真实像素与体积。

**媒体输入的 `referenceType`（1.7.11 修复）**：步骤输入引用场景里的媒体输入（`sourceRef=input.<媒体字段>`）时，**必须同时声明 `referenceType`**（`image_list`/`video_list`/`audio_list`）。不声明时媒体引用不会被解析成运行期媒体值：`core.code` 的媒体输出端口拿不到任何媒体（返回空数组），`core.http_request` 的 multipart 上传直接报 `HTTP_REQUEST_MEDIA_UNSUPPORTED`。现象是「任务跑完了但没有图」或「传参考图失败」，从界面上看不出是配置问题。只有能力自己从运行输入里取媒体的场景（部分 core.llm/ComfyUI 流程）可以不声明，因此这不是全局强校验，而是改场景/建包时必须主动检查的一条。

**服务页面（presentation）**：包草稿的 `presentation` 随发布快照固化，决定用户打开这个包时看到的页面；只影响展示，不改执行与定价。两种骨架由 `layout` 选择：

- `layout: "page"`（默认）：介绍型整页，用 `presentation.page` 的有序区块拼出来——`hero`（eyebrow/headline/subline/showcase≤8/actions≤3/align）、`features`（items≤12，title/detail/badge）、`gallery`（items≤24、columns 2|3|4）、`steps`（items≤12）、`text`（body 必填、空行分段）、`form`（**每页最多 1 个**，submitLabel/note）、`results`（emptyHint）、`faq`（items≤16）、`cta`（headline 必填、label、action）。适合第一次了解服务的人。
- `layout: "workspace"`：工具型工作台，左边控制栏、右边结果画布，结果常驻不滚走，提交后原地出结果不跳页。**高频反复使用的出图/改图类服务优先用它**。此时 `page` 里不能再有 `form`/`results` 区块（工作台自带，重复会被拒绝）；文案在 `presentation.workspace` 里给：`title`、`subtitle`、`resultTitle`、`emptyHint`、`history`（boolean，底部历史条，默认显示）。`theme`/`promptIdeas`/`presets`/`resultLabels` 两种布局共用。

`theme` 支持 `accent`/`accentSoft`/`heroFrom`/`heroTo`（必须 `#RRGGBB`）与 `surface`（`light`|`dark`，决定整页底色）；`navLabel` 是顶部导航里的短名（默认取标题）；`footer` 是页脚说明与 `http(s)` 链接（非法协议被丢弃）。

校验口径：未知区块 `type`、重复的 `form`、`layout=workspace` 时仍配 `form`/`results`、`layout` 写错、必填缺失、超长文案、非法颜色在**保存/发布时**直接拒绝（`INVALID_PACKAGE_PRESENTATION`，指出第几个区块），不静默丢块——页面上少一块是看不出来的。省略 `page` 的旧包按 `hero`+`highlights` 合成默认页（主视觉 → 卖点 → 表单 → 结果），不需要补配置。发布后用 `get_available_package` 读到的是快照里的同一份 presentation；改页面要改草稿再发布，历史运行不受影响。

错误码：PACKAGE_ACCESS_DENIED / PACKAGE_NOT_PUBLISHED / PACKAGE_COMPONENT_UNAVAILABLE / PACKAGE_PREVIOUS_VALUE_MISSING / PACKAGE_NOT_WAITING / PACKAGE_NOT_FAILED / PACKAGE_BUSY / PACKAGE_REVISION_CONFLICT / PACKAGE_ALREADY_EXISTS / INVALID_PACKAGE_PRESENTATION。机器契约 x-packages v1。

## 12. 积分与卡密（1.6.0）

**积分是服务定价单位，不是上游成本镜像。** 模型提供商不回传精确 token 账单、ComfyUI 不报 GPU 秒数，所以不存在「按真实成本折算」的口径；积分只按**发布时固化的定价**计算。不要向用户宣称积分等于成本，也不要说系统能精确预测花费——能给的是上限。

**定价写在哪里。** 场景草稿的 `scene.pricing`（get_scene_draft 可见、update_scene_draft 可改、get_scene 返回发布版固化值）：`base` 是每次运行基础分，`steps` 按步骤 ID 定价。只能给调用外部服务的步骤定价（core.llm、comfyui（不含纯拼接）、core.http_request、core.mcp_tool）。`per_call` 每次调用计一次；`per_item` 按成功项计，**逐项来源是前序步骤输出时必须声明 `maxItems`**。省略 pricing 表示该场景不收费。金额**最多两位小数**，第三位小数直接拒绝而不是四舍五入；内部按「厘」整数记账，单价×项数、余额相减、结算与对账合计都不带浮点尾数。

**时序：预检 → 预扣 → 结算，单向。**

- `prepare_own_scene` / `prepare_scene` 返回 `costPlan`（上限价明细）与本人 `credits` 余额：先看够不够，再提交。
- `submit_own_scene` 按上限价预扣（账本 `run_reserve:<runId>`），余额不足返回 **402 CREDIT_INSUFFICIENT**（带 required/available/shortfall，nextAction=redeem_code），不进入队列；提交被业务拒绝时全额释放。
- 运行到终态按实际成功产出结算（账本 `run_settle:<runId>`）：completed 的步骤与逐项计费；failed / skipped / cancelled 与复用项（reusedFromRunId）不计费；差额退还。**charged 永远不超过预扣价，永不事后补扣**，所以「跑到一半发现积分不够」不会发生。
- `waiting`（等人工审核）不是终态，不结算；approve 继续执行、redo 重跑的部分都在同一份预扣里，不会二次收费。续跑/局部重做会新建运行并按来源运行固化的 pricing 重新预扣。

**幂等与对账。** 余额是账本（credit_entries，append-only）的物化值，两者同事务更新；幂等键是 `run_reserve:<runId>` / `run_settle:<runId>`，因此响应丢失后按同一 runId 查询即可对账，**不会重复扣费也不会重复退款**。`get_own_credits` 的 `available` 等于 `balance`：预扣（run_reserve）是**真扣款**，提交那一刻就已经从 balance 里减掉了，所以可用资金就是余额本身；`reserved` 表示「当前余额里有多少是进行中运行的未结算预扣」，只用于对账与显示进度，**不再从 available 里二次扣减**（否则同一笔钱会被扣两遍：提交时显示少一倍、结算后 reserved 归零又「回升」）。

**租户公平配额与步骤并发。** `ZANE_MAX_ACTIVE_RUNS_PER_USER`（默认 0=不限制）限制单账户在跑数（排队+执行+等待审核都算占用）；超出返回 **429 USER_RUN_LIMIT_REACHED**，遵守 Retry-After 等待，不要靠换 runId 重试。系统并发按**实际执行步骤**分两池，任务可以同时推进：GPU 步骤（ComfyUI、Tela、audio.cpp TTS、视频后处理）受全局 `maxActiveGpuSteps`（`ZANE_MAX_ACTIVE_GPU_STEPS`；旧名 `ZANE_MAX_ACTIVE_RUNS`，默认 1）限制——该上限对所有 GPU 步骤全局生效，不是按 ComfyUI 上游地址分别计数；提示词、远程 LLM、HTTP、代码等通用步骤受 `maxActiveGeneralSteps`（`ZANE_MAX_ACTIVE_GENERAL_STEPS`；旧名 `ZANE_MAX_ACTIVE_GENERAL_RUNS`，默认 4）限制，两者均 1–32 且经 get_task_concurrency/update_task_concurrency 同一 revision 保存；保存值或环境默认值在进程启动时（含热更新宿主启动）应用一次；旧字段 maxActiveRuns/generalMaxActiveRuns 只是兼容别名，现在表示步骤数。步骤在取得名额后才写 startedAt 并开始计时，排队等待不计入步骤用时；取消会中断等待且不写开始记录。调高即时放行等待步骤，调低不打断已取得名额的步骤。for_each 每个实际执行项单独申请/释放名额，跳过项、审核等待与复用项不占名额；ComfyUI 步骤级 `ZANE_COMFYUI_MAX_CONCURRENCY` 与 for_each 的 maxConcurrency 仍独立生效。audio.cpp TTS 与 Tela、ComfyUI、视频后处理共享同一 GPU 互斥屏障串行，避免本地模型同时抢占显存。

**卡密（CDK）。** 管理员 `create_redeem_batch` 生成批次（faceValue、count≤500），**固定返回 200**：用 `created` 区分本次新建与原批次回执（同 batchId 不新建、不重复发码）。明文存本机 PostgreSQL，可随时 `list_redeem_codes` 回读与导出；明文上线前的旧批次 `recoverable=false`，只能作废重发。作废：`void_redeem_code` 单张、`void_redeem_batch` 整批；**已兑换也可退**，默认 `reclaim=true` 按面值收回并写 `cdk_refund`，余额不足扣到 0、缺口在 `shortfall`。明文不进用户端、日志与运行记录，兑换校验仍用哈希。用户 `redeem_own_code` 同码重复提交返回 `alreadyRedeemed` 且不重复加分；他人已用、不存在、作废统一 **REDEEM_CODE_INVALID** 防枚举，兑换与登录共用限流。

**自助注册。** 默认关闭；`ZANE_SELF_SIGNUP=true` 时用户入口可 `POST /api/auth/register`（用户名+密码，密码≥10位）。新账号**空场景授权**、积分按 `ZANE_SIGNUP_GRANT_CREDITS` 赠送（默认 0）；注册成功不等于可用：要管理员 `set_user_scene_access` 授权场景、再兑换积分才能提交。`/api/auth/status` 的 `signupAvailable` 是唯一判据。

**对账。** `get_credit_reconciliation`（仅管理员，只读）逐账户给出余额、流水累计、未结算预扣，并单列两类异常：余额≠流水累计（有人绕过账本写余额）、退款超过预扣（多退）。**结算写错时余额与流水会一起错，所以只看一致性发现不了问题，必须同时看 reserved 是否长期不下降**；它只报告事实与计数，不自动修复。

**常见错误码。** CREDIT_INSUFFICIENT（402，余额不足，读 available/shortfall）、CREDIT_REVISION_CONFLICT（409，调账前先重读）、USER_RUN_LIMIT_REACHED（429）、REDEEM_CODE_INVALID / REDEEM_CODE_EXPIRED / REDEEM_CODE_USED（卡密）、INVALID_CREDIT_CURSOR（400，流水游标无效）、REDEEM_CODE_NOT_FOUND（404，卡密不存在）。

**边界。** 计费不改变运行状态机与审核语义；管理员提交的运行不计费；历史运行没有定价记录也不补扣；积分表在本地 PostgreSQL，不随项目目录变化，也不进发布快照（快照里只有 pricing 规则）。

## 14. Tela 受管 serve 本地生成

管理员先用 get_tela_settings 读取系统单例。Windows 默认 CLI 位于 `D:\soft\tela\tela.exe`，模型根目录为 `D:\project\comfyui\models`。list_tela_models 按 diffusion_models、text_encoders、vae 或 loras 分页返回候选文件元数据。update_tela_settings 使用当前 revision 完整保存，409 或响应丢失先读取同一单例对账。check_tela 运行版本检查与 doctor，检查 CUDA、FFmpeg 与模型文件。它不会生成媒体。serveEnabled 表示工作台托管的常驻 tela serve，默认开启且是唯一生成方式；关闭只会明确失败，不会回退 one-shot CLI；serveIdleFreeSeconds 控制 Tela 空闲后释放显存的秒数，默认 1800，0 表示仅由其他 GPU 步骤开始前显式释放。LoRA 以模型根目录内的绝对路径传给 Tela serve。工作台仍有排队或运行任务时，自动释放会继续延后；ComfyUI 和视频后处理开始前仍会显式 `/free`。本机 `audio.cpp` 步骤（`audiocpp_tts` / `audiocpp_asr` / `music`）在目标 GPU 物理空闲显存满足模型估算需求加安全余量（默认 2048 MiB，`ZANE_GPU_VRAM_HEADROOM_MB`；开关 `ZANE_GPU_SKIP_YIELD_WHEN_ENOUGH_VRAM`）时跳过 `/free`，若随后命中 OOM 则自动 `/free` 并重试一次；`backend="cpu"` 时直接走通用池，不占 GPU 锁也不触发 `/free`。远程提示词或 GPT 生图不触发让渡，本地 Tela 生图也不会在开始前释放自己的 serve。serve 只监听 127.0.0.1，只由工作台管理，不要手动启动或接管实例。
选择 core.tela v1，令 capabilityConfig.role 为 fl2va、ref2va 或 image。result 必须为单件 PNG 的 image_list 或单件 MP4 的 video_list。步骤 inputs 只绑定 prompt（单个完整 H3 提示词）。shots/storyboard 是明确拒绝的兼容输入：AI 视频场景保留 hidden、非必填、默认空数组的 workflow.inputs.shots 与参数步骤绑定，旧客户端即使 prompt 有效并提交非空 shots 也在 LLM/生成前失败，不静默忽略；不禁止其他 ComfyUI 场景声明和使用 shots。所有生成只走受管 serve，没有 one-shot CLI 或 --shots 路径。媒体绑定使用 referenceType，素材须已在本次运行归档；当前只放行 ref2va 的 references（图片）按 tela serve `/v1/videos` JSON `refs[]` data URI 契约提交，该放行只证明字段映射，不声称已完成真实生成实测。引导视频、音频、首尾帧及其他角色参考媒体的 data URI 接口仍无可信真实验证，在启动和提交前以 TELA_MEDIA_UNVERIFIED 拒绝，不得用 mock 成功或二进制解析代替实测，也不得丢弃媒体。fl2va 支持首尾帧，ref2va 支持最多九张参考图、一段引导视频和一段参考音频，image 支持参考图。音频可用 generate、forced、none，forced 要求已归档引导视频或输入音频。referenceMegapixels（0.05–4）为每张参考图设置像素上限，默认 1 MP；Tela 按原比例缩小、不放大，引导视频和参考音频不加该限制。采样字段见能力目录与 OpenAPI TelaStepConfig。
可选 refCache=off/auto/dna 仅用于 Ref2VA，映射 --ref-cache；auto 由 Tela 决定是否启用 DnA 参考 KV 缓存。视频可选 attnQuant=fp8/fp4，映射 --quant attn=...；fp4 需要 Tela >=0.4.11 与 RTX 50 系 Blackwell（sm_120+），属于精度取舍而非无损承诺。另可选 Tela 0.5.20+ 提速与画质字段：sparkReblockReuse（boolean，映射 --spark-reblock-reuse）、spectral（off/on[:delta[:min_scale]]/fixed:schedule，映射 --spectral）、latentUpscaler（off 或 <name>[:<S1>+<S2>][:split=<sigma>][:size=<WxH>|x<scale>][:denoise=<d>]，映射 --latent-upscaler，与 spectral 互斥）、swigluQuant（boolean，映射 --swiglu-quant）随请求 options 透传；crf（0–51 整数，默认 16，超分底片建议 10–12）随请求顶层字段透传；cudaGraph（auto/on/off，映射 --cuda-graph）与 refinerResidency（auto/host，映射 --refiner-residency）随 serve 启动参数生效。所有可选字段省略时不发送对应参数，不改变旧场景；不开启其它量化，不替换底座、LoRA 或六步采样。refCache 需要 Tela >=0.4.9。新字段先保存并校验草稿，再显式发布；更新程序本身不自动切换场景发布版。
系统设置 loras 可为每个已配置角色选择一份 LoRA，用 {file, strength} 指定；file 是 loras 内的相对文件名，例如 h3/model.safetensors，strength 为 0–2，默认 1。候选清单包含 loras 子目录。步骤可以通过 knots 设置从 1 严格递减到 0 的 sigma 数组；如填写 steps，步数须与 knots 的区间数一致。
参考音频声线和外部强制音轨的语义不同：audio_reference 是声线/说话人参考，最多一段，提示词用 <Audio 1> 引用；audio_input 是强制音轨，配合 forced 使用。Tela 单次最多一段参考视频和一段参考音频；需要 <Audio 2> 及以上多段参考音频的场景必须复用 core.comfyui 的 ref_audios 多路绑定。可用 core.code 统计参考音频数量，按数量以开始条件分流 Tela 与 ComfyUI。秒数、画幅和像素到 frames/size 的转换可用 core.code。
发布及预检只校验，提交授权固定发布版后才运行受管 serve；serve 关闭、管理器未装配或启动失败均明确失败，没有 one-shot CLI 或失败后回退。三个角色共用懒启动的单例，启动参数取当前角色的已配置模型，不依赖 Tela 默认 preset；切换签名先 `/free`，其他 GPU 步骤开始前也会 `/free`。所有本地 Tela 与 ComfyUI、audio.cpp TTS、视频后处理共用 GPU 步骤池并互斥运行。

跨进程与跨 generation 最多一个受管 Tela：Windows 系统命名租约覆盖进程真实存活期，STARTUPINFOEX JOB_LIST 在 CreateProcess 内原子把子进程加入 kill-on-close Job，无 suspended 后分配窗口；未知 Tela 只检测、不自动终止。关闭、取消或停止未确认进程退出时保留 process/Job/lease 并拒绝新 spawn。发送后的超时、断连、取消、清理和停止失败都保持 outcome_unknown，不覆盖为 sent=False，不撤销 submitting 标记或重复提交。恢复只复用完成回执、请求 hash 与输出 hash 均一致的归档媒体。

## 管理指定归属的既有分集

打开短剧工坊管理看板，在卡券或用户的目标分集选择「管理这集」。输入专用操作凭据；填写的归属 ID 必须是非秘密的卡券记录 ID 或现有账户 ID，不是卡密。服务端根据当前绑定校验有效性、套餐和剧集。没有身份目录的旧账户不会仅凭名字获得操作权限。

只读请求先用 `admin_list_owner_episodes` 定位，再以原样返回的 `episodeKey` 和 `episodeRef` 调 `admin_get_owner_episode`；写操作另需刚返回的版本号和唯一 `requestId`。可生成所选分段、选择本集已完成的版本和合成现有分集。换目标必须重新读取。同一请求不确定时原样重试，不另造新请求号；回执是已接收，不是成片。

本机操作端点为 `/mcp/admin/drama-episodes`，不替代制作端点 `/mcp/packages/drama_studio`，不挂在公共服务。两档独立凭据分别由部署者通过 `ZANE_DRAMA_ADMIN_READ_KEY`（只读）或 `ZANE_DRAMA_ADMIN_OPS_KEY`（读写）提供：不同且至少 32 个 ASCII 字符，建议使用随机值。只在管理客户端配置 `X-Zane-Episode-Key` 请求头，不在 URL、对话、Git 或公开配置中存放；未配置时不可调用。管理 MCP 仅接受回环连接及回环 Host。现有制作会话不会自动获得该权限。没有发卡、改余额、跨用户遍历或新建分集能力。

### Windows：使用独立的分集凭据

旧部署在没有专属目录时仍使用原来的环境变量，没有凭据就拒绝。部署者创建下述保密目录即选择私有来源，无须把管理密钥写进通用供应商配置。也可预先设置非秘密选项 `ZANE_DRAMA_ADMIN_KEY_SOURCE=windows-private`，要求目录就绪前一律拒绝。服务从 Windows API 获取系统卷，从当前进程令牌获取账户 SID，只读取该系统卷根下固定的 `ZaneWorkbench-EpisodeOperator-<SID>/keys.json`；不使用环境变量猜盘符或账户，不接受自选路径，也不依赖可重定向的用户档案目录。不自动创建文件或生成密钥。文件是一个小于等于 2048 字节的 ASCII JSON 对象，只可有 `read`（只读）和/或 `ops`（读写）两个字段。值须为各自不同的 32 至 512 个可打印、非空格 ASCII 字符；请由运营方的安全工具本地生成，勿贴到对话、URL、命令行、日志、项目或示例中。

建议正式运行时显式保持 `windows-private`：即使有人误删整个私有目录，原先的环境密钥也不能恢复。先创建空的专用目录，逐项核对权限与所有者，通过后才放入密钥；不要接管或复用来源不明的同名目录。

文件和其直属目录应仅允许当前服务账号、SYSTEM 与本机 Administrators 访问。上层既有路径不得允许其它主体删除、替换或重定向；网络盘、重解析点、硬链接和无法确认的所有者/权限均被拒绝。专属目录一旦存在，即使旧配置显式选择环境来源也不能覆盖它；文件缺失、内容错误、权限过宽、无法安全判定或模式名无效时拒绝。新请求读取轮换后的文件；撤销时保留安全空目录，不要删掉目录而意外恢复原先的环境来源。首次发布本能力仍走正常维护，不中断在途任务。

管理制作代理必须使用受限的独立 profile 和来源可核实、不可被其它普通用户替换的运行程序，连接固定回环端点。配置只保存秘密变量的引用，不复制普通制作 profile、提供商密钥或历史会话。读写权限覆盖有授权的目标用户剧集，并非只限一个样例；不包括发卡、作废、充值或改余额。独立 profile 不等于独立 Windows 身份：与运行账号使用同一 SID 的其它进程仍可能读取该账号的文件。私有来源限制的是其它本机普通账号直接读取或替换配置，不抵抗同 SID 进程、已被篡改的工作台/代理/启动器或本机管理员。
