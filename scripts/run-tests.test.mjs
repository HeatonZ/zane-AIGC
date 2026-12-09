import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

test("the native runner keeps exact shard membership and failures in a long checkout", t => {
  const tmp = mkdtempSync(path.join(os.tmpdir(), "zane-test-selection-"));
  t.after(() => rmSync(tmp, { recursive: true, force: true }));
  let root = path.join(tmp, "release [one] & 空格");
  while (root.length < 115) root = path.join(root, "snapshot");
  const put = (name, content) => {
    const file = path.join(root, name);
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, content);
  };
  const receipt = path.join(tmp, "selected.txt");
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) =>
    /^(PATH|PATHEXT|SystemRoot|WINDIR|ComSpec|SystemDrive|HOME|USERPROFILE|TEMP|TMP|TMPDIR)$/i.test(key)));
  const run = (flags, fail = "") => {
    rmSync(receipt, { force: true });
    const result = spawnSync(process.execPath, [path.join(root, "scripts/run-tests.mjs")], {
      cwd: tmp, encoding: "utf8", timeout: 30_000, windowsHide: true,
      env: { ...env, NODE_OPTIONS: flags, ZANE_TEST_CONCURRENCY: "2", CASE_RECEIPT: receipt, FAIL_CASE: fail, TSX_DISABLE_CACHE: "1" },
    });
    assert.ifError(result.error);
    return result;
  };
  put("package.json", '{"type":"module"}');
  put("node_modules/tsx/package.json", '{"type":"module","exports":"./index.mjs"}');
  put("node_modules/tsx/index.mjs", "import " + JSON.stringify(import.meta.resolve("tsx")) + ";");
  const odd = ["server/ab[12]/literal 空格.test.ts", "server/ab1/literal 空格.test.ts", "src/.hidden/case.test.mjs", "scripts/{a,b}! flag.test.mjs"];
  const files = [...odd, ...Array.from({ length: 240 }, (_, i) => `server/examples/ordinary-file-selection-${i}.test.mjs`)];
  const body = `import test from "node:test"; import {appendFileSync} from "node:fs"; import path from "node:path"; import {fileURLToPath} from "node:url";
    const name = path.relative(process.cwd(), fileURLToPath(import.meta.url)).split(path.sep).join("/");
    test("selection fixture", () => { appendFileSync(process.env.CASE_RECEIPT, name+"\\n"); if (name === process.env.FAIL_CASE) throw Error("intentional failure"); });`;
  for (const file of files) put(file, body);
  put("src/not-a-test.spec.ts", 'throw Error("wrong test selected")');
  copyFileSync(new URL("./run-tests.mjs", import.meta.url), path.join(root, "scripts/run-tests.mjs"));
  assert.ok(files.reduce((total, file) => total + path.join(root, file).length + 1, 0) > 32_767);

  // Node shards the sorted list. Exercise real workers without running 244 tiny processes in every build.
  const sorted = files.map(file => path.normalize(file)).sort();
  for (const [file, fail] of [[odd[0], false], [odd[2], false], [odd[3], true]]) {
    const shard = sorted.indexOf(path.normalize(file)) + 1;
    const result = run(`--test-reporter=tap --test-shard=${shard}/${files.length}`, fail ? file : "");
    assert.equal(result.status, fail ? 1 : 0, result.stderr + result.stdout);
    assert.match(result.stdout, /TAP version 13/);
    assert.equal(readFileSync(receipt, "utf8"), file + "\n");
  }

  // A similarly named directory is not a test file. Refuse the plan rather than silently changing it.
  put("server/alpha[x]/wanted.test.ts", body);
  put("server/alphaQxR/wanted.test.ts/inner.test.mjs", body);
  const refused = run("--test-shard=1/2");
  assert.equal(refused.status, 1);
  assert.match(refused.stderr, /Refusing partial test run/);
  assert.equal(existsSync(receipt), false);
});
