# 管理员素材库

素材库沿用现有 AssetService 与权威 PostgreSQL 的 assets 文档；媒体复制到项目 .zane/assets/blobs，以 SHA-256 去重。没有浏览器业务数据库，也没有 AI 专用旁路库。历史素材无需自动迁移。

## 管理入口

管理员后台 → 素材库。普通用户的媒体输入只上传本次任务所需文件；本人素材目录仍由服务端按登录身份开放给 AI 与 HTTP 调用。

- 上传图片、视频、音频（非空、最多 250MB），或在完成的运行输出中“存入素材库”。导入和检索不触发生成。
- 分类：角色、场景、道具、音色、普通素材；角色/场景/道具仅图片，音色仅音频。
- 用名称、说明、分组、标签组织素材。说明适合记录具体内容、用途及限制，便于 AI 选材，但不代替执行或版权授权。
- 检索覆盖名称/说明/分组/标签；类型和分类筛选，分组/标签精确筛选；列表按更新时间从新到旧分页。
- 详情可编辑元数据、上传新版本、分页查看旧版本、复制 AI 固定版本引用，以及归档/取消归档。
- 归档不删除文件或历史版本。既有任务不会自动改用最新版。

## 客户端媒体输入

- 新客户端不开放素材库：图片、视频或音频输入只提供上传与已上传文件的预览、排序、移除，没有“从我的素材库选择”入口，也没有素材库页面。
- 上传返回固定 `assetId` + `assetVersion`，直接作为本次任务输入；多项输入按上传顺序排列。
- 服务端仍按已验证身份维护本人素材目录（`GET /api/v1/self/assets`、`GET /api/v1/self/assets/{assetId}`），供 AI 的 `list_own_assets` 与后续客户端版本使用；服务端从已验证身份取得 owner，不接受客户端传入的 userId。
- 普通用户不能浏览其他人的素材；AI 可以通过本人凭证创建素材、上传新版本和读回本人目录。

## AI 使用

管理员凭证通过 `upload_asset` 上传，本人凭证通过 `upload_own_asset` 上传。两者都把文件直接存到已有素材库，不会触发生成。本人上传与 HTTP 共用次数和字节配额，不能指定其他所有者。

MCP 的 `tools/call` 示例（演示文本文件，实际调用前替换 ID 和文件）：

```json
{"name":"upload_own_asset","arguments":{"createId":"sample-text-01","fileName":"hello.txt","kind":"other","contentBase64":"SGVsbG8="}}
```

- 传标准 Base64，非空、解码后最多 8 MiB。不传路径、URL、`data:` 前缀或身份字段。上传图片、视频或音频时请指定 `kind` 为 `image`、`video` 或 `audio`。
- 大文件改用原始 HTTP（最多 250 MiB）：`POST /api/v1/assets/upload` 或 `POST /api/v1/self/assets/upload`，传 `?createId=...&kind=...`、编码后的 `X-File-Name` 和二进制正文。
- 新建必须携带文件与预先保存的 `createId`，没有空壳记录。续版改传 `assetId` 和当前 `revision`，不混用 `createId`。使用返回的 `reference` 固定具体版本。

### 本机文件路径（仅 AIGC 代理）

按 [MCP 运行时](mcp-runtime.md) 在文件所在机器配置本机伴侣。例如投递目录为 `D:\已完成素材`，代理可用相对路径 `分镜/镜头 01.png`，也可使用该目录内的绝对路径。以下为本人模式：

```json
{"name":"upload_own_asset_file","arguments":{"createId":"scene-01","filePath":"分镜/镜头 01.png","name":"首幅分镜","tags":["开场"]}}
```

```json
{"name":"upload_own_asset_file","arguments":{"assetId":"scene-01","revision":1,"filePath":"分镜/修订.png"}}
```

管理模式仅把工具名换成 `upload_asset_file`。仅传已完成、允许上传的 PNG、JPEG、GIF、BMP、WebP、AVIF、MP4、MOV、M4V、MKV、WebM、MP3、AAC、WAV、FLAC、M4A、Ogg 或 Opus 文件。扩展名和文件头须匹配，文件头仅作粗检，不保证可解码。禁止链接、网络路径、设备名、隐藏路径和上级目录。只发送编码后的文件名及素材参数，不发送投递目录或父路径。

成功后保留 `assetId`、`revision` 与 `reference`。续版省略类型、项目和名称时沿用当前值。若返回 `UPLOAD_OUTCOME_UNKNOWN` 或过程断开，先通过现有 `get_own_asset` 对账该 ID 的版本与摘要，不要重试或换 ID 创建。原 `upload_asset` 和 `upload_own_asset` 仍只接受内联 Base64；不得向远程工具传本机路径。

