# Tela 托管启动诊断 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 补齐托管启动的安全有界日志，不宣称修复原视频故障。

**Architecture:** 保留 TelaServeManager 生命周期，使用及时读取的有界 stdout/stderr 尾部，在输出边界脱敏动态 API key 与通用凭据。健康状态仅输出 allowlist 和严格布尔状态；记录 ready/timeout/进程退出的 elapsed、probes 与必要错误类型。

**Tech Stack:** 现有 Python dev venv、unittest、Bun；不安装依赖。

**Spec:** 本次用户授权与 AGENTS.md；诊断背景参考 docs/guides/run-details.md、docs/guides/stability.md。

## Global Constraints

- 首次提交仅本计划；先 push、开 main 目标 Draft PR，再继续实现。
- 不合并、部署、重启、使用生产 GPU、读写生产数据或读取其他用户数据；Draft 不升版。
- 默认 180 秒超时不变；采样、模型、场景、重试、sent/outcomeUnknown/cleanup 语义不变。
- 独立无 quant 启动 81 秒成功不证明托管路径成功；生产故障根因未查实。
- 仅清理自己创建的测试副产物，不删除预存文件。

## Review Focus

- 短日志在真实未关闭管道中必须及时进入尾部，而非等满 4096 字节或 EOF。
- 动态 key、Authorization、token/password/API key、URL 凭据不得出现在诊断日志和启动异常。
- 健康 status/ready 和异常类型不可信输入不得注入自由文本或 secret。
- 截断前脱敏，尾部边界或分块凭据不得泄漏；原始缓存和输出均有界。
- ready、timeout、退出日志需记录 probes/elapsed；取消和清理保持原契约。

## Task 1: 补齐启动诊断（单一可验收交付）

**Files:** 修改 `backend/engine/tela_serve.py`；测试 `scripts/test_backend_tela_serve.py`；在 `docs/README.md` 添加计划入口。

**Interfaces:** 保持公开接口与错误码不变；内部尾部输出统一脱敏，健康状态使用固定 allowlist。

- [ ] 写并运行红测：真实本地 Python 子进程输出短日志后保持运行；截断/分块及动态 key、通用凭据脱敏；恶意健康字段与异常类型；ready/timeout/退出计时与计数。
- [ ] 最小实现：管道优先 `read1(4096)`，仅对不支持的流回退 `read`；安全有界尾部格式化；固定健康状态与必要错误类型；不改变轮询和失败清理。
- [ ] 完整运行单文件 Python unittest，然后设置 `ZANE_PYTHON` 为现有 dev venv 运行 `bun run ci:local`；真实记录测试数量、失败与未验证项。
- [ ] 复核最终 diff；仅提交本任务的实现、测试、计划索引并 push；更新 Draft PR 描述和 Conversation，注明 exact HEAD 与证据，不转 Ready、不合并。
