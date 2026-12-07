# Streamable HTTP MCP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add an authenticated, stateless Streamable HTTP MCP endpoint at `/mcp` while keeping the existing stdio MCP surface unchanged.

**Architecture:** Use the SDK 2.2 `createMcpHandler` with a per-request `createWorkbenchMcp` factory. An Express adapter authenticates the Bearer token through `AccessService`, passes the same token into `WorkbenchHttpClient`, converts the parsed Express request to a Web `Request`, and streams the SDK `Response` back. The MCP transport contract and generated AI docs describe both stdio and HTTP entry points.

**Tech Stack:** TypeScript, Express 5, `@modelcontextprotocol/server` 2.2, `@modelcontextprotocol/client` 2.2, Node test runner, temporary SQLite harness.

**Spec:** `docs/superpowers/specs/2026-12-05-streamable-http-mcp-design.md`

## Global Constraints

- `/mcp` always requires `Authorization: Bearer <token>` and never uses the management open-mode fallback.
- HTTP and stdio reuse `createWorkbenchMcp`, `WorkbenchHttpClient`, the same AI operations, and the same backend authorization.
- The HTTP adapter is stateless and does not create MCP, task, or business databases.
- Tests use temporary ports, temporary projects, temporary SQLite, and no real model or media generation.
- Preserve all existing uncommitted user changes and do not restart production services.

## Review Focus

- Missing or malformed Bearer credentials must return an HTTP authentication error before MCP dispatch. Test in `server/mcp/http.test.ts`.
- A valid token must reach backend operations and keep role/scene authorization effective. Test administrator and ordinary-user tool calls in `server/mcp/http.test.ts`.
- Streamable HTTP initialize, tools/list, resources/list, and tools/call must work through the standard client transport. Test the complete isolated client loop in `server/mcp/http.test.ts`.
- JSON and SSE response handling must finish without leaking a request after client close. Test response content types and close cleanup in `server/mcp/http.test.ts`.
- Existing stdio discovery must remain unchanged. Retain the existing MCP test suite and add a tool parity assertion in `server/mcp/http.test.ts`.

---

### Task 1: Add the authenticated Express Streamable HTTP adapter

**Files:**
- Create: `server/mcp/http.ts`
- Modify: `server/index.ts` near the existing MCP router registration
- Test: `server/mcp/http.test.ts`

**Interfaces:**
- Consumes: `AccessService.authenticate`, `createWorkbenchMcp`, `WorkbenchHttpClient`, and an Express `Request` with an already parsed JSON body.
- Produces: `createMcpHttpRouter(access: AccessService, options?: { baseUrl: string; timeoutMs?: number }): Router`, mounted at `/mcp`.

- [ ] **Step 1: Write failing HTTP MCP tests**

  Build a temporary Express app with `express.json`, the new router, and an `AccessService` backed by temporary SQLite. Use `StreamableHTTPClientTransport` with `authProvider: { token: async () => token }`. Assert missing credentials are `401` with `WWW-Authenticate: Bearer`, valid initialize succeeds, tools/resources are discoverable, and an invalid token is rejected.

- [ ] **Step 2: Run the focused test to verify it fails**

  Run `node --import tsx --test server/mcp/http.test.ts`. Expected: the adapter module or route is missing.

- [ ] **Step 3: Implement `createMcpHttpRouter`**

  In `server/mcp/http.ts`, authenticate only the Bearer header with `access.authenticate`. Create the SDK handler with `createMcpHandler`, `legacy: "stateless"`, and the existing `createWorkbenchMcp` factory. Use `ctx.authInfo.token` to construct `WorkbenchHttpClient`. Convert Express requests to Web `Request` objects with `parsedBody: req.body`, preserve request headers and URL, and copy Web response headers/body to Express, including streamed bodies. Return stable `401 AUTH_REQUIRED` JSON and `WWW-Authenticate` for missing or invalid credentials. Do not use `res.locals.identity` or the management open-mode fallback for this route.

- [ ] **Step 4: Mount the router**

  Register the router in `server/index.ts` after shared JSON parsing and the existing `AccessService` construction. Mount it before unrelated business routers so `/mcp` cannot fall through to the static application handler. Pass the canonical local backend origin and the configured MCP timeout.

- [ ] **Step 5: Run the focused test to verify it passes**

  Run `node --import tsx --test server/mcp/http.test.ts`. Expected: the authenticated initialize, discovery, call, and rejection tests pass.

### Task 2: Extend the MCP transport contract and examples

**Files:**
- Modify: `server/ai/mcpRuntimeContract.ts`
- Modify: `server/ai/guide.ts`
- Modify: `examples/mcp/codex.toml`
- Create or modify: `examples/mcp/http.json`
- Test: `server/ai/mcpRuntimeContract.test.ts`

**Interfaces:**
- Consumes: the `/mcp` route from Task 1.
- Produces: machine-readable HTTP transport metadata and human-readable connection instructions that are consumed by the existing documentation generator.

- [ ] **Step 1: Extend the contract test**

  Assert the contract lists `/mcp`, `streamable_http`, `bearer_required`, `stateless`, JSON/SSE response support, and that stdio remains listed as a supported transport.

- [ ] **Step 2: Update the source contract and guide**

  Keep `schemaVersion` at `1` and add a transport list plus HTTP authentication and lifecycle fields. Update the guide to say the hosted HTTP endpoint is `/mcp`, requires Bearer `ZANE_API_TOKEN`, supports JSON/SSE, and shares the stdio tool surface. Remove the current statement that no hosted HTTP MCP endpoint exists.

- [ ] **Step 3: Add client examples**

  Add a JSON client example using `StreamableHTTPClientTransport`-compatible URL/auth configuration. Extend the Codex example with an HTTP alternative while keeping the current stdio entry.

- [ ] **Step 4: Regenerate and validate docs**

  Run `npm run docs:ai` and `npm run docs:ai:check`. Expected: generated AI documents contain the updated transport contract and no drift.

### Task 3: Verify HTTP/stdio parity and full repository checks

**Files:**
- Modify: `server/mcp/http.test.ts` if parity coverage needs refinement
- Modify: `server/mcp/mcp.test.ts` only if a shared assertion is appropriate

**Interfaces:**
- Consumes: the adapter and contract from Tasks 1–2.
- Produces: regression evidence for the complete HTTP/stdio MCP surface.

- [ ] **Step 1: Add parity and authorization assertions**

  Compare HTTP `tools/list` names with the existing stdio registration list. Exercise a user token against an admin-only operation and assert the backend returns the existing authorization code without exposing credentials.

- [ ] **Step 2: Run focused MCP tests**

  Run `node --import tsx --test server/mcp/http.test.ts server/mcp/mcp.test.ts server/ai/mcpRuntimeContract.test.ts`. Expected: all focused tests pass.

- [ ] **Step 3: Run the project acceptance checks**

  Run `npm run check`. Expected: typecheck, lint, generated-doc drift, tests, build, and smoke checks pass.

- [ ] **Step 4: Review the final diff**

  Run `git diff -- server/mcp/http.ts server/mcp/http.test.ts server/index.ts server/ai/mcpRuntimeContract.ts server/ai/guide.ts examples/mcp docs/ai-foundation.md docs/ai-operator.md docs/ai-tools.md docs/ai-openapi.json` and verify no credentials, unrelated files, or production restart changes were added.
