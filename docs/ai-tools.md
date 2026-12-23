# AI 工具目录

由 bun run docs:ai 生成；不要直接编辑。参数细节见 ai-openapi.json，流程/恢复见 ai-operator.md。

## health_check

GET /api/health

- 权限：`public`
- MCP：`-`
- 幂等：`none`

基础存活探针

## ready_check

GET /api/ready

- 权限：`public`
- MCP：`-`
- 幂等：`none`

服务与依赖就绪状态（区分监听就绪与数据库校验状态）

## get_runtime_info

GET /api/v1/system/runtime-info

- 权限：`admin`
- MCP：`get_runtime_info`
- 幂等：`none`

读取管理员运行架构与核心能力清单

## get_runtime_release

GET /api/v1/self/runtime-release

- 权限：`authenticated`
- MCP：`get_runtime_release`
- 幂等：`none`

读取当前已认证身份可见的源码发布版本

## list_capabilities

GET /api/v1/capabilities

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

只读列出 7 大核心能力目录（供工作台设计器加载）

## get_maintenance_logs

GET /api/v1/maintenance/logs

- 权限：`admin`
- MCP：`get_maintenance_logs`
- 幂等：`none`

读取 PostgreSQL 持久化系统日志（管理员排障）

## get_maintenance_ops_logs

GET /api/v1/maintenance/logs/ops

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取受限白名单内运维日志文件的有界尾部窗口

## report_client_logs

POST /api/v1/client/logs

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

浏览器端异常上报（身份取自服务端会话，不接收正文）

## get_auth_status

GET /api/auth/status

- 权限：`public`
- MCP：`-`
- 幂等：`none`

查询身份初始化与入口能力

## setup_initial_admin

POST /api/auth/setup

- 权限：`public`
- MCP：`-`
- 幂等：`none`

在未初始化本机管理员时创建首个管理员并签发会话 Cookie

## login_password

POST /api/auth/login

- 权限：`public`
- MCP：`-`
- 幂等：`none`

用户名密码登录并签发 HttpOnly 会话 Cookie

## cdk_inspect

POST /api/auth/cdk/inspect

- 权限：`public`
- MCP：`-`
- 幂等：`none`

只读检查卡密面值与是否已绑定账户

## cdk_login

POST /api/auth/cdk/login

- 权限：`public`
- MCP：`-`
- 幂等：`none`

通过卡密一键开通或回到原账户

## get_own_account

GET /api/v1/self/account

- 权限：`authenticated`
- MCP：`get_own_account`
- 幂等：`none`

查询当前登录身份信息

## logout_session

POST /api/v1/self/logout

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

撤销当前会话并清除会话 Cookie

## create_own_api_token

POST /api/v1/self/api-tokens

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

签发 90 天 API Bearer 令牌（明文仅返回一次）

## list_own_tokens_compat

GET /api/v1/self/tokens

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

列出当前账号个人 API 令牌

## create_own_token_compat

POST /api/v1/self/tokens

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

创建个人 API 令牌

## revoke_own_token_compat

POST /api/v1/self/tokens/{token_id}/revoke

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

吊销当前账号指定 API 令牌

## list_users

GET /api/v1/users

- 权限：`admin`
- MCP：`list_users`
- 幂等：`none`

管理员分页列出账号

## get_user_detail_compat

