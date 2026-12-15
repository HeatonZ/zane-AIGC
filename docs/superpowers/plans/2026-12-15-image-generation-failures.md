# 生图失败修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复生图提交默认值缺失及运行错误摘要丢失，保留外部结果未知与裁切保护门禁。

**Architecture:** 在所有 HTTP/MCP 提交共享的 RunService.submit_run 中，仅为 inputValues 缺失的 key 深拷贝固定 workflow.inputs.defaultValue，再执行素材解析和持久化；不改历史快照、显式空值或续跑。RunDetailResponse.error 仍为 string|null，结构化 snapshot.error 取脱敏 message；不改变 schema 或 API 响应类型。

**Tech Stack:** Python / unittest / MemoryRunStore / mock HTTP transport；Bun 本地门禁。

**Spec:** 用户本次请求与 [实际调查](../../archive/2026-12-15-image-generation-failures.md)。

## Global Constraints

- 仅 zane-drama；当前 worktree 分支 fix-failed-image-generation，base main 0f29eb6。
- 不重跑 GPU、不批量重试、不删除记录、不改用户数据、不输出凭据。
- 不增加自动 retry/fallback；EXTERNAL_OUTCOME_UNKNOWN 的禁止自动重提保持不变。
- 裁切 protectBox 真实不可行，保持 IMAGE_CROP_SUBJECT_CLIPPED，不改生产场景。
- package.json 升补丁版；package-lock.json 为忽略的本机文件，只同步本地版本、不强制跟踪。
- 最终干净 HEAD 运行 bun run ci:local；独立审查通过后服务端 squash 合并，不占用 main。
- 部署按热更新门禁评估，停机/重启/安装或门禁阻塞等待用户明确授权。

## Review Focus

- 显式 null、空字符串、0、false、空列表不得被默认值替换。
- 默认对象必须深拷贝，不能污染请求或固定发布快照。
- 没有声明 defaultValue 的输入不得被猜测；未声明额外输入保留。
- 结构化错误、旧字符串错误、缺失错误均保持兼容，敏感文本脱敏。
- 默认值必须先于素材解析，HTTP/MCP 管理员及本人路径同源。

## Task 1: 默认值进入持久化输入与实际 HTTP 请求

**Files:** Modify backend/domains/runs/service.py；Create scripts/test_backend_run_submission_defaults.py。

**Interfaces:** 内部 `_apply_input_defaults(workflow: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]`；RunService.submit_run 签名不变。

- [x] 写 MemoryRunStore + RunService 的默认值缺失失败测试；使用 hidden model 与固定 defaultValue，覆盖显式值/空值及深拷贝。
- [x] 通过兼容 MCP handler 与原生 HTTP handler 提交到 MemoryRunStore；WorkflowExecutor + HttpRequestProvider + MockTransport 验证 JSON/multipart 的 model 为默认字符串，原失败样本对应的模型错误不再出现，不调用真实模型。
- [x] 运行测试确认预期失败，再实现最小 helper 并放在素材解析之前。
- [x] 确认回归转绿；保留既有结果未知、失败 fallback、裁切测试。

## Task 2: 恢复既有错误摘要契约

**Files:** Modify backend/domains/runs/service.py；Test scripts/test_backend_run_submission_defaults.py。

**Interfaces:** `_to_run_response` error 使用 snapshot.error 字符串或对象的 message，经 redact_error_text，保持 str|null。

- [x] 写结构化错误不应返回 null 的失败测试，覆盖旧字符串、未知结果消息、缺失/无效 message、脱敏。
- [x] 运行确认失败，再实现最小兼容投影。
- [x] 回归转绿，无 schema 变更，不把对象 repr 返回给客户端。

任务 1/2 验证：新增 7 测试修复前 13 断言失败；修复后 7 测试通过（含 8 个 JSON/multipart 与提交入口组合）。既有 HTTP image / step fallback / image process 26 测试也通过，总计 33。Ruling：只填缺失 key，不新增完整 schema 校验、不替换显式 null；防止扩大兼容行为范围。真实裁切保护框 693.88 px > 可用宽 530 px，保留拒绝。


## Task 3: 验证、交付与上线评估

**Files:** package.json；本地忽略 package-lock.json；docs/README.md；调查报告与本计划。

- [x] 先提交计划并创建 Draft PR，之后才实现。
- [x] 升 0.2.23 并同步本地锁文件版本；补文档入口和调查/测试证据。
- [ ] 最终候选干净 HEAD 运行 ci:local、ai:doctor、docs:ai:check；记录 SHA。
- [ ] 用独立新 alma iab workspace，只读浏览器验收，拒绝所有写方法；清理自己创建的临时镜像。
- [ ] 独立 reviewer 检查候选 SHA/差异/证据，无阻塞后 Ready + 服务端 squash；核验远端 main 和 PR 状态、源分支清理。
- [ ] 读取生产热更新 status、受保护模块变更、在途/待确认任务及备份；任何门禁阻塞不 apply、不重启。