管理员操作示例：

1. list_assets 分页检索（默认 24 条，最多 100 条）；摘要明确省略版本和大参数。
2. get_asset 读取说明、revision、versionCount 及当前固定 reference。
3. list_asset_versions 分页查看历史；get_asset_version 精确读一个版本，参数只按需分段读取。
4. 给任务提供 {"assetId":"素材ID","assetVersion":2}。不要只传 assetId，也不要自动跟随 currentVersion。
5. upload_asset 返回固定 reference；续版保留原 project 与 kind。
6. update_asset 提供当前 revision，未提供的元数据保留，提供 tags 则完整替换。

服务端校验、权限复核、固定版本解析及文件归档均来自同一业务服务；没有“AI自动生成/发布”附带副作用。媒体 GET/HEAD/Range 使用同一身份权限。

## 并发与回执未知

同 ID 并发创建只有一个成功。ASSET_ALREADY_EXISTS 或 ASSET_REVISION_CONFLICT 不是幂等成功。回执丢失先用 get_asset / get_own_asset 查询原 ID（参数 `asset_id`），核对 revision、currentVersion 和相应版本的 sha256。404 也不能立即排除原请求仍在落库，不能换 ID 重试。

浏览器防丢 outbox 按登录身份隔离，只保存未确认写入的 ID、操作和基线 revision；重载后不恢复、重放或覆盖业务状态。管理页可显式读取服务端对账、核对后清除提示。失效身份在异步复制结束、元数据落库前会再次被拒绝。

分页游标绑定项目、登录身份、筛选和快照。ASSET_PAGE_CHANGED 要重读第一页；INVALID_ASSET_CURSOR 表示游标不属于本次查询。素材与版本列表、单版参数分段都不会静默截断。

## 兼容与上线

存量素材、内部归档和普通用户本人附件接口保持兼容。素材列表只返回摘要；详情可读当前固定 reference 和历史版本。

代码更新后须按项目正式升级约定核验进程身份、空闲任务和备份，再正常切换工作台及同步 MCP 编译产物。开发与隔离验收不会重启生产、外部服务或 ComfyUI。

## 执行端素材读取与 401

任务媒体输入首选真实 {"assetId":"素材ID","assetVersion":1} 固定引用。previewUrl 是需要身份校验的浏览器/HTTP 显示接口，不是执行端下载凭证。后端预检和入队复用 AssetService/PostgreSQL 的固定版本校验，提交时归档任务私有副本。`core.llm` 提示词步骤与 ComfyUI 生成步骤都消费这个固定版本来源：`core.llm` 识别内部归档对象的 path，读取字节并转换为 inline 图片附件；ComfyUI 读取同一来源的原字节并按参考图绑定顺序上传。不会只把路径文本写进提示词，也不会让两端分别取 currentVersion；不向模型提供商/ComfyUI 或外部 URL 转发工作台 token，不公开媒体、不增加临时签名旁路。

`core.llm` 继续执行现有单图及整个 inline 请求的预算，必要时压缩图片；固定素材版本和参考图顺序不变，ComfyUI 仍使用原始归档字节。图片在预算内时，两端收到的图片字节完全一致。

若固定引用通过预检，但 `core.llm` 在发出模型请求前报“图片输入缺少可读取的文件或 URL”，这是旧图片适配器未消费归档对象 path 的兼容漏点，不是提示词配置或素材上传失败。升级后同一固定引用可直接被两个基础步骤读取，不需要重新上传素材或修改提示词；续跑仍需明确授权。

管理员既有的相对 /api/v1/assets/{id}/versions/{version}/media，以及当前后台同源（同协议/端口，localhost、127.0.0.1、::1 等价）的完整地址，也解析为同一固定素材引用。跨源/代理地址不取得本机素材权限，使用固定 ID 引用；普通用户仍只接受本人附件的固定引用，路径、URL 和他人素材在原权限服务中拒绝。无效版本/类型返回 INVALID_ASSET_REFERENCE，文件丢失返回 ASSET_FILE_MISSING，预检不访问外部生成服务。

若旧运行在提示词完成后报“媒体服务返回 401”，先查询原 runId 确认真实状态，升级后显式调用 resume_run（sourceRunId=原运行、runId=预先保存的新ID）。原运行与发布快照不修改，已完成提示词步骤按断点规则复用；不会要求重传仍存在的原素材、改提示词或自动重新执行付费步骤。续跑仍是需明确授权的执行操作。

隔离验收使用临时端口、独立数据目录与测试数据库，不调用真实模型；结果需记录提交 SHA。