GET /api/v1/users/{user_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

管理员按 ID 读取单个账号详情

## create_user

POST /api/v1/users

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

管理员创建新账号

## update_user

PATCH /api/v1/users/{user_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

管理员按 revision 乐观锁修改账号（改角色/停用/改密立即失效旧凭证）

## reset_user_password_compat

POST /api/v1/users/{user_id}/password

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

管理员重置用户密码并使旧会话/令牌失效

## get_own_credits

GET /api/v1/self/credits

- 权限：`authenticated`
- MCP：`get_own_credits`
- 幂等：`none`

查询当前登录用户的积分余额与未结算预扣

## list_own_credit_ledger

GET /api/v1/self/credits/ledger

- 权限：`authenticated`
- MCP：`list_own_credit_ledger`
- 幂等：`none`

分页查询当前登录用户的积分流水

## redeem_credit_code

POST /api/v1/self/credits/redeem

- 权限：`authenticated`
- MCP：`redeem_credit_code`
- 幂等：`none`

当前登录用户兑换积分卡密

## list_redeem_batches

GET /api/v1/redeem-batches

- 权限：`admin`
- MCP：`list_redeem_batches`
- 幂等：`none`

列出全部卡密批次

## create_redeem_batch

POST /api/v1/redeem-batches

- 权限：`admin`
- MCP：`create_redeem_batch`
- 幂等：`client_id`

按幂等 batchId 创建卡密批次

## list_redeem_codes

GET /api/v1/redeem-batches/{batch_id}/codes

- 权限：`admin`
- MCP：`list_redeem_codes`
- 幂等：`none`

查看指定批次的卡密明细

## void_redeem_code

POST /api/v1/redeem-codes/{code_id}/void

- 权限：`admin`
- MCP：`void_redeem_code`
- 幂等：`none`

作废卡密并按需收回面值与停用无有效卡账号

## adjust_user_credits

POST /api/v1/users/{user_id}/credits/adjust

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

管理员按 revision 乐观锁调整用户积分

## get_credit_reconciliation

GET /api/v1/credits/reconciliation

- 权限：`admin`
- MCP：`get_credit_reconciliation`
- 幂等：`none`

只读核对账本与余额及未结算预扣健康度

## get_settings_credit_reconciliation

GET /api/v1/settings/credits/reconciliation

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

前端积分对账页面读取入口

## list_own_credit_entries

GET /api/v1/self/credits/entries

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户读取积分流水别名入口

## void_redeem_batch

POST /api/v1/redeem-batches/{batch_id}/void

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

批量作废卡密批次中的有效或已兑卡密

## get_qwen_tts_settings

GET /api/v1/settings/qwen-tts

- 权限：`admin`
- MCP：`get_qwen_tts_settings`
- 幂等：`none`

读取 Qwen3-TTS 运行配置（不启动模型）

## update_qwen_tts_settings

PATCH /api/v1/settings/qwen-tts

- 权限：`admin`
- MCP：`update_qwen_tts_settings`
- 幂等：`revision_cas`

按 revision 乐观锁更新 Qwen3-TTS 配置（不检查或启动模型）

## get_connection_settings

GET /api/settings

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取 ComfyUI 与工作目录基础连接设置

## put_connection_settings

PUT /api/settings

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

保存 ComfyUI 与工作目录基础连接设置

## check_integrations

POST /api/integrations/check

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

探测已配置的外部连接器连通状态

## check_qwen_tts_settings

POST /api/v1/settings/qwen-tts/check

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

校验 Qwen3-TTS 运行器与模型路径是否存在（不加载模型）

## get_music_settings

GET /api/v1/settings/music

- 权限：`admin`
- MCP：`get_music_settings`
- 幂等：`none`

读取本机 audio.cpp (ACE-Step 1.5) 音乐生成配置

## patch_music_settings

PATCH /api/v1/settings/music

- 权限：`admin`
- MCP：`update_music_settings`
- 幂等：`revision_cas`

按 revision 乐观锁保存本机 audio.cpp 音乐生成配置

## check_music_settings

POST /api/v1/settings/music/check

- 权限：`admin`
- MCP：`check_music_settings`
- 幂等：`none`

只读检查 audio.cpp CLI 版本与 ACE-Step 模型路径是否就绪（不加载模型）

## get_blender_settings

GET /api/v1/settings/blender

- 权限：`admin`
- MCP：`get_blender_settings`
- 幂等：`none`

读取本机无头 Blender 白模预演配置

## patch_blender_settings

PATCH /api/v1/settings/blender

- 权限：`admin`
- MCP：`update_blender_settings`
- 幂等：`revision_cas`

按 revision 乐观锁保存本机 Blender 白模预演配置

## check_blender_settings

POST /api/v1/settings/blender/check

- 权限：`admin`
- MCP：`check_blender_settings`
- 幂等：`none`

只读检查本机 Blender 版本与预演模板脚本是否就绪

## get_tela_settings

GET /api/v1/settings/tela

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取 Tela H3 配置

## patch_tela_settings

PATCH /api/v1/settings/tela

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁保存 Tela H3 配置

## check_tela_settings

POST /api/v1/settings/tela/check

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

检验 Tela CLI 与模型目录就绪状态

## get_video_postproc_settings

GET /api/v1/settings/video-postproc

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取视频后处理（RIFE + Tela RelayVSR）配置

## patch_video_postproc_settings

PATCH /api/v1/settings/video-postproc

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁保存视频后处理配置

## check_video_postproc_readiness

POST /api/v1/settings/video-postproc/check

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

只读检查 RIFE、RelayVSR 权重、Tela 可执行文件与版本（不启动推理）

## list_tela_models

GET /api/v1/settings/tela/models

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

列举 Tela 模型目录文件

## get_task_concurrency

GET /api/v1/settings/task-concurrency

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取任务并发上限配置

## patch_task_concurrency

PATCH /api/v1/settings/task-concurrency

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁更新并发上限并热生效至调度器

## get_local_export_settings

GET /api/v1/settings/local-export

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取受控本地导出根目录配置

## patch_local_export_settings

PATCH /api/v1/settings/local-export

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁保存受控本地导出根目录

## get_notification_webhook

GET /api/v1/settings/notification-webhook

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取脱敏后的通知 Webhook 配置

## patch_notification_webhook

PATCH /api/v1/settings/notification-webhook

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁更新通知 Webhook（url 支持三态）

## test_notification_webhook

POST /api/v1/settings/notification-webhook/test

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

发送 Webhook 连通测试请求

## list_direct_llm_providers

GET /api/v1/settings/direct-llm/providers

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

列出 Direct LLM 模型提供商配置（密钥仅返回掩码）

## create_direct_llm_provider

POST /api/v1/settings/direct-llm/providers

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

创建 Direct LLM 提供商

## update_direct_llm_provider

PATCH /api/v1/settings/direct-llm/providers/{provider_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁更新 Direct LLM 提供商（apiKey 支持三态）

## delete_direct_llm_provider

DELETE /api/v1/settings/direct-llm/providers/{provider_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁删除 Direct LLM 提供商

## query_direct_llm_models

POST /api/v1/settings/direct-llm/providers/{provider_id}/models

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

向上游提供商只读探测模型列表并缓存

## list_mcp_servers

GET /api/v1/settings/mcp-servers

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

列出已配置的系统 MCP 服务

## get_mcp_server

GET /api/v1/settings/mcp-servers/{server_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取单个 MCP 服务详情

## create_mcp_server

POST /api/v1/settings/mcp-servers

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

创建系统 MCP 服务

## update_mcp_server

PATCH /api/v1/settings/mcp-servers/{server_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁更新 MCP 服务

## delete_mcp_server

DELETE /api/v1/settings/mcp-servers/{server_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 乐观锁删除 MCP 服务

## discover_mcp_tools

POST /api/v1/settings/mcp-servers/{server_id}/tools

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

发现外部 MCP 服务工具清单

## list_comfyui_workflows

GET /api/comfyui/workflows

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

列举 ComfyUI 工作流列表

## get_comfyui_workflow

GET /api/comfyui/workflow

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取 ComfyUI 指定工作流 JSON

## get_comfyui_node_info

GET /api/comfyui/node-info

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取 ComfyUI 节点定义信息

## upload_comfyui_image

POST /api/comfyui/upload-image

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

向 ComfyUI 上传参考图片

## upload_comfyui_audio

POST /api/comfyui/upload-audio

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

向 ComfyUI 上传参考音频

## list_scenes

GET /api/v1/scenes

- 权限：`admin`
- MCP：`list_scenes`
- 幂等：`none`

分页列出管理端场景草稿

## create_scene

POST /api/v1/scenes

- 权限：`admin`
- MCP：`create_scene`
- 幂等：`client_id`

创建独立场景草稿（行级 revision=1）

## get_scene

GET /api/v1/scenes/{scene_id}

- 权限：`admin`
- MCP：`get_scene`
- 幂等：`none`

读取场景草稿详情、缺失预设提示与已发布版本列表

## update_scene

PATCH /api/v1/scenes/{scene_id}

- 权限：`admin`
- MCP：`update_scene`
- 幂等：`revision_cas`

按行级 revision 乐观锁更新场景草稿（不影响其他场景）

## delete_scene

DELETE /api/v1/scenes/{scene_id}

- 权限：`admin`
- MCP：`delete_scene`
- 幂等：`revision_cas`

按行级 revision 乐观锁删除场景

## publish_scene

POST /api/v1/scenes/{scene_id}/publish

- 权限：`admin`
- MCP：`publish_scene`
- 幂等：`client_id`

按 publicationId 幂等发布不可变场景版本快照

## list_scene_versions

GET /api/v1/scenes/{scene_id}/versions

- 权限：`admin`
- MCP：`list_scene_versions`
- 幂等：`none`

分页查询场景不可变发布版本历史

## get_scene_version

GET /api/v1/scenes/{scene_id}/versions/{version}

- 权限：`admin`
- MCP：`get_scene_version`
- 幂等：`none`

读取指定不可变场景发布版本快照

## diff_scene

GET /api/v1/scenes/{scene_id}/diff

- 权限：`admin`
- MCP：`diff_scene`
- 幂等：`none`

对比场景草稿与已发布快照差异

## diff_scene_draft_page_compat

GET /api/v1/scenes/{scene_id}/draft/diff

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

前端差异预览：对比场景草稿与基线发布的分页结构化差异

## diff_scene_draft_value_compat

GET /api/v1/scenes/{scene_id}/draft/diff/value

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

前端差异预览：按需读取单条差异大值切片

## list_option_presets

GET /api/v1/option-presets

- 权限：`admin`
- MCP：`list_option_presets`
- 幂等：`none`

列出全部选项预设

## create_option_preset

POST /api/v1/option-presets

- 权限：`admin`
- MCP：`create_option_preset`
- 幂等：`client_id`

创建选项预设

## get_option_preset

GET /api/v1/option-presets/{preset_id}

- 权限：`admin`
- MCP：`get_option_preset`
- 幂等：`none`

读取单个选项预设

## update_option_preset

PATCH /api/v1/option-presets/{preset_id}

- 权限：`admin`
- MCP：`update_option_preset`
- 幂等：`revision_cas`

按 revision 乐观锁更新选项预设（不影响已发布快照）

## delete_option_preset

DELETE /api/v1/option-presets/{preset_id}

- 权限：`admin`
- MCP：`delete_option_preset`
- 幂等：`revision_cas`

按 revision 乐观锁删除选项预设（被草稿引用时返回 409）

## list_task_drafts

GET /api/v1/task-drafts

- 权限：`admin`
- MCP：`list_task_drafts`
- 幂等：`none`

分页列出管理端任务草稿（收藏置顶）

## save_task_draft

POST /api/v1/task-drafts

- 权限：`admin`
- MCP：`save_task_draft`
- 幂等：`revision_cas`

创建或按 revision 乐观锁保存管理端任务草稿

## get_task_draft

GET /api/v1/task-drafts/{draft_id}

- 权限：`admin`
- MCP：`get_task_draft`
- 幂等：`none`

读取管理端任务草稿详情

## set_task_draft_favorite

PATCH /api/v1/task-drafts/{draft_id}/favorite

- 权限：`admin`
- MCP：`set_task_draft_favorite`
- 幂等：`revision_cas`

设置或取消管理端任务草稿收藏标记

## list_available_scenes

GET /api/v1/self/scenes

- 权限：`authenticated`
- MCP：`list_available_scenes`
- 幂等：`none`

列出当前用户已获授权且已发布的场景目录

## get_available_scene

GET /api/v1/self/scenes/{scene_id}

- 权限：`authenticated`
- MCP：`get_available_scene`
- 幂等：`none`

读取授权场景的最新已发布快照详情

## list_own_drafts

GET /api/v1/self/drafts

- 权限：`authenticated`
- MCP：`list_own_drafts`
- 幂等：`none`

分页列出当前登录用户自己的草稿（收藏置顶）

## save_own_draft

POST /api/v1/self/drafts

- 权限：`authenticated`
- MCP：`save_own_draft`
- 幂等：`revision_cas`

创建或按 revision 乐观锁保存当前用户草稿

## get_own_draft

GET /api/v1/self/drafts/{draft_id}

- 权限：`authenticated`
- MCP：`get_own_draft`
- 幂等：`none`

读取当前登录用户自己的草稿

## set_own_draft_favorite

PATCH /api/v1/self/drafts/{draft_id}/favorite

- 权限：`authenticated`
- MCP：`set_own_draft_favorite`
- 幂等：`revision_cas`

设置或取消当前用户草稿收藏标记

## delete_own_draft

DELETE /api/v1/self/drafts/{draft_id}

- 权限：`authenticated`
- MCP：`delete_own_draft`
- 幂等：`revision_cas`

删除当前登录用户自己的草稿

## get_workspace_status

GET /api/workspace/status

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取工作区归一化目录投影状态

## get_workspace_projection

GET /api/workspace

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取由归一化表实时投影的工作区快照

## initialize_workspace_projection

POST /api/workspace/initialize

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

显式初始化工作区目录视图

## merge_workspace_projection

POST /api/workspace/merge

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

按三方工作区差分增量合并场景、预设与任务草稿

## list_assets

GET /api/v1/assets

- 权限：`admin`
- MCP：`list_assets`
- 幂等：`none`

分页列出管理端素材目录

## upload_asset

POST /api/v1/assets/upload

- 权限：`admin`
- MCP：`upload_asset`
- 幂等：`none`

管理端素材库：createId 新建并上传，或 assetId + revision 续版。MCP 传 fileName + contentBase64，解码最多 8 MiB；HTTP 传原始二进制。

## list_asset_projects

GET /api/v1/assets/projects

- 权限：`admin`
- MCP：`list_asset_projects`
- 幂等：`none`

汇总管理端素材所属项目分组

## get_asset

GET /api/v1/assets/{asset_id}

- 权限：`admin`
- MCP：`get_asset`
- 幂等：`none`

读取管理端素材详情

## update_asset

PATCH /api/v1/assets/{asset_id}

- 权限：`admin`
- MCP：`update_asset`
- 幂等：`revision_cas`

按 revision 乐观锁更新管理端素材元数据或归档状态

## list_asset_versions_compat

GET /api/v1/assets/{asset_id}/versions

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

分页读取素材版本历史

## get_asset_version_compat

GET /api/v1/assets/{asset_id}/versions/{version}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取素材单个版本详情及可选分片参数

## read_asset_version_media

GET /api/v1/assets/{asset_id}/versions/{version}/media

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

读取素材指定版本二进制内容（支持 Range / ETag / HEAD 与本人鉴权隔离）

## read_asset_version_preview_compat

GET /api/v1/assets/{asset_id}/versions/{version}/preview

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

读取素材指定版本预览流

## list_own_assets

GET /api/v1/self/assets

- 权限：`authenticated`
- MCP：`list_own_assets`
- 幂等：`none`

分页列出当前登录用户自己的素材

## upload_own_asset

POST /api/v1/self/assets/upload

- 权限：`authenticated`
- MCP：`upload_own_asset`
- 幂等：`none`

本人素材库：createId 新建并上传，或 assetId + revision 续版。MCP 传 fileName + contentBase64，解码最多 8 MiB；HTTP 传原始二进制。受本人上传配额限制。

## list_own_asset_projects

GET /api/v1/self/assets/projects

- 权限：`authenticated`
- MCP：`list_own_asset_projects`
- 幂等：`none`

汇总当前登录用户自己素材的项目分组

## get_own_asset

GET /api/v1/self/assets/{asset_id}

- 权限：`authenticated`
- MCP：`get_own_asset`
- 幂等：`none`

读取当前登录用户自己的素材详情

## update_own_asset

PATCH /api/v1/self/assets/{asset_id}

- 权限：`authenticated`
- MCP：`update_own_asset`
- 幂等：`revision_cas`

按 revision 乐观锁更新当前登录用户自己的素材

## list_clip_selections

GET /api/v1/clip-selections

- 权限：`admin`
- MCP：`list_clip_selections`
- 幂等：`none`

分页列出管理端选片清单

## save_clip_selection

POST /api/v1/clip-selections

- 权限：`admin`
- MCP：`save_clip_selection`
- 幂等：`revision_cas`

创建或按 revision 乐观锁保存管理端选片清单

## get_clip_selection

GET /api/v1/clip-selections/{selection_id}

- 权限：`admin`
- MCP：`get_clip_selection`
- 幂等：`none`

读取管理端选片清单详情

## patch_clip_selection_compat

PATCH /api/v1/clip-selections/{selection_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 增量修改选片清单镜头选择或名称

## get_clip_selection_candidates_compat

GET /api/v1/clip-selections/{selection_id}/candidates

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取选片清单各镜头候选素材

## delete_clip_selection

DELETE /api/v1/clip-selections/{selection_id}

- 权限：`admin`
- MCP：`delete_clip_selection`
- 幂等：`revision_cas`

按 revision 乐观锁删除管理端选片清单

## list_own_clip_selections

GET /api/v1/self/clip-selections

- 权限：`authenticated`
- MCP：`list_own_clip_selections`
- 幂等：`none`

分页列出当前登录用户自己的选片清单

## save_own_clip_selection

POST /api/v1/self/clip-selections

- 权限：`authenticated`
- MCP：`save_own_clip_selection`
- 幂等：`revision_cas`

创建或按 revision 乐观锁保存当前用户自己的选片清单

## get_own_clip_selection

GET /api/v1/self/clip-selections/{selection_id}

- 权限：`authenticated`
- MCP：`get_own_clip_selection`
- 幂等：`none`

读取当前登录用户自己的选片清单

## delete_own_clip_selection

DELETE /api/v1/self/clip-selections/{selection_id}

- 权限：`authenticated`
- MCP：`delete_own_clip_selection`
- 幂等：`revision_cas`

按 revision 乐观锁删除当前登录用户自己的选片清单

## list_runs

GET /api/v1/runs

- 权限：`admin`
- MCP：`list_runs`
- 幂等：`none`

分页列出工作流运行记录

## submit_run

POST /api/v1/runs

- 权限：`admin`
- MCP：`submit_run`
- 幂等：`client_id`

提交工作流运行并在同一事务内完成积分预扣

## get_run

GET /api/v1/runs/{run_id}

- 权限：`admin`
- MCP：`get_run`
- 幂等：`none`

查询运行状态、步骤快照与结算详情

## cancel_run

POST /api/v1/runs/{run_id}/cancel

- 权限：`admin`
- MCP：`cancel_run`
- 幂等：`none`

请求取消运行或直接取消排队/挂起任务并退回全额预扣积分

## resolve_run_review

POST /api/v1/runs/{run_id}/review

- 权限：`admin`
- MCP：`resolve_run_review`
- 幂等：`none`

裁决处于 waiting 人工审核状态的运行（通过续跑或驳回取消）

## plan_run_rerun

POST /api/v1/runs/{run_id}/rerun/plan

- 权限：`admin`
- MCP：`plan_run_rerun`
- 幂等：`none`

纯函数规划局部重跑（标注复用与计费步骤，不写库不调用能力）

## preview_run_rerun_compat

POST /api/v1/runs/{run_id}/rerun/preview

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

前端局部重跑预览兼容入口

## execute_run_rerun

POST /api/v1/runs/{run_id}/rerun

- 权限：`admin`
- MCP：`execute_run_rerun`
- 幂等：`client_id`

提交局部重跑任务（复用已完成上游输出且不再计费）

## list_run_events

GET /api/v1/runs/{run_id}/events

- 权限：`admin`
- MCP：`list_run_events`
- 幂等：`none`

读取有序运行事件序列

## read_run_media_admin

GET /api/v1/runs/{run_id}/media/{filename}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取管理端运行输出媒体文件

## read_run_media_legacy_admin

GET /api/workflows/runs/{run_id}/media/{filename}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

兼容读取历史运行输出媒体文件

## read_run_output_media_admin

GET /api/v1/runs/{run_id}/output-media

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

按输出坐标读取管理端运行媒体

## list_run_subscriptions

GET /api/v1/run-subscriptions

- 权限：`admin`
- MCP：`list_run_subscriptions`
- 幂等：`none`

列出当前管理员创建的运行状态唤醒订阅

## create_run_subscription

POST /api/v1/run-subscriptions

- 权限：`admin`
- MCP：`create_run_subscription`
- 幂等：`client_id`

创建幂等运行状态唤醒订阅（同事务补查现状并写 outbox）

## cancel_run_subscription

DELETE /api/v1/run-subscriptions/{subscription_id}

- 权限：`admin`
- MCP：`cancel_run_subscription`
- 幂等：`revision_cas`

取消运行唤醒订阅并同步取消待派发 outbox

## list_own_runs

GET /api/v1/self/runs

- 权限：`authenticated`
- MCP：`list_own_runs`
- 幂等：`none`

分页列出当前登录用户自己的运行记录

## submit_own_run

POST /api/v1/self/runs

- 权限：`authenticated`
- MCP：`submit_own_run`
- 幂等：`client_id`

用户门户提交工作流运行（单事务校验并发上限与积分预扣）

## get_own_run

GET /api/v1/self/runs/{run_id}

- 权限：`authenticated`
- MCP：`get_own_run`
- 幂等：`none`

查询当前登录用户自己的运行详情

## cancel_own_run

POST /api/v1/self/runs/{run_id}/cancel

- 权限：`authenticated`
- MCP：`cancel_own_run`
- 幂等：`none`

取消当前登录用户自己的运行任务

## resolve_own_run_review

POST /api/v1/self/runs/{run_id}/review

- 权限：`authenticated`
- MCP：`resolve_own_run_review`
- 幂等：`none`

裁决当前用户自己的 waiting 人工审核节点

## list_own_run_events

GET /api/v1/self/runs/{run_id}/events

- 权限：`authenticated`
- MCP：`list_own_run_events`
- 幂等：`none`

读取当前登录用户自己的运行事件序列

## read_own_run_media

GET /api/v1/self/runs/{run_id}/media/{filename}

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

读取当前用户自己的运行输出媒体文件

## read_own_run_output_media

GET /api/v1/self/runs/{run_id}/output-media

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

按输出坐标读取当前用户自己的运行媒体

## list_own_run_subscriptions

GET /api/v1/self/run-subscriptions

- 权限：`authenticated`
- MCP：`list_own_run_subscriptions`
- 幂等：`none`

列出当前用户的运行状态唤醒订阅

## create_own_run_subscription

POST /api/v1/self/run-subscriptions

- 权限：`authenticated`
- MCP：`create_own_run_subscription`
- 幂等：`client_id`

为用户自己的运行创建幂等状态唤醒订阅

## cancel_own_run_subscription

DELETE /api/v1/self/run-subscriptions/{subscription_id}

- 权限：`authenticated`
- MCP：`cancel_own_run_subscription`
- 幂等：`revision_cas`

取消当前用户自己的运行唤醒订阅

## download_own_code_package_export

GET /api/v1/self/packages/{package_id}/runs/{package_run_id}/export

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

下载本人场景包运行的受控剪辑包

## list_code_packages

GET /api/v1/code-packages

- 权限：`admin`
- MCP：`list_code_packages`
- 幂等：`none`

列出已加载的磁盘代码场景包与配置覆盖

## list_admin_packages_compat

GET /api/v1/packages

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

前端管理面读取已加载代码场景包列表（兼容 /api/v1/packages 读入口）

## update_code_package_config

PATCH /api/v1/code-packages/{package_id}

- 权限：`admin`
- MCP：`update_code_package_config`
- 幂等：`revision_cas`

按 revision 乐观锁更新代码场景包配置覆盖

## reload_code_package

POST /api/v1/code-packages/{package_id}/reload

- 权限：`admin`
- MCP：`reload_code_package`
- 幂等：`none`

重新扫描并校验磁盘代码场景包入口

## start_code_package_run

POST /api/v1/code-packages/{package_id}/runs

- 权限：`admin`
- MCP：`start_code_package_run`
- 幂等：`client_id`

管理端启动代码场景包运行（受限 Bun Worker 隔离执行，不扣积分）

## list_code_package_runs

GET /api/v1/code-packages/{package_id}/runs

- 权限：`admin`
- MCP：`list_code_package_runs`
- 幂等：`none`

分页列出管理端代码场景包运行记录

## get_code_package_run

GET /api/v1/code-packages/{package_id}/runs/{package_run_id}

- 权限：`admin`
- MCP：`get_code_package_run`
- 幂等：`none`

读取管理端代码场景包运行详情

## list_code_package_admin_runs

GET /api/v1/code-packages/{package_id}/admin-runs

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

分页列出管理端场景包自注册运行视图（由场景包投影钩子或宿主通用兜底生成）

## get_code_package_admin_run

GET /api/v1/code-packages/{package_id}/admin-runs/{package_run_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取管理端场景包自注册运行详情与关联底层子场景运行

## get_code_package_admin_ui_asset

GET /api/v1/code-packages/{package_id}/admin-ui/{asset_path:path}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取场景包自注册的独立管理端 UI 静态资源

## cancel_code_package_run

POST /api/v1/code-packages/{package_id}/runs/{package_run_id}/cancel

- 权限：`admin`
- MCP：`cancel_code_package_run`
- 幂等：`none`

取消运行中的代码场景包任务并退回未结算预扣积分

## run_code_package_task_hook

POST /api/v1/code-packages/{package_id}/tasks/{hook}

- 权限：`admin`
- MCP：`run_code_package_task_hook`
- 幂等：`none`

触发代码场景包周期/审阅任务钩子（start/pause/tick/dispose）

## retired_create_config_package

POST /api/v1/packages

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

已下线配置型包写入入口（固定返回 410 CONFIG_PACKAGE_RETIRED）

## retired_patch_config_package

PATCH /api/v1/packages/{package_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

已下线配置型包编辑入口（固定返回 410 CONFIG_PACKAGE_RETIRED）

## retired_publish_config_package

POST /api/v1/packages/{package_id}/publish

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

已下线配置型包发布入口（固定返回 410 CONFIG_PACKAGE_RETIRED）

## list_legacy_archive

GET /api/v1/legacy-archive

- 权限：`admin`
- MCP：`list_legacy_archive`
- 幂等：`none`

只读分页查询历史退役配置包与兼容运行归档

## get_legacy_archive_item

GET /api/v1/legacy-archive/{kind}/{archive_id}

- 权限：`admin`
- MCP：`get_legacy_archive_item`
- 幂等：`none`

只读读取单条历史归档快照

## list_own_packages

GET /api/v1/self/packages

- 权限：`authenticated`
- MCP：`list_own_packages`
- 幂等：`none`

列出当前用户已获授权且启用的代码场景包

## start_own_package_run

POST /api/v1/self/packages/{package_id}/runs

- 权限：`authenticated`
- MCP：`start_own_package_run`
- 幂等：`client_id`

用户门户启动授权代码场景包运行（单事务积分预扣与只退不补结算）

## list_own_package_runs

GET /api/v1/self/packages/{package_id}/runs

- 权限：`authenticated`
- MCP：`list_own_package_runs`
- 幂等：`none`

分页列出当前用户在指定代码场景包的运行记录

## get_own_package_run

GET /api/v1/self/packages/{package_id}/runs/{package_run_id}

- 权限：`authenticated`
- MCP：`get_own_package_run`
- 幂等：`none`

读取当前用户自己的代码场景包运行详情

## cancel_own_package_run

POST /api/v1/self/packages/{package_id}/runs/{package_run_id}/cancel

- 权限：`authenticated`
- MCP：`cancel_own_package_run`
- 幂等：`none`

取消当前用户运行中的代码场景包任务并退回未结算预扣积分

## read_own_package_store

GET /api/v1/self/packages/{package_id}/store/{kv_key}

- 权限：`authenticated`
- MCP：`read_own_package_store`
- 幂等：`none`

只读读取授权代码场景包写入的工程状态键

## list_own_legacy_archive

GET /api/v1/self/legacy-archive

- 权限：`authenticated`
- MCP：`list_own_legacy_archive`
- 幂等：`none`

只读分页查询属于当前用户自己的历史归档记录

## get_own_legacy_archive_item

GET /api/v1/self/legacy-archive/{kind}/{archive_id}

- 权限：`authenticated`
- MCP：`get_own_legacy_archive_item`
- 幂等：`none`

只读读取属于当前用户自己的历史归档详情

## list_own_package_runs_all

GET /api/v1/self/package-runs

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户列出当前账号跨服务运行记录

## get_own_package_run_compat

GET /api/v1/self/package-runs/{package_run_id}

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户按运行 ID 读取运行详情

## get_own_package_run_inputs_compat

GET /api/v1/self/package-runs/{package_run_id}/inputs

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户读取场景包运行的原始输入快照

## get_own_package_run_outputs_compat

GET /api/v1/self/package-runs/{package_run_id}/outputs

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户读取场景包运行的产出媒体列表

## get_own_package_detail_compat

GET /api/v1/self/packages/{package_id}

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户读取单个已授权代码场景包表单详情

## read_own_package_state_compat

GET /api/v1/self/packages/{package_id}/state

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户读取场景包工程状态（可选 key）

## prepare_own_package_compat

POST /api/v1/self/packages/{package_id}/prepare

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

用户门户只读预检场景包积分上限

## list_system_feedback

GET /api/v1/system-feedback

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

管理员分页查看全部系统反馈

## submit_admin_system_feedback

POST /api/v1/system-feedback

- 权限：`admin`
- MCP：`-`
- 幂等：`client_id`

管理员提交系统反馈

## get_system_feedback

GET /api/v1/system-feedback/{feedback_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

管理员读取系统反馈详情

## handle_system_feedback

PATCH /api/v1/system-feedback/{feedback_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

管理员按 revision 乐观锁回复与更新系统反馈状态

## list_own_system_feedback

GET /api/v1/self/system-feedback

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

当前用户分页查看自己提交的系统反馈

## submit_own_system_feedback

POST /api/v1/self/system-feedback

- 权限：`authenticated`
- MCP：`-`
- 幂等：`client_id`

当前用户提交系统反馈

## get_own_system_feedback

GET /api/v1/self/system-feedback/{feedback_id}

- 权限：`authenticated`
- MCP：`-`
- 幂等：`none`

当前用户读取自己提交的系统反馈详情

## list_run_critiques

GET /api/v1/runs/{run_id}/critiques

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取指定运行的质检意见列表

## create_run_critique

POST /api/v1/runs/{run_id}/critiques

- 权限：`admin`
- MCP：`-`
- 幂等：`client_id`

为运行创建质检意见

## get_run_critique

GET /api/v1/quality/critiques/{critique_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`none`

读取单条质检意见

## update_run_critique

PATCH /api/v1/quality/critiques/{critique_id}

- 权限：`admin`
- MCP：`-`
- 幂等：`revision_cas`

按 revision 更新质检意见状态

## compat_get_workbench

GET /api/v1/compat/workbench

- 权限：`admin`
- MCP：`get_workbench`
- 幂等：`none`

读取工作台入口（兼容旧 MCP 契约；提交前确认 contractVersion 与 worker.ready）

## compat_prepare_own_scene

POST /api/v1/compat/self/prepare-scene

- 权限：`authenticated`
- MCP：`prepare_own_scene`
- 幂等：`none`

校验当前发布版场景并装载快照（兼容旧 MCP 契约的预检）

## compat_submit_scene

POST /api/v1/compat/scenes/submit

- 权限：`admin`
- MCP：`submit_scene`
- 幂等：`client_id`

按发布快照提交场景运行（兼容旧 MCP 契约；管理员路径，不强制用户并发上限）

## compat_submit_own_scene

POST /api/v1/compat/self/scenes/submit

- 权限：`authenticated`
- MCP：`submit_own_scene`
- 幂等：`client_id`

按发布快照提交用户场景运行（兼容旧 MCP 契约；复用 submit_own_run 的预扣与幂等）

## compat_wait_run

GET /api/v1/compat/runs/wait

- 权限：`admin`
- MCP：`wait_run`
- 幂等：`none`

等待运行离开活动状态后返回摘要（兼容旧 MCP 契约；服务端轮询实现）

## compat_get_run_outputs

GET /api/v1/compat/runs/outputs

- 权限：`admin`
- MCP：`get_run_outputs`
- 幂等：`none`

读取运行输出投影（兼容旧 MCP 契约）

## compat_get_step_result

GET /api/v1/compat/runs/step-result

- 权限：`admin`
- MCP：`get_step_result`
- 幂等：`none`

读取单个步骤的结果投影（兼容旧 MCP 契约）

## compat_land_run_media

POST /api/v1/compat/runs/media-landing

- 权限：`admin`
- MCP：`land_run_media`
- 幂等：`none`

将运行输出媒体保存到 local-export 根目录（兼容旧 MCP 契约；原子写入+路径逃逸防护）
