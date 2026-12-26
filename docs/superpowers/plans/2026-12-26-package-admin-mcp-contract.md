# 运营 MCP 入口契约（B-2）Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 平台 `app.py` 与契约文档/自检代码不再写死运营入口路径、请求头与 `operator_episode` import，统一由扩展契约声明。

**Architecture:** `ExtensionContract` 增加可选 `admin_mcp: AdminMcpContribution`；`drama.py` 声明 drama 运营入口；`app.py` 遍历 `get_default_extension_registry().admin_contributions()` 注册工具与 MCP 路由并解析 scope。

**Tech Stack:** Python、FastAPI、`httpx.ASGITransport`、unittest。

**Spec:** `docs/superpowers/specs/2026-12-26-package-admin-mcp-contract-design.md`

## Global Constraints

- 生成的 `docs/ai-*.md` 不得变化（`docs:ai:check` 必须通过）。
- 不改 `core/security.py` 字段，不改契约 pin 1.7.31，不加 migration，版本 0.15.21 → 0.15.22。
- 保留运营入口原有 loopback / public_user_only / auth_service 条件。

## Review Focus

- `drama_episode` 契约不得重复声明同一 `admin_mcp`（registry 会抛重复 endpoint ValueError）。
- scope 匹配路径：既要匹配 `endpoint`，也要匹配 `path_prefixes`（原 `/api/v1/admin/drama-episodes/`）。
- `ai_docs` 生成的表格行字节与原字符串完全一致。
- public app 不注册、不挂运营入口；无 `auth_service` 时不注册。
- `create_app` 调用 `get_default_extension_registry()` 不要造成跨测试单例污染。

---

### Task 1: AdminMcpContribution and drama declaration

**Files:**
- Modify: `backend/domains/packages/extensions/contract.py`, `extensions/drama.py`
- Test: `scripts/test_backend_package_admin_mcp_contract.py`

**Interfaces:**
- Produces: `AdminMcpContribution` dataclass; `ExtensionContract.admin_mcp` (default None); `ExtensionRegistry.admin_contributions()` (collect non-None, raise ValueError on duplicate endpoint).

- [ ] Write failing tests for dataclass fields, default None, collection, duplicate endpoint ValueError, and default registry producing exactly 1 contribution equal to original operator_episode values (endpoint `/mcp/admin/drama-episodes`, tool_names == `TOOLS`, scoped_tools callable, key_header `x-zane-episode-key`).
- [ ] Implement contract + drama values.
- [ ] Run green; commit.

### Task 2: app.py, ai_docs.py, ai_doctor.py wiring

**Files:**
- Modify: `backend/app.py`, `backend/contracts/ai_docs.py`, `backend/contracts/ai_doctor.py`
- Test: `scripts/test_backend_package_admin_mcp_contract.py`

**Interfaces:**
- Produces: `_resolve_extension_scope(contributions, path, headers, loopback_ok)` helper in `app.py`; `create_app` iterates `admin_contributions`.

- [ ] Write failing AST tests (no `operator_episode` imports in 3 files; `app.py` no exact path/header string constants), pure scope helper tests (endpoint & prefix match, custom header & custom path from a constructed contribution, `loopback_ok=False` → None, non-matching path → None), and public/admin mount presence test via `create_app` routes list.
- [ ] Run RED, implement `app.py`, `ai_docs.py`, `ai_doctor.py` changes per spec, run GREEN.
- [ ] Verify `scripts.test_admin_owner_episodes` passes (full) and `bun run docs:ai:check` exit 0.
- [ ] Run mutations from spec item 5 (all must fail; restore SHA256).
- [ ] Run full `test:python` and `ci:local`, bump version 0.15.22, clean commit, clean worktree, do not push.
