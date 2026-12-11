# 用户入口部署与本轮安全边界

## 本轮范围

按当前确认只做三项：**只公开用户入口及必要API、登录限流、错误脱敏**。未增加任务/费用额度、上传配额/内容校验或Agent执行隔离。初始代码验收未改生产配置；随后按用户明确要求完成本机正式启用，详见文末启用记录。公网域名、穿透及HTTPS代理尚未配置。

用户入口不是“隐藏管理员按钮”：服务端先检查明确的路径/方法白名单，再执行现有身份、本人归属与场景授权。初始化、管理页面/API、旧管理接口和管理员/应急凭证在该入口不可用。

两个监听入口属于同一Node进程，复用同一AccessService、工作台服务、状态机和SQLite；没有新增场景库、个人/共享工作区或AI旁路任务数据库。共用前端构建，管理组件代码可能仍包含在JS产物中，但不能获得管理页面/API访问权限；不是物理拆分的前端发布包。

## 可选配置：默认不启用

在正式部署配置中**明确确认**如下设置，之后按现有升级流程发布；2026-10-06已在本机 `.env.production.local` 启用这些配置（默认行为仍为不启用）：

```dotenv
API_HOST=127.0.0.1
API_PORT=8799
ZANE_PUBLIC_USER_HOST=127.0.0.1
ZANE_PUBLIC_USER_PORT=8800

ZANE_LOGIN_WINDOW_SECONDS=900
ZANE_LOGIN_ACCOUNT_ATTEMPTS=8
ZANE_LOGIN_SOURCE_ATTEMPTS=30
ZANE_LOGIN_MAX_CONCURRENT=4
```

- `ZANE_PUBLIC_USER_PORT` 留空时原单入口行为保留。开启时管理 `API_HOST` 默认为回环；要在保留用户入口的同时把管理入口绑定到非回环（局域网）地址，必须显式设置 `ZANE_ALLOW_LAN_INGRESS=true`，否则启动直接失败。用户端口不得与非零管理端口相同；端口0仅供隔离测试。
- `ZANE_ALLOW_LAN_INGRESS` 只放行监听绑定，不放宽路径/方法白名单、角色校验或“首个管理员只能在服务器本机初始化”（`LOCAL_SETUP_REQUIRED` 与开关无关）。绑定到非回环的管理入口仍服务完整管理面，也仍接受管理员会话与 `ZANE_ADMIN_TOKEN`，因此必须用防火墙把它限制到预期网段，不要直接暴露到公网。
- 只让用户入口在局域网可达时不需要该开关：把 `ZANE_PUBLIC_USER_HOST` 设为 `0.0.0.0` 即可，管理端口继续只监听回环。
- 同机代理/穿透只回源到用户端口8800；管理端口8799仅走本机/私有入口，不能另外建立公网转发。跨机代理如何访问回源属于实际网络配置；本机确需局域网直连管理端时必须显式开启上述开关并自行限制来源。
- 首个管理员仍由私有入口按现有流程建立，再创建普通用户并分配已发布场景。未初始化的用户入口只显示“联系管理员”，不提供创建管理员表单。
- 管理员仍在私有入口使用管理UI/HTTP/MCP。公网入口拒绝管理员会话、管理员API token和应急token，即便请求的是 `/api/v1/self/account`；不会因共享cookie或伪造请求头变成管理入口。
- 公私入口建议使用不同主机名，避免同一主机名不同端口的cookie互相影响；cookie不按端口隔离。前端仍按身份隔离防丢outbox。

### 用户客户端与AI接入

浏览器访问用户入口 `/app`；根路径重定向到 `/app`。用户端保留登录、已授权场景、本人草稿/任务/素材、账户和本人AI接入等现有能力。输入框失焦后，表单会通过本人草稿服务自动保存；切换页面、提交任务或离开表单时会先保存待写入内容。自动保存只写入服务端，不把表单业务内容放进浏览器本地存储。

普通用户MCP客户端将 `ZANE_BASE_URL` 指向实际用户入口，凭证仍从本人账户服务创建，使用现有stdio命令，不开放新的任意HTTP/SQL/文件代理。`get_workbench` 返回：

