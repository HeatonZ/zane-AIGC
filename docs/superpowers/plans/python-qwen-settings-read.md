# Python 只读纵切：Qwen TTS 设置

只验证一条现有读取路径：从 Python 源码启动隔离服务，重放 `GET /api/v1/settings/qwen-tts`，以当前 Node 服务为行为基准。本 PR 首提交只放计划，暂未实现或验证新服务。

## 锁定 19 个 Node 读取金样

在真实回环 HTTP 上逐项核对 Node 与 Python 的状态、响应头、JSON（含 revision、configured）和错误先后顺序。全部数据为测试夹具。

| 组 | 范围 |
| --- | --- |
| 设置与状态（7） | fresh、repeat、bareQuestion、slash、saved、afterStale（只读取原值）、partialImport |
| 身份与入口（7） | unauth、badBearer、userBadQuery、wrongActor、cookieAdmin、cookieAdminButBadBearer、publicEvenAdmin |
| 非法查询（2） | 未知键空值、同键重复 |
| HEAD 与缓存（3） | HEAD；条件请求 304；带 no-cache 的条件请求 200 |

不实现另外 6 项：OPTIONS、POST、开放环回模式的无凭证及有效普通用户两项、PATCH 成功及旧 revision 两项。上表中的“写后读”只描述固定快照，不暗示 Python 支持写接口。

## 实现边界与验收

- **数据与依赖：**用 PostgreSQL 19 一次性测试库；独立准备身份离线植入虚构记录，运行身份仅获所需 SELECT 权限，事务只读并参数化。固定使用 Psycopg 3.3.10 的纯 Python 驱动及其所需 libpq；实际连库核对，无独立数据库时明示未验，不以 SQLite/mock SQL 代替。测试不读取用户连接配置或业务数据库。
- **安全边界：**仅独立环回端口、独立项目和临时数据，在测试进程内提供受控身份；不对外暴露模拟登录、外部身份请求头或新的公共入口。未获授权时默认拒绝；权限判断先于参数校验。本轮不承接写入、开放认证模式、OPTIONS 或其他非承诺的协议面，不启动模型或供应商。
- **验收及回退：**在同一 Windows 测试环境分别启动真实 Node 对照和真实 Python/PG 候选，逐项重放 19 个金样，核对读后测试库无写入；验证被拒请求不会借查询绕过授权。记录启动方式、依赖版本、通过项和排除项；保留现有 HTTP/MCP 与项目验收。关闭试验即可退出，不部署、不迁移、不改现有生产端口。
- **架构边界：**现行工作台仍由 Node/SQLite 独占业务写入与队列。Python 主后端、Bun 仅前端、按锁定源码启动且不依赖预构建应用产物，是分阶段演进目标；Rust 仅在实测有益时可选。此纵切不改 UI、Python 模型工作进程或现有用户入口，不新增 CI 工作流，不承诺速度倍数。
