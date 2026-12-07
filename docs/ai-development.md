# AI 业务验收

为新业务或扩展字段选取一个可发现、可对账的 HTTP/MCP 领域操作。两端与 UI 复用权威服务和权限校验。以真实 stdio 隔离闭环证明 AI 能完成业务。按受影响的契约覆盖两用户隔离、坏参数、旧 revision、游标边界和回执未知时的同 ID 对账。需要人工授权或单独部署的环节在交付时说明。

工具只授权完成其声明的业务动作。评审时检查调用者能否借此执行任意 HTTP、SQL 或文件操作。

变更登记和门禁见 `server/ai/operations.ts`、`features.ts`、`guide.ts`、`contract.test.ts` 与 `scripts/check.mjs`。用 `npm run docs:ai` 生成契约和说明，用 `npm run check` 做验收。