- `security.contractVersion = "1.0.0"`
- `security.entryMode = "user-only"`
- `security.administratorCredentials = "rejected"`
- `security.loginRateLimit`：实际窗口、账户/来源次数、密码校验并行上限及进程内计数说明。

HTTP和stdio的OpenAPI/guide资源按入口收敛到用户可用路径。stdio工具注册仍保持现有兼容目录，调用管理工具会得到明确拒绝，不是获得管理权限。

`/api/auth/status` 新增 `entryMode`、`setupAllowed` 和 `security`；未初始化的用户入口 `nextAction` 为 `contact_admin`。用户端口没有单独发布MCP重启代次文件，本轮不承诺用户地址自动热更新目录；升级后用户MCP客户端应在空闲状态手动重载。私有入口已有自动同步机制保留。

这些是只读发现字段，不允许AI修改监听或限流配置。机器契约版本为1.5.18，配置范围/默认值与错误/副作用说明由 `x-http-security` 提供。

## 登录限流语义

- 默认900秒固定窗口，忽略账号大小写，同账号8次、服务端可信请求来源30次；**成功登录也计数**。最多4次并行密码校验。
- 限流在账户服务实施，HTTP调用同一服务；不会只在前端按钮上计数。
- 用户入口和私有入口的账号/IP窗口分开，避免公网尝试直接消耗私有管理入口的窗口；密码校验并行上限属于整个进程。
- 429错误码为 `LOGIN_RATE_LIMITED`，同时返回 `Retry-After` 秒数、`details.retryAfterSeconds` 和请求ID。客户端只显示等待信息，**不自动重试/重放**。
- 来源取Express已验证的请求IP，当前默认未信任代理头。客户端填写 `X-Forwarded-For` 无法直接绕过；同机代理背后的多个用户会共享来源桶，需按实际流量调整来源次数，不能为方便而信任任意转发头。
- 计数是有界的进程内运维状态，不是第二套业务数据库；重启会清空，不能宣称有跨重启或分布式全局限流。容量耗尽拒绝新键，不驱逐尚有效的限制。

## 错误脱敏与对账

用户入口始终脱敏；私有入口在生产模式下也脱敏。未知异常和JSON解析错误不把原始异常、请求内容或堆栈回显到客户端。可操作的4xx业务错误保留code和revision/冲突字段，同时清理消息与details中的路径、URL、凭证和密码等敏感内容。

错误保留响应 `X-Request-ID`，JSON中也返回 `requestId`；UI显示5xx请求ID，stdio MCP继续沿用现有错误包装。不会把失去回执/5xx当成确定没有写入：仍按原ID读取对账，不自动换ID、重复扣写或重放运行/发布。

本人媒体仍走原授权。归档媒体的GET/HEAD/Range复用现有 `authorizeRunMedia`，场景撤权后拒绝媒体读取；本人历史任务的业务元数据仍按已有规则读取。没有改变历史工作流或自动替换已发布场景。

## 上线配置尚需核验（本轮未改）

1. **TLS终止反向代理**：已处理（2026-10-08）。新增 `ZANE_TRUST_PROXY`（可信代理范围）与 `ZANE_PUBLIC_ORIGIN`（精确公网来源，逗号分隔多域名），并由 `server/security/requestOrigin.ts` 统一来源校验：命中配置来源或与重建的 protocol+Host 同源才放行，缺省 Origin 保持放行；未在白名单内的来源仍然 403。`trust proxy` 只信任同机代理，客户端自报 `X-Forwarded-Proto` 不能伪造协议、来源或限流身份；HTTPS 下发 Secure Cookie。**仍需在实际 TLS 入口上确认 `ZANE_PUBLIC_ORIGIN` 与真实域名一致**——填错或不填仍然会 403。不要移除 Origin 校验或改成 `ZANE_TRUST_PROXY=true`。
2. 防火墙、隧道和反向代理必须实际只公开用户端口。不要另行暴露ComfyUI、外部模型服务、开发服务器、数据目录或备份。
3. 额度、队列容量、上传总配额/媒体校验、远程抓取与Agent工具权限隔离按当前决定暂不调整。这不是完整公网安全认证，仍有有效用户滥用/资源与执行边界风险。
4. 正式升级仍先核验进程身份、空闲/待审核状态和备份，使用现有安全升级流程；外部服务与 ComfyUI 不随工作台升级重启。新增入口需要用户/运维明确配置后生效。

