# 场景包错误呈现修复计划（不吞病因 / 截断留标记 / error.code 透传 / MCP 失败 isError 对齐）

日期：2026-12-26（分支 `fix/package-error-surfacing`）
基线：`origin/main`（开工时 `e3c343c` / v0.15.29）

## 范围与目标

修复沙箱底座审计第 4 节发现的 3 组错误模型缺陷（对应 4 个具体问题）：

1. **错误字段被全局脱敏 `_KV_RE` 整行吞掉**：
   - 不改 `backend/core/redaction.py` 全局规则。
   - 新增 `backend/core/error_text.py`（纯 stdlib），提供 `sanitize_package_error_text`（只做凭据脱敏：password/passwd/secret/token/api_key/access_key/private_key/authorization/cookie/credential/session/dsn 等键值、`Bearer`/`Basic` 凭据、URL userinfo 密码、`sk-...` 令牌、未闭合引号密钥整行脱敏；键名/scheme 有界锚定防 ReDoS，凭据值完整消费防超长尾部泄露且分支互斥保证线性），**不吞 `message:` / `prompt:` 等正文字段、不破坏 JSON 引号与结构**。
   - 用于 `packages/service.py` 包运行失败落库 `snapshot.error.message` 与 `runs/service.py` 子场景 `_run_error_message`（消除子场景侧第一层吞 `message:`）。
2. **先硬切 `[:500]` 再脱敏、丢内容无标记**：
   - 改为**先脱敏、再按 4000 字符上限截断**，超限追加 `…[TRUNCATED]`（总长 ≤4000），并在 `snapshot.error` 上仅在截断时附加 `"truncated": True`（未截断不加键，保持取消态等精确字典断言兼容；`code`/`message` 位置不变）。
   - 上限选 4000 字符的理由：真实 `formatStrictGateError` 门禁报告约 906 字、Hermes 反馈的 `write_story` 校验病因约 623 字，4000 字足够装下多段必改项与修复指引，同时把 DB JSONB 与 MCP 负载限制在约 12KB UTF-8 以内。正则扫描前输入预限 64KiB（输出上限 4000 字，避免超大 stderr 触发正则回溯放大）。
3. **子场景 `error.code` 丢失**：
   - `packages/runtime.py` `run_scene` 返回值新增 `errorCode`（从 `run.snapshot["error"]["code"]` 提取，非空字符串，上限 100 字符；不改 `RunDetailResponse` Pydantic 模型，零 OpenAPI 漂移）。
   - `scene-packages/story_video/lib/sdk.mjs` 与 `scene-packages/drama_studio/lib/sdk.mjs` 的 `runBoundScene` 在子场景非 `completed` 抛 `Error` 时，若 `finished.errorCode` 为非空字符串则挂到 `err.code`。不改 `sdk.mjs` 其它业务逻辑。
   - 已核实 `runner.mjs` 本就将 `err.code` 写入 IPC error 帧、`client.py` 写入 `JsWorkerError.code`、`service.py` 以 `getattr(exc, "code", ...)` 落 `snapshot.error.code`，因此端到端自动生效，**不改 `runner.mjs`**。
4. **MCP 包运行失败伪装成成功（`ok:true, isError:false`）**：
   - 在 `package_mcp.py` 包级与 base MCP 的 `tools/call` 正常返回分支统一封装（`start_run` 动作工具、`get_run_status`、`wait_run`、`cancel_run` 返回的单运行载荷，按 `packageRunId` + 字符串 `status` 识别；`list_runs` 列表载荷不受影响）：
     - **非取消业务失败**（`status == "failed"` 且非取消）：`_tool_text_result(..., is_error=True)`，`structuredContent` 为 `ok: false`、`error: {code, message}`（取自 `data.snapshot.error`，缺失时回退 `PACKAGE_EXECUTION_FAILED` / 通用文案）、保留原 `data`（含 `data.snapshot.error`，不破坏读旧字段的消费者）与 `requestId`；`content[0].text` 与 `structuredContent` 一致。
     - **取消态约定**（`status == "cancelled"`，或 `snapshot.error.code == "PACKAGE_RUN_CANCELLED"`，或 `status == "failed"` 且无 `error` 但有 `snapshot.cancelReason`）：按「非执行异常、调用方/用户主动取消」处理——`ok: true`、`isError: false`，并附加顶层 `cancelled: true` 与 `error: {code, message}`（code 默认 `PACKAGE_RUN_CANCELLED`），同时保留 `data`。选择理由：`cancel_run` 工具本身是成功执行了取消指令，不应向 agent 报工具级错误；显式 `cancelled: true` + `error.code` 又能让调用方与 `completed` 明确区分。
     - **正常终态/接受态**（`completed`、`running`/`queued` 异步接受）：保持 `ok: true`、`isError: false`，不带 `cancelled` 键。
     - **非目标保持不动**：`clientRequestId` 重复 409（`PACKAGE_RUN_ALREADY_EXISTS`）仍走 `except ApiError` → `ok:false, isError:true`；`ctx.public_user_only` 的 `ApiError` 脱敏分支不动；`redact_error_text` 不动。

