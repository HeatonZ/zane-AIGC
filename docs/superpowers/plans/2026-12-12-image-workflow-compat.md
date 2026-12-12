# 2026-12-12 生图工作流契约兼容与长任务续租

## 范围

修复新版 Python 后端执行已发布/草稿场景时观察到的三处阻塞（生产验证已确认底层 `magpie-image` 生图能力正常，问题在工作流契约与租约）：

1. 场景步骤使用 `capabilityId` 且 `kind:"capability"` 是步骤形态标记，而 `RunService` 校验与 `WorkflowExecutor` 执行都把 `capability`/`kind` 直接当成能力 ID，导致 `UNSUPPORTED_CAPABILITY: 未知或不开放的核心能力: capability`。
2. 场景 `startCondition` 使用 `equals/not_equals/is_empty/is_not_empty/greater_than/less_or_equal` 与 `match`，而执行器只实现 `eq/neq/truthy/not_empty` 与 `mode`，其余 operator 静默退化为相等，导致 `gpt_generate` 被错误跳过。
3. MCP 生图等外部长任务耗时超过 claim 的 30 秒租约；`renew_lease` 已存在但无人调用，`recover_expired` 将运行标记为 `stale`，前端拿不到结果。

## 做法

- 在 `backend/engine/contracts.py` 增加按步骤解析能力 ID 的 helper：优先级 `capability` → `capabilityId` → `kind`，把 `capability`/`review` 等形态标记排除；`RunService._validate_workflow_capabilities` 与 `WorkflowExecutor._invoke_step_item` 共用该 helper。保留 `normalize_capability_id` 的严格白名单语义。
- 在 `backend/engine/executor.py` 的 `_evaluate_condition` 集中兼容场景 DSL：`match` 与 `mode` 都支持；补齐 `equals/not_equals/is_empty/is_not_empty/greater_than/greater_or_equal/less_than/less_or_equal/contains/not_contains`；按左值类型对 `rightValue` 做数字/布尔 coercion；空值判定覆盖 `None/""/[]/{}`，与既有场景表达对齐。
- 在 `WorkflowExecutor.execute_claimed` 内启动后台心跳，每 10 秒调用已有的 `RunStore.renew_lease(run_id, claim_token, 30)`，执行结束或取消时在 `finally` 中取消并等待心跳；心跳遇到 `RUN_LEASE_LOST` 即停止，由后续 `save_progress`/`finalize_run` 结构化失败，不试图复活已被调度的 run。一处覆盖 `backend/app.py` 与 `backend/hotupdate/host.py` 两个 worker，不改 `request_cancel`/`enter_waiting` 的释放租约语义，也不触碰外部 receipt。

## 验证

- 新增 Python 单测覆盖：场景形态步骤可提交并执行、场景条件 operator/match 语义、租约心跳在长任务期间续租且结束后停止。
- 运行 `bun run test:python`、`bun run check:fast`，最终候选上跑 `bun run ci:local`。
- 在 PR Conversation 记录提交 SHA、验证结果、未验证项（不在本 PR 中重新部署生产，也不重放生产真实业务 run）。

## 风险

- 条件 DSL 扩展可能改变依赖“未知 operator 静默相等”的旧快照行为；用显式 operator 映射和单测锁定既有 `eq/neq/truthy/not_empty` 语义。
- 心跳可能掩盖真死 worker；通过短周期、取消即停、租约丢失即停和现有 stale 恢复机制限制影响面。
- 能力字段优先级需避免把 `kind:"capability"` 误当能力，同时保留 `kind:"review"` 的非 provider 步骤语义。
