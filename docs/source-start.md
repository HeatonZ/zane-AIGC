# 从同一份项目源码启动私有只读切片

这是一个显式启用的回环入口，不替代现有工作台。Python 运行受信的 Qwen 设置读取服务；Bun 从同一份源码在内存中转换 React 页面。后台不从 `dist-server` 启动，前端不生成/读取 `dist`，不需要应用二进制。**当前仅有一个真实业务读取，不是完整登录、任务、MCP、Tela 或生产迁移。**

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
