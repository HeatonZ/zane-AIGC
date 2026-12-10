# 私有 PostgreSQL 身份模块（未接入默认入口）

只接受同一私有实例自己签发的会话。导入模块不会读取 DSN、启动服务或连接数据库；现役 Node/SQLite、账号、Bun、源码启动器和全部供应商均不受影响。它不是公开认证网关，也不是完整工作台。

**四个接口。** `create_private_auth_app(PostgresAuthority(connect_login), IngressPolicy(canonical_origin))` 返回 WSGI callable。受信宿主必须为它提供独立的私有入口、真实 TLS（仅隔离的数字环回 HTTP 除外）及真实 TCP 对端；Host/Origin 检查不是 TLS 或来访者身份的证明。实例要长期复用，限速按实例计，多进程仍需统一限流。Bun 不接收数据库配置或浏览器凭据。

| 方法 | 路径 | 行为 |
|---|---|---|
| GET | `/api/auth/status` | 报初始化和入口能力，不返回身份；无在线初始化、注册或 CDK。 |
| POST | `/api/auth/login` | 受信同源、JSON 用户名/密码，成功设置仅本候选使用的 HttpOnly / SameSite=Strict 会话 cookie，HTTPS 再加 Secure。 |
| GET | `/api/v1/self/account` | 返回当前账号公开投影。真正的 Bearer 优先，无效值不回退；可选 actor 只做一致性检查。 |
| POST | `/api/v1/self/logout` | 撤销本次会话，不认旧工作台的 cookie；返回 `{"loggedOut":true}`。 |

**独立预置。** 预备已锁定的纯 Python Psycopg 3.3.10、PG19/libpq 和独立的全新私有库。离线受信操作方通过 `python_auth.provision.provision_private` 传入新连接工厂、独立登录/业务角色名、合成或新实例自己的初始管理员；不要从命令行、日志或前端传口令。此函数拒绝非专用库/角色及额外权限，在一个事务内建表、收回 PUBLIC、精确授权并登记首位管理员。登录角色不能更改账号；业务角色仅可调用核验函数，不读身份表或会话摘要。源实例的库/角色与旧系统严格分开；没有用户迁移、跨库会话桥或公开恢复功能。口令为单独加盐的固定参数 scrypt，24 小时会话只存摘要。与旧站刻意使用不同 cookie 名，测试浏览器必须用单独 profile：端口不隔离 cookie。

**给后续业务写方。** `request_evidence(environ)` 只派生本次凭据的证据；不接受外部摘要或角色。按约定先拿业务资源锁，再在调用方自己的 PG READ COMMITTED 写事务调用 `require_admin_in_tx(cursor, evidence)`。它先锁账号再锁凭证，等锁后按真实数据库时钟判断有效性，成功仅返回管理员 ID/角色；拒绝不给业务方账号资料。校验应紧邻写入，行锁保持至外层提交。显式撤权与写入有明确先后；凭据自然过期的判断点是核验时刻，不能声称时间在提交前停止。不要在持身份锁时再去取业务资源锁，也不要把条件变成来自另一条连接的“授权布尔值”。

**验证范围。** 默认 `python -B -m unittest discover -s scripts -p test_python_private_auth.py`：6/6，通过真实 `-O` / `-OO` 解释器确认手工验收器在接触驱动或工厂前拒绝。手工 `python_auth.fixtures.postgres_contract.run_contract(connect_owner, connect_login, connect_guard)` 只接受新空、随机回环端口的 `zane_auth_test_*` PG19 库和三个独立非超管/无成员权限角色。在 Windows CPython 3.13.12 + Psycopg 3.3.10 + PG19.0 已通过 25 项 HTTP/PG 合同；外部专用夹具另证既有反向角色成员资格在任何 DDL 前被拒，合计 25+1。真实回环套接字登录、恢复和退出、权限正反、撤权/写入真实争锁及等锁中过期均通过，随机实例/端口/临时驱动已回收。恢复指重建 authority 对象仍能读取已有会话，不是整个进程重启、真实浏览器登录、源码入口集成或生产上线。