## 隔离验收

- `server/security/loginLimiter.test.ts`：窗口、大小写、来源、作用域、并行校验、有界计数、配置与错误脱敏。
- `server/security/publicEntry.test.ts`：路径/方法白名单、setup/管理员/应急拒绝、HTTP限流与恢复、异常脱敏、真实stdio MCP从私有建号授权到用户发现/草稿分页/执行/同ID对账/旧revision/素材与HEAD/Range隔离，新增security字段经过MCP到同一服务。
- `src/lib/userAccess.test.ts`：客户端请求ID/等待秒数且不自动重放，未初始化用户界面不提供管理员创建或管理切换。
- `npm run test:public:smoke`：构建后的真实后台双监听、静态页面、管理员路径阻断、登录窗口恢复、错误脱敏、两个监听正常关闭，临时项目/数据/端口，不调用外部生成。
- 完整 `npm run check` 在隔离源码副本执行，含AI文档漂移检查；不覆盖正式dist或修改生产数据。实际结果由交付说明记录，不能仅凭测试清单宣称全部通过。

### 本轮验收结果（2026-10-06）

完整 `npm run check` 在临时源码副本通过，单元/集成测试 **527项通过、0失败**；构建、AI文档漂移检查及全部烟测（含新增双入口烟测）通过。真实stdio MCP验证了新增入口/限流发现字段和同一服务的草稿/运行/媒体权限闭环。双监听通过当前进程身份核验、空闲检查和已有本机控制通道正常关闭；测试没有调用真实模型、切换正式服务或重启Hermes/ComfyUI。

这确认本轮三项代码改造与隔离验收完成，不代表已配置/启用生产用户端口、完成HTTPS代理验收或完成所有公网安全加固。

## 本机正式启用记录（2026-10-06）

用户明确要求启用后，使用现有安全升级流程完成部署，operationId / releaseId：`b11ba91a-e038-49a7-90b2-429849159bd8`。

- 配置文件：`.env.production.local`；管理入口仅监听 `127.0.0.1:8799`，用户入口仅监听 `127.0.0.1:8800`，同一个正式Node进程与 `data/production` 权威数据目录。
- 登录限流配置：900秒窗口、账号8次、来源30次、最多4次并行密码校验；用户入口始终错误脱敏，正式私有入口也脱敏。
- 切换前重新核验真实进程及空闲状态；升级快照完整 `npm run check` 通过（527项测试通过、0失败，含AI文档漂移与双入口烟测），随后正常备份/关闭/切换/激活，升级状态为 `completed`。
- 配置原状态记录：`data/production/backups/enable-public-b11ba91a-e038-49a7-90b2-429849159bd8/manifest.json`；SQLite与业务配置备份及正常关闭回执：`data/production/backups/restart-b11ba91a-e038-49a7-90b2-429849159bd8/`。备份SQLite完整性检查为ok，正式数据库与备份的6张业务表行数一致（不是完整逐行数据比较）。
- 正式只读核验：用户 `/app` 为200、根路径302到 `/app`；`/admin`、初始化路径、健康详情与管理API返回404；未登录本人账户API返回401；auth status为 `entryMode=user-only`、`setupAllowed=false`、管理员凭据策略为拒绝。私有 `/admin` 与就绪接口正常。
- 未调用真实模型、生成媒体、创建账号、审批或续跑生产任务；Hermes Gateway和ComfyUI未重启。

**本机安全入口已启用，不等于已经公网可用。** 若使用同机代理/穿透，只回源用户端口8800，绝不公开8799。HTTPS代理的Origin / Secure cookie限制仍未处理，必须在真实TLS配置上解决并验收后才能宣称HTTPS公网登录可用；不要移除Origin校验或信任任意转发头绕过。

## 公网 HTTPS 来源校验修复（2026-10-08）

**问题**：经 Cloudflare Tunnel 访问 `https://aigc.zsfzsf.dpdns.org` 登录，返回 403 `INVALID_REQUEST_ORIGIN`（“请求来源无效”）。已在运行中的正式服务复现。

