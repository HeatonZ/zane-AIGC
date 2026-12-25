# MCP 工具面

由 bun run docs:ai 生成；不要直接编辑。这里只列服务器实际挂载的 MCP 入口与工具；全部 HTTP 操作（含 MCP 投影）见 ai-operations.md，请求/响应参数见 ai-openapi.json。

## 入口

| 入口 | 工具来源 | 当前工具数 | 说明 |
| --- | --- | --- | --- |
| `POST /mcp` | `package_mcp._base_tool_definitions` | 10 | 账号基础工具；账号只解析出唯一可用场景包时，同一路径改为直接服务该包的工具集 |
| `POST /mcp/packages/{package_id}` | 该包 `package.json` 的 `zaneScenePackage.mcp.actions[].toolName` | 按包动态 | 场景包工具；包在运行时安装，用 `list_packages` 或 `zane://packages` 读取当前账号的包与工具名 |
| `POST /mcp/admin/drama-episodes` | `operator_episode.TOOLS` | 5 | 运营分集工具；要求 admin 角色与分集操作凭据 |

## `POST /mcp` 基础工具（10）

| 工具 | 读/写 | 说明 |
| --- | --- | --- |
| `get_current_user` | read | 查询当前凭证对应的账号身份与已授权的场景包 ID 列表。 |
| `list_packages` | read | 列出当前账号可用且已启用 MCP 的场景包，以及各自的专属接入路径 /mcp/packages/{package_id} 与工具列表。 |
| `get_run_status` | read | 按 packageRunId 查询当前账号的单次场景包运行状态、媒体产出链接与积分结算。 |
| `wait_run` | read | 有限等待异步场景包运行结束（默认 20 秒、最多 30 秒）；返回 timedOut=true 仅代表本次等待窗口耗尽，不是任务失败。 |
| `cancel_run` | write | 按 packageRunId 取消当前账号运行中的场景包任务并退回未结算预扣积分。 |
| `view_run_image` | read | 按 packageRunId 查看本人运行生成的图片产物，返回标准 MCP image 多模态内容块（单张上限 4 MiB）。 |
| `get_account_credits` | read | 查询当前账号的可用积分余额与未结算预扣额度。 |
| `view_asset_image` | read | 按 assetId 与 version 直接查看本人名下图片资产（定妆图、分镜图、联系表等），返回标准 MCP image 内容块（单张上限 4 MiB）。 |
| `upload_media` | write | 上传参考图片/音频/视频供场景包参数使用（Base64 解码上限 8 MiB），返回 previewUrl 与素材引用。 |
| `list_my_assets` | read | 分页查询当前账号已上传的参考素材列表。 |

## `POST /mcp/admin/drama-episodes` 运营工具（5）

要求 admin 角色，并携带该管理入口的分集操作凭据；普通管理员凭证不可用。

| 工具 | 说明 |
| --- | --- |
| `admin_act_on_owner_episode` | 操作既有用户分集；重拍可带本段提示及已登记素材、不自动选新片；合片可设自动字幕；同请求不重复执行 |
| `admin_create_owner_drama` | 为指定既有普通用户新建剧或分集，不覆盖历史、不生成素材、同请求不重复执行 |
| `admin_get_owner_drama_series` | 读取指定既有归属者的单一剧集识别与当前修订 |
| `admin_get_owner_episode` | 按归属者和分集定位标记查看段落及已完成版本 |
| `admin_list_owner_episodes` | 按一个既有归属者列出短剧分集，不读取卡密 |

## `POST /mcp/packages/{package_id}` 场景包工具（按包动态）

场景包在运行时安装，工具清单由包内 `package.json` 的 `zaneScenePackage.mcp.actions[].toolName` 决定，因此这里不固定列出。接入时先用 `list_packages` 工具或 `zane://packages` 资源读取当前账号可用的包、`/mcp/packages/{package_id}` 路径与工具名；改名或新增动作以已安装包为准。
