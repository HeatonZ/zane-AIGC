import assert from "node:assert/strict";
import { test } from "bun:test";
import { architectureViolations } from "../scripts/architecture-boundaries.mjs";

test("browser business code uses the existing storage boundaries", () => {
  const access = `window.localStorage.getItem("scenes"); globalThis["indexedDB"].open("scenes"); sessionStorage.setItem("draft", "{}");`;
  assert.equal(architectureViolations("src/features/NewPage.tsx", access).length, 3);
  assert.deepEqual(architectureViolations("src/features/NewPage.test.ts", access), []);
  assert.deepEqual(architectureViolations("src/lib/assetWriteRecovery.ts", `localStorage.getItem("pending");`), []);
  assert.equal(architectureViolations("src/lib/assetWriteRecovery.ts", `indexedDB.open("scenes");`).length, 1);
  assert.deepEqual(architectureViolations("src/features/NewPage.tsx", `const label = "localStorage"; const { title } = scene;`), []);
  assert.equal(architectureViolations("src/features/NewPage.tsx", `const { localStorage: storage } = window;`).length, 1);
});

test("browser code cannot reach backend internals through relative imports", () => {
  for (const source of [
    `import { Settings } from "../../backend/domains/settings/routes.js";`,
    `import type { AccessUserAccount } from "../../server/api/accessRoutes.js";`,
    `export * from "../../backend/contracts/registry.js";`,
    `const api = await import("../../server/api/runRoutes.js");`,
    `type ServiceType = import("../../backend/runtime/build.js").Services;`,
  ]) {
    assert.equal(architectureViolations("src/features/AnyPage.tsx", source).length, 1, source);
    assert.deepEqual(architectureViolations("src/features/AnyPage.test.ts", source), [], source);
  }
  assert.deepEqual(architectureViolations("src/lib/api.ts", `import { HttpClientError } from "./httpClient.js";`), []);
});
