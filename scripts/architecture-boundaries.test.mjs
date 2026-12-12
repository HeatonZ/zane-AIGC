import assert from "node:assert/strict";
import { test } from "bun:test";
import { architectureViolations } from "./architecture-boundaries.mjs";

test("browser business code uses the existing storage boundaries", () => {
  const access = `window.localStorage.getItem("scenes"); globalThis["indexedDB"].open("scenes"); sessionStorage.setItem("draft", "{}");`;
  assert.equal(architectureViolations("src/features/NewPage.tsx", access).length, 3);
  assert.deepEqual(architectureViolations("src/features/NewPage.test.ts", access), []);
  assert.deepEqual(architectureViolations("src/lib/assetWriteRecovery.ts", `localStorage.getItem("pending");`), []);
  assert.equal(architectureViolations("src/lib/assetWriteRecovery.ts", `indexedDB.open("scenes");`).length, 1);
  assert.deepEqual(architectureViolations("src/features/NewPage.tsx", `const label = "localStorage"; const { title } = scene;`), []);
  assert.equal(architectureViolations("src/features/NewPage.tsx", `const { localStorage: storage } = window;`).length, 1);
});

test("production SQLite access enters through storage or the existing backup code", () => {
  for (const source of [
    `import { DatabaseSync } from "node:sqlite";`,
    `export { DatabaseSync } from "node:sqlite";`,
    `const driver = await import("better-sqlite3");`,
    `const driver = require("sqlite3");`,
  ]) assert.equal(architectureViolations("server/services/SideStore.ts", source).length, 1);
  assert.deepEqual(architectureViolations("server/storage/sqliteStore.ts", `import { DatabaseSync } from "node:sqlite";`), []);
});

test("MCP transport may import service types but cannot call the service directly", () => {
  assert.deepEqual(architectureViolations("server/mcp/http.ts", `import { type AccessService } from "../services/accessService.js";`), []);
  assert.deepEqual(architectureViolations("server/mcp/http.ts", `import type { DatabasePort } from "../storage/port.js";`), []);
  assert.deepEqual(architectureViolations("server/mcp/http.ts", `import { WorkbenchHttpClient } from "./httpClient.js";`), []);
  for (const source of [
    `import { runService } from "../services/runService.js";`,
    `import "../storage/sqliteStore.js";`,
    `export * from "../execution/workflowExecutor.js";`,
    `const factory = await import("../api/runRoutes.js");`,
    `import { type RunStep, run } from "../execution/workflowExecutor.js";`,
  ]) assert.equal(architectureViolations("server/mcp/newTransport.ts", source).length, 1);
});

test("non-test src modules cannot import from server/, while src test modules are exempt", () => {
  for (const source of [
    `import { CREDIT_SCALE } from "../../server/domain/creditUnits.js";`,
    `import type { AccessUserAccount } from "../../server/services/accessService.js";`,
    `export * from "../../server/domain/workspace.js";`,
    `const api = await import("../../server/api/runRoutes.js");`,
    `type ServiceType = import("../../server/services/runService.js").RunService;`,
  ]) {
    assert.equal(architectureViolations("src/features/AnyPage.tsx", source).length, 1, source);
    assert.deepEqual(architectureViolations("src/features/AnyPage.test.ts", source), [], source);
  }
  assert.equal(
    architectureViolations("src/App.tsx", `import type { AccessUserAccount } from "../server/services/accessService.js";`).length,
    1,
  );
  assert.deepEqual(
    architectureViolations("src/lib/api.ts", `import { HttpClientError } from "./httpClient.js";`),
    [],
  );
});
