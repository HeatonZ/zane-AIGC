import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const root = new URL("../", import.meta.url);
const read = (path) => readFileSync(new URL(path, root), "utf8");

test("根指令中的 npm 命令全部存在", () => {
  const scripts = JSON.parse(read("package.json")).scripts;
  for (const [file, text] of [["AGENTS.md", read("AGENTS.md")], ["docs/design/ai-development.md", read("docs/design/ai-development.md")]]) {
    for (const match of text.matchAll(/npm run ([a-z0-9:-]+)/gi)) {
      assert.ok(scripts[match[1]], `${file} 引用了不存在的命令：npm run ${match[1]}`);
    }
  }
});

test("根指令引用的本地文档存在", () => {
  for (const match of read("AGENTS.md").matchAll(/docs\/[a-z0-9./-]+\.md/gi)) {
    assert.doesNotThrow(() => read(match[0]), `AGENTS.md 引用了不存在的文档：${match[0]}`);
  }
});

test("根指令使用运行时发现的契约信息", () => {
  assert.doesNotMatch(read("AGENTS.md"), /\d+\s*个\s*(?:stdio\s+MCP\s*)?工具|契约\s*版本[：:]\s*\d+\.\d+\.\d+/i);
});