**根因**：全代码库未设置 Express `trust proxy`，代理回源为 `http://127.0.0.1:8800`，浏览器 Origin 为 `https://aigc.zsfzsf.dpdns.org`，原校验只比 `Origin` 与 `req.protocol + "://" + Host`，必然不等。

**改动**：

- 新增 `server/security/requestOrigin.ts`：统一来源校验。命中配置来源或与重建的 protocol+Host 同源才放行；缺省 Origin（服务端/AI 客户端）保持放行；其余仍 403。
- `server/config.ts`：新增 `ZANE_TRUST_PROXY` 与 `ZANE_PUBLIC_ORIGIN`，非法值启动即失败；配置公网来源但未配置可信代理时启动失败。
- `server/index.ts`：`trust proxy` 仅在显式配置时设置，默认仍不信任代理头。
- `server/api/accessRoutes.ts`、`server/services/accessService.ts`：登录、初始化与 Cookie 写操作改用统一来源校验。
- `docs/guides/public-user-deployment.md`：更新原“未处理”条目。

**本机配置**（`.env.production.local`）：`ZANE_TRUST_PROXY=loopback`、`ZANE_PUBLIC_ORIGIN=https://aigc.zsfzsf.dpdns.org`。Cloudflared 以 Windows 服务运行（`C:\Program Files (x86)\cloudflared\cloudflared.exe tunnel run --token-file C:\ProgramData\cloudflared\token`，2026.10.0），同机回源，属 loopback 可信范围。

**隔离验收**：新增 `server/security/requestOrigin.test.ts` 4 项（含真实隧道式登录闭环：https Origin + loopback Host + `X-Forwarded-Proto`，断言 200 且下发 `Secure`+`HttpOnly`+`SameSite=Strict`，非白名单来源仍 403）。隔离源码副本 `npm run check` 通过：typecheck 0 错误、单元/集成 **576 项通过 0 失败**、构建、AI 文档漂移检查及全部烟测（含双入口烟测）通过。

**发布前状态**：本节改造完成时正式 dist 尚未重建、生产进程未重启，需按现有安全升级流程发布。发布前配置备份：`F:/temp/hermes/2026-10-08/env.production.local.bak-20261008-085755`。已按下方发布记录完成发布与真实入口复验。本轮全程未调用真实模型、未生成媒体、未重启 Hermes/ComfyUI。

### 发布记录（2026-10-08）

`npm run update:prod`（`run --background`），operationId / releaseId `e8f985dc-55c1-4bf2-a258-4e0ce6096dc6`，状态 `completed`。

- 旧 PID 6360 → 新 PID 41288；`checkPassed=true`、`shutdownConfirmed`、`switched`、`servingConfirmed` 均为 true；产物哈希 `45fc50b6…b18e2cb`。
- 隔离快照 `npm run check` 通过后才切换，旧工作台在检查期间持续运行。
- 新模块已进产物：`dist-server/security/requestOrigin.js`（1717 字节，09:23 生成）。管理 8799 与用户 8800 双入口均由新进程监听。
- 真实回执：
  - 修复前（本机 8800，公网 Origin）→ `403 INVALID_REQUEST_ORIGIN`。
  - 修复后同一请求 → `401 LOGIN_FAILED`（探测账号不存在），来源校验已放行。
  - 恶意来源 `Origin: https://evil.example` → 仍 `403 INVALID_REQUEST_ORIGIN`，未被信任代理放开。
  - 私有入口同源回退 `Origin: http://127.0.0.1:8799` → 正常进入登录校验。
  - 经 Cloudflare Tunnel 的公网域名 `https://aigc.zsfzsf.dpdns.org/app` 返回 200；带同源 Origin 登录返回 401 而非 403。
- 未调用真实模型、未生成媒体、未重启 Hermes Gateway/ComfyUI；登录限流只触发 1 次账号不存在的探测。
- 未验证项：成功登录后 `Set-Cookie` 的 `Secure` 属性需用真实账号在浏览器确认（本次仅用不存在账号探测，未取得成功会话）。

`ZANE_TRUST_PROXY=loopback` 与 Cloudflared 同机回源的拓扑一致；若日后改为跨机代理，必须同步改为对应取值并重新核验，不得直接填 `true`。
