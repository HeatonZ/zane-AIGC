# 计划：Python 私有 Qwen 设置 PATCH

仅在受控源码试点新增一条私有 `PATCH /api/v1/settings/qwen-tts` 的 WSGI 路由。现行 Node/SQLite 仍是唯一线上写入者；本工作不接通默认入口、公开路由、MCP、模型检查或供应商。

- **入站合同。** 对照真实旧 Node 的良构 JSON 样本：凭据/管理员先于 query/业务参数；Cookie 写入需要同源校验；公开请求不提供此功能。严格全量对象，要求预期 revision、enabled、三条绝对路径，拒绝未知/派生字段。沿用 JS 空白与 UTF‑16 长度、默认 device/timeout；PostgreSQL JSONB 无法表示的 NUL/孤立代理码，在连接前明确拒绝，合法补充平面字符不改变。限制请求体；对畸形 JSON、过大请求和媒体类型另作实测，不将其错误优先级算入已验证合同。
- **授权与事务。** 入站受信宿主从原请求凭据派生证据，不信任客户端提供的角色/摘要。预授权短事务结束后才申请业务锁。真实同一 PostgreSQL 写事务固定取得 Qwen 逻辑锁、已存在的目标行锁，然后由身份模块在同一游标上按账户→凭证的顺序加共享锁并检查有效性。待锁后重新校验时间、角色、账户状态、撤销和身份版本；仅取得受信 Principal 后才能比较 revision 和写入。撤销方不反向申请 Qwen 锁。缺少身份/写仓储依赖则禁用写入，不能降级为常真函数、用户头或跨库猜测。
- **响应。** 复用经确认的八字段保存结果投影原始十一字段（含 revision/configured）；保留 no-store、按请求匹配的 X-Request-ID、JSON/ETag 与已验证错误码。陈旧 revision 409，未知提交结果不自动重发，只提示重新读取。禁止在此路由调用 /check、修改其他数据或运行模型。
- **验收与退路。** 新增聚焦输入/输出与拒绝零写回归，并用有界真实回环和隔离 PostgreSQL 验证账户撤销与写入的锁胜负、成功和冲突原值。身份 A 与写仓储 #42 未合入前只做纯契约与假数据验证；正式集成必须基于其真实来源，核验同一连接与实际锁。最初计划提交不切换现场；关掉试点即可退出。

## 与旧入口有意不同的边界

- 只允许显式配置的数值回环 origin 和端口。Host 必须与配置相符；不信任代理转发的身份或主机。私有 Cookie 的写入必须有精确同源的 Origin；跨站浏览器信号一律拒绝。脚本携带 Bearer 可不发 Origin。私有会话不是旧 Node Cookie，也不接受客户端自报角色。
- 先核验身份，再读业务请求体。良构请求按原规则检查 query 与设置。传输层只接收 UTF-8 JSON，最多 32 KiB，不解压；受控拒绝错误有独立状态码，不宣称与全局 Express 对畸形 JSON 的先后次序相同。成功为未包装的十一字段响应；拒绝、冲突及结果不明时均 `no-store`。未知结果须人工重读，不自动重发。
- 编辑单个字段也须提交完整可编辑 DTO 及当前 revision。例如从 `device=cpu:test,timeoutSeconds=18` 改 timeout 为 21：完整提交保留 `cpu:test`，成功且刷新后 revision 只应加一。省略 device/timeout 会用默认值，不是局部合并接口。

## 受控宿主的源码接口

- `create_private_patch(write_connect, trusted_origin=origin)`：不自行启动监听。每份原始凭据做短事务预检，释放后再等设置锁；第二次身份核验必须在执行设置 CAS 的同一事务、同一游标上。身份模块给出的 actor 用作一致性约束，客户端的期望 actor 只能拒绝、不能授予身份。
- `create_private_read(read_connect, trusted_origin=origin)`：同一私有 GET/HEAD 协议复用原投影、ETag、条件请求与 SQL。在同一游标先锁住管理员会话再 SELECT 设置，直到取完数据才结束事务。身份内部需要行共享锁，故使用 READ COMMITTED 而非 PostgreSQL READ ONLY；读角色必须没有任何业务写权限。
- 两个受限角色都只可在身份 schema 上调用 `pin_admin`，不可读写账户或会话表。只有写角色可在目标设置范围更新/插入；不得使用 DBA、默认环境连接或其它项目的数据。两个构造器都不注册到默认启动器。
