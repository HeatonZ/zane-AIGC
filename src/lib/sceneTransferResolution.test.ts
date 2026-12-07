import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import test from "node:test";

/**
 * Vite resolves extensionless imports before the TypeScript source when this
 * stale JavaScript twin exists. Keep one authoritative implementation.
 */
test("sceneTransfer has no stale JavaScript twin that shadows the TypeScript source", () => {
  const staleTwin = fileURLToPath(new URL("./sceneTransfer.js", import.meta.url));
  assert.equal(existsSync(staleTwin), false, "remove the stale sceneTransfer.js twin so Vite loads sceneTransfer.ts");
});
