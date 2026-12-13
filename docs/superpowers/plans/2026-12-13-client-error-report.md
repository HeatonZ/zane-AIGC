# 浏览器异常上报接入计划（2026-12-13）

## 范围

把已有的 `POST /api/v1/client/logs` 接到前端全局异常钩子，补齐日志系统最后一段：未捕获异常与未处理 Promise 拒绝。只上报最小诊断字段，不上传正文、URL、token 或可信身份。

## 做法

- 新增 `src/lib/clientErrorReporter.ts`：安装 `error` / `unhandledrejection` 监听，事件先入有界队列，定时合并上报，失败静默丢弃，不阻塞页面。
- 使用原生 `fetch`，`credentials: "same-origin"`，**不设置** `X-Zane-Actor` 等任何身份头；服务端按会话 principal 记身份。
- 字段只保留 `event`、`name`、`message`（截断）、`phase`，不收集 `filename`、URL、stack、请求正文或响应正文。
- 客户端再做一层 token/URL/路径脱敏；服务端已有 `redaction.py` 作为第二道防线。
- 在 `src/main.tsx` 挂载；卸载时返回清理函数，避免 StrictMode 重复安装。
- 单测覆盖：有界队列丢弃、节流、脱敏、无身份头、监听解绑、上报失败不影响页面。

## 验证

- `bun run test:file -- src/lib/clientErrorReporter.test.ts`
- `bun run check:fast`（worktree 内）
- `bun run ci:local`（合入前）
- 不接生产数据；无需数据库迁移。

## 风险

- 浏览器异常可能高频触发：用队列上限 + 最短发送间隔 + 服务端限流三层约束。
- 异常 message 可能含敏感串：客户端先 scrub，服务端再 scrub 一次。
- 涉及 `src/main.tsx`，与全局入口其它改动可能冲突；只加两行导入/调用，冲突面尽量小。
