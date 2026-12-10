# Zane AIGC 统一后端契约概览

- 全部业务路由与 MCP 工具均由 `backend/contracts/registry.py` 中的 `@operation` 单源声明自动派生。
- 错误响应统一使用 `{ error, code, requestId, details? }` 格式，并附带 `X-Request-ID` 与 `Cache-Control: no-store`。
- 写操作采用客户端预生成 ID 或 `revision` 乐观锁保护，失联后仅按原 ID 只读对账，禁止自动盲重放。