## 现有测试期望盘点

- `scripts/test_backend_package_run_cancel_generation.py` 对 `snapshot["error"]` 精确相等断言 `{"code": "PACKAGE_RUN_CANCELLED", "message": ...}` → 因未截断不新增 `truncated` 键，**期望不变、测试不改**。
- `scripts/test_backend_run_submission_defaults.py` `RunErrorSummaryTests` 断言普通 message 原样、`Authorization: Bearer ...` 被脱敏、非法结构返回 `None` → 新清洗函数全部满足，**期望不变**。
- `scripts/test_backend_package_mcp_contract_surface.py` `BASELINE_PURE_DIGESTS` / `BASELINE_HTTP_DIGESTS` 只覆盖 `tools/list`、`resources/*`、initialize，不含 `tools/call` → **摘要不变**；`cancel_run` 假服务返回 `status="failed"` + `snapshot.cancelReason`（无 `error`）→ 命中上面的取消态约定，`sc["ok"]` 仍 `True`，**期望不变**。
- 预计**无需修改任何既有测试期望**；若全量测试发现遗漏的依赖旧 bug 的断言，逐条在 PR 中记录改前/改后期望与理由。

## 验证方式

1. 红测先行：新增 `scripts/test_backend_package_error_surfacing.py`（含真实 `BunJsWorkerClient` + 临时包驱动真实 `sdk.mjs` 的端到端用例，纯本地 mock 子场景，不碰网络/GPU）及 `scene-packages/{story_video,drama_studio}/test/sdk-error-code.test.mjs`。
2. 实现后转绿；跑既有相关测试（`package_mcp*`、`package_run_cancel_generation`、`run_submission_defaults`、`logging`、`scene_packages`、包测试）。
3. ≥5 组变异验证（恢复 `[:500]`、换用全局吞 `message:` 的 `redact_error_text`、去掉 `sdk.mjs` `err.code`、MCP 失败强制 `is_error=False`、清洗不脱敏 `api_key` 等），逐组核对备份 sha256 恢复。
4. 全量 `bun run ci:local`（`ZANE_PYTHON` / `PYTHONPATH=.` 配置，临时移开主 checkout `tsc.exe` 并以 trap 恢复校验 sha256），`docs:ai:check` 零漂移。
5. 独立评审对精确 head APPROVE 后升版合并，核验自动热更 preflight/状态（若 `PROTECTED_BACKEND_FILES` 或 preflight 判需重启则停手报告），`alma iab` 只读验收。

## 风险与边界

- 凭据清洗比全局 `_KV_RE` 少覆盖 `prompt`/`message`/`body`/`content` 字段名，但保留 Bearer、URL userinfo、常见密钥键名与 `sk-` 令牌兜底；子场景 `RunDetailResponse.error` 对外字段同样不再吞 `message:`。
- 不改幂等/重试语义、不改 `runner.mjs` 错误分类/超时、不改业务包生成逻辑、不动 migration、不改契约 pin、不加依赖。
- 包内 `sdk.mjs` 生产生效依赖 `packages_root`（当前若指主 checkout，则需主 checkout ff 或等待代际 `packages_root` 快照 PR 合入），部署核验时如实报告。
