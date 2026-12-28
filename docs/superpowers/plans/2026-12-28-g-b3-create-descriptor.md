# G/B3 仓储原子创建准入描述符

## 目标

把 `create_private_ledger` 与 service 创建准入中的短剧动作白名单、`episode-state` 目录名和 `createdByOperatorRun` 字段名移出平台：service 接受受信 create-only fence 在受理 run 时生成的 `CreationAuthorization` 描述符并写入 run 快照；repo 事务内只解析/比对固化描述符并执行通用原子不变量。短剧 `CreationFence` 保留原动作白名单、目录与字段语义。

## 边界矩阵（改动前 → 改动后）

| 入口 / 状态 | 改动前 | 改动后 |
| --- | --- | --- |
| 免费 / 免费额度创建 | service 强制 `billable=False`，repo 校验零预留零结算 | 不变；描述符固定 `free=True`，repo 同时校验零预留零结算 |
| card 授权 | 创建与提交事务内按 card 授权加锁/复核 | 不变；事务内复核顺序不变 |
| 全新创建 | service 白名单动作，repo 校验动作/目录/字段并 CAS | 描述符生成并固化于 run；repo 比对描述符后执行同一 CAS |
| 目录 / guard / 空目标冲突 | 事务内 CAS 失败，目标/目录不写，run 保持 running | 不变；描述符固化 index/guard revision |
| 重放（同 run 再提交） | 非 running 拒绝，service 返回既有回执 | 不变 |
| 丢回执 / 提交后取消 | 以已完成 run 的 `creationCommitted` 核对恢复 | 不变；完成快照同时保留描述符 |
| 事务前撤权 | 提交事务内重查 card 授权失败，不产生写入 | 不变 |
| 跨 owner | run owner / audit targetOwner / key 前缀不匹配拒绝 | 不变；描述符 owner/target/index/guard 均限定 owner 前缀 |
| 假 / 篡改描述符 | 描述符不存在，run 快照中伪造值被忽略 | 受理时校验结构与归属，提交时比对动作/键/修订/provenance，失配拒绝 |
| 缺描述符 | 短剧动作 + 目录名满足即可通过 | fail-closed 拒绝 |
| 未知动作 | repo/service 写死两动作拒绝；无法扩展业务 | 短剧 adapter 仍拒绝未知动作；repo 不再按动作名分支，无有效描述符即拒绝 |
| 第二业务自定义描述符 | 不可能 | repo 接受任意合法动作/目录/provenance 描述符；service 接受带标记的第二业务 fence |

## 实施步骤

1. 新增 `backend/domains/packages/creation_authorization.py`：冻结描述符、严格快照解析、结构/owner 范围校验。
2. `creation_fence.py`：保留短剧两动作白名单与原有 series/episode 语义，生成描述符并以其键驱动提交。
3. `repo.py`：`create_package_run` 受理时校验描述符；`_check_creation_run` 在事务/锁内比对 run、audit、描述符、CAS 修订与 provenance，移除业务动作名和目录名硬编码。
4. `service.py`：移除动作白名单与具体 adapter 依赖，受理受信 fence 描述符并固化到 run/完成快照。
5. 测试：新增描述符/自定义业务/缺描述符/伪造/跨 owner/CAS/重放用例，扩展 service 第二业务与短剧白名单用例；回归短剧创建与包扩展 suite。

## 验证

- 定向：`scripts/test_backend_creation_authorization.py`、`scripts/test_backend_package_extensions.py`、`scripts/test_admin_owner_episodes.py`。
- 合并门禁：`bun run ci:local`（含 `check:fast` 与全量 Bun 单测）；升版后新 head 重跑。
- 不触碰 DB/migration/依赖/受保护模块/外部 manifest/前端；不部署、不热更、不访问生产。
