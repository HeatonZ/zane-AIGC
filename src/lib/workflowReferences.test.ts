import assert from "node:assert/strict";
import test from "node:test";
import { parseWorkflowJsonPath, splitWorkflowReference } from "../../server/domain/workflowValues.js";
import { parseJsonPath, splitReferencePath } from "./workflowReferences";

test("设计器与执行器对同一个引用根和路径得出同一结果", () => {
  for (const split of [splitWorkflowReference, splitReferencePath]) {
    assert.deepEqual(split("input.data.rows[0]"), { root: "input.data", path: "rows[0]" });
    assert.deepEqual(split('step.my-step.outputs.x["a.b"]'), { root: "step.my-step.outputs.x", path: '["a.b"]' });
    assert.deepEqual(split("iteration.item."), { root: "iteration.item", path: "." });
    assert.equal(split("invalid"), undefined);
  }
  for (const parse of [parseWorkflowJsonPath, parseJsonPath]) {
    for (const [path, segments] of [
      ["", []], ["$", []], ['$.rows[0]["a.b"]', ["rows", 0, "a.b"]],
      ['[""]["\\u4e2d"]', ["", "中"]], ["a[01]", ["a", 1]],
    ] as const) assert.deepEqual(parse(path), segments);
    for (const [path, message] of [
      ["a..b", "字段名为空"], ["a[", "缺少右方括号"], ["a[-1]", "数组下标必须是非负整数"],
      ["a[9007199254740992]", "数组下标必须是非负整数"], ["a[0]x", "字段之间需要用点号或方括号分隔"],
    ]) assert.throws(() => parse(path), { message });
  }
});

test("无效的 JSON 字符转义保留前后端各自的错误类型与文案", () => {
  const path = '["a\\q"]';
  assert.throws(() => parseWorkflowJsonPath(path), { name: "Error", message: "带引号的字段名格式无效" });
  assert.throws(() => parseJsonPath(path), SyntaxError);
});
