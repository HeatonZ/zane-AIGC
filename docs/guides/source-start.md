# 从同一份项目源码启动私有工作台切片

两个显式启用的回环入口都由 Python 主持；Bun 只从同一份源码在内存中转换 React，不使用 `dist` 或 `dist-server`。原 `--private-source-pilot` 只提供一个 Qwen 设置读取，不支持登录；下面的新管理模式支持私有账号登录、设置读写和退出。两者都不替代现役工作台，不提供任务、MCP、Tela 或生产部署。

## 私有 Qwen 管理页

先按 [私有身份](../../python_auth/README.md) 与 [Qwen 设置](../../qwen_reader/README.md) 的数据库合同，离线创建私有账号、设置表及最小权限角色。启动器不建账号、不迁移数据、不执行 DDL 或授予权限。通过宿主的受信配置单独给 Python 提供：

| 配置 | 限定用途 |
| --- | --- |
| `ZANE_SOURCE_LOGIN_DSN` | 登录、读取当前账号与注销所需的专用身份角色 |
| `ZANE_SOURCE_QWEN_READ_DSN` | 读取设置及核实当前管理员；无设置表写权限 |
| `ZANE_SOURCE_QWEN_WRITE_DSN` | 在事务内复核身份并更新一行设置；不用数据库 owner |

三者必须是同一数值回环地址、端口、数据库的三个不同登录名。显式提供 `host`、`port`、`dbname`、`user`、`password`；不接受外部连接服务、`hostaddr`、额外连接选项、环境代理或环境 PostgreSQL 配置。使用 SCRAM-SHA-256；可指定受支持的 `sslmode`。绝不要把 DSN 放入命令行、前端或日志。显式设置 `ZANE_RELEASE_ID` 和已安装的 Bun 路径（见下节），从源码目录运行：

```powershell
& $env:ZANE_PYTHON -B scripts/start-source.py --private-source-admin
```

在浏览器打开启动回执所给 `127.0.0.1` 端口的 **`/admin`**，用离线准备好的私有账号登录。只有已启用的管理员可以读写设置。此页不会调用本地 runner。缺少身份/设置源码或角色配置时不开放监听；监听回执不证明数据库、实际角色权限或登录成功。

此管理模式的三个 PostgreSQL 19 连接分别限制每次等锁 2 秒、每条语句 5 秒、每笔事务 10 秒。限时不是整次 HTTP 请求的时限。保存遇到繁忙、冲突或回执不明确时，点“重新读取”核对，不要自动重发；退出回执未知时，刷新核对会话。

## 启动与退出

准备好锁定的前端依赖、Bun 1.3.14、项目的 Python 环境（验证版本 3.13.12）和该环境的纯 Python Psycopg 3.3.10/libpq。启动器不安装依赖。由受信主机单独提供：

- `ZANE_RELEASE_ID`：不含秘密的源码版本标识。若 Bun 不在 PATH，设置 `ZANE_SOURCE_BUN` 为其实际可执行文件。
- `ZANE_QWEN_PILOT_DSN`：仅受控的回环 PostgreSQL，明确 host、port、dbname 和只读用户；交给 Python，不给 Bun。不要使用现役数据库、把连接串写入仓库或打印在日志中。
- `ZANE_QWEN_PILOT_AUTHORIZER`：可信宿主的 `module:authorize_admin`。本地连接不是授权。没有真实身份提供方时不要对外开放；不得拿测试身份当生产配置。

从源码目录用该解释器运行；Windows 不要依赖可能指向商店的 `python` 别名：

```powershell
& $env:ZANE_PYTHON -B scripts/start-source.py --private-source-pilot
```

其他系统使用已配置虚拟环境的 Python 执行同一脚本和参数。缺授权/数据库配置或缺显式选项会在公开监听前停止。成功时，标准输出一行 `source-listening`：使用其 `host` 和随机 `port`；这只表示监听/静态就绪，**不表示数据库连接、业务认证或整站均已就绪**。Ctrl+C 正常停止；进程监督者也可给 `--control-stdin`，写 `stop` 加换行或关闭该管道。不要把这个私有临时端口接入公网隧道。

`/`、`/app` 和固定静态资源由另一个私有 Bun 进程响应，Cookie、Authorization、数据库环境不转交给它。Python 直接接收 `GET/HEAD /api/v1/settings/qwen-tts`，其他未迁移 API 返回 404。真实入口此时能显示 React 登录壳，但 `/api/auth/status` 尚未迁移，登录按钮不可用。生产模式不提供 HMR、源码映射、磁盘回退或任意源码读取；现有 Vite 开发热更新入口未改动。

## 有界验证（不接现役数据）

轻量门：用该 Python 运行 `-B -m unittest discover -s scripts -p test_source_launcher.py`。它不需要启动真实数据库或 Bun。

真实正向烟测是**手动选项**。由测试库持有人创建独立的本地 PostgreSQL（库名以 `zane_source_smoke_` 起始），提前写入一行非默认合成设置，给测试账号仅所需读取权；退出后由持有人销毁。测试程序不建库/改库，要求无部署输出的干净源码树。配置独立 `ZANE_SOURCE_SMOKE_DSN` 与 `ZANE_SOURCE_SMOKE_DISPOSABLE=1`，调用 `scripts/smoke-source-read.py --disposable-pg` 并从 stdin 传入独立预置的 JSON 对照（仅 `revision` 和 `device`）。只发一次授权读取，验证返回内容、ETag、no-store 和关闭后的端口。可加 `--edge <已安装的浏览器可执行文件>` 在真实页面发同一个请求；此时 Node 仅驱动测试浏览器，不是项目服务。测试授权与可选浏览器驱动只存在于测试夹具，不会被普通应用入口加载。
