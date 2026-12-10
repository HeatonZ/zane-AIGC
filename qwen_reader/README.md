# Qwen 设置的 Python 只读试点

从仓库根目录直接运行源码；本模块未接入生产。现有 Node/SQLite 仍是唯一线上状态所有者。本入口不是 `/api/ready`、通用网关或鉴权服务。

- 默认 Python 测试：`python -B -m unittest discover -s scripts -p test_qwen_settings_read.py -v`，无需 PostgreSQL；也由已有的 `npm run test:python` 发现。
- 独立测试进程：在隔离 venv 中用 `python -m pip install -r qwen_reader/requirements.txt` 安装固定纯 Python 驱动。系统另需 libpq。不要安装 binary/C 扩展，也不要读取现有业务 DSN。
- 操作方必须显式配置 `ZANE_QWEN_PILOT_DSN`（独立临时 PostgreSQL 的数值回环 host、端口、数据库名和最小只读角色）和 `ZANE_QWEN_PILOT_AUTHORIZER`（受信任宿主的 `module:callable`）；不要把凭据放在命令行、日志或前端。仓库不提供生产身份适配器；不要在真实数据库上使用测试 gate。
- 启动：`python -B -m qwen_reader --serve-local`。无 opt-in、配置或受信任授权器则退出 2，不监听。有效配置仅绑定 `127.0.0.1:0`，向 stdout 输出单行 JSON（event = qwen-reader-listening、host、port）。这只表示接受 HTTP，不表示已鉴权、数据库健康或全站可用。停止该私有进程即可退出试点。
- 受信宿主也可直接调用 `qwen_reader.create_app(qwen_reader.make_reader(connect), authorize_admin)`（WSGI）；gate 必须对当前请求明确返回 `True` 才能读取，拒绝可抛 `ApiError(status, code, message)`。鉴权与空 query 校验失败均不连接数据库。不要用请求头本身宣告可信身份。
- 数据契约为 `zane_pilot.production_documents(project_directory text, collection text, id text, snapshot_json jsonb)`，前三列组成主键。结构、虚构种子和授权由独立测试管理员准备，试点角色仅 CONNECT、USAGE、SELECT，无建库/表/写权限。程序只读 `(@zane-system, settings, qwen-tts)`；每次查询在独占新连接中启动只读事务，结束后关闭。
- 只承接规范路径 `GET /api/v1/settings/qwen-tts`（及 HEAD，identity 编码）。原 PATCH、OPTIONS、其他路由、真实鉴权、MCP 和公开用户入口均未迁移。不要把整个路径或公开入口代理到此试点。
