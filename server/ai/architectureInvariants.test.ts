import assert from "node:assert/strict";
import test from "node:test";
import { publicRequestAllowed } from "../security/publicEntry.js";
import { createAiOpenApi } from "./openapi.js";
import { aiOperations } from "./operations.js";

test("目录中的 AI 请求 schema 拒绝未知键且仅账号管理操作可声明 userId", () => {
  for (const operation of aiOperations) {
    const unknown = "unexpectedArchitectureProbe";
    const schema = operation.schema;
    const invalid = schema.safeParse({ [unknown]: true });
    assert.ok(!invalid.success && invalid.error.issues.some(issue => issue.code === "unrecognized_keys" && issue.keys.includes(unknown)), operation.name);
    assert.ok(!Object.hasOwn(operation.schema.shape, "ownerUserId"), operation.name);
    if (!/^\/api\/v1\/users(?:\/|$)/.test(operation.path)) {
      assert.ok(!Object.hasOwn(operation.schema.shape, "userId"), operation.name);
    }
  }
});

test("普通用户 OpenAPI 和公网白名单按操作权限区分管理员与本人入口", () => {
  const userDoc = createAiOpenApi({ userOnly: true });
  for (const operation of aiOperations) {
    const allowed = operation.access === "authenticated";
    const pathItem = userDoc.paths[operation.path] as Record<string, unknown> | undefined;
    const samplePath = operation.path.replace(/\{[^}]+\}/g, "sample-id");
    assert.equal(Boolean(pathItem?.[operation.method.toLowerCase()]), allowed, operation.name);
    assert.equal(publicRequestAllowed(operation.method, samplePath), allowed, operation.name);
    if (operation.method === "GET") assert.equal(publicRequestAllowed("HEAD", samplePath), allowed, operation.name);
  }
});
