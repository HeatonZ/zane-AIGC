import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";
import { fileURLToPath } from "node:url";

const runner = fileURLToPath(new URL("./run-smokes.mjs", import.meta.url));
const list = (...filters) => execFileSync(process.execPath, [runner, "--list", ...filters], { encoding: "utf8" }).trim().split(/\r?\n/);

test("默认及按 npm 别名筛选的冒烟清单都注册一次订阅重启测试", () => {
  const entry = "subscriptions\ttest:subscriptions:smoke";
  assert.equal(list().filter(line => line === entry).length, 1);
  assert.deepEqual(list("test:subscriptions:smoke"), [entry]);
});
