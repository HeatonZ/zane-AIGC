import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, test } from "bun:test";

const roots = [];
afterEach(() => { for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true }); });
import { checkDocsStructure } from "./check-docs-structure.mjs";

function fixture() {
  const root = mkdtempSync(path.join(tmpdir(), "docs-structure-"));
  roots.push(root);
  const write = (relative, content = "") => {
    const file = path.join(root, relative);
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, content, "utf8");
  };
  for (const name of [
    ".env.example", ".gitignore", ".oxlintrc.json", "AGENTS.md", "README.md",
    "index.html", "package-lock.json", "package.json", "tsconfig.json",
    "tsconfig.server.json", "vite.config.ts",
  ]) write(name);
  for (const name of [
    "README.md", "ai-foundation.md", "ai-operator.md", "ai-operator-changelog.md",
    "ai-tools.md", "ai-openapi.json",
  ]) write(path.join("docs", name));
  for (const directory of ["docs/guides", "docs/design", "docs/archive", "docs/superpowers/plans", "docs/superpowers/specs"]) {
    mkdirSync(path.join(root, directory), { recursive: true });
  }
  return { root, write };
}

test("docs 根只允许索引、5 个生成物与子目录", () => {
  const { root, write } = fixture();
  write("docs/guides/guide.md", "# guide\n");
  assert.deepEqual(checkDocsStructure(root), []);

  write("docs/stray.md", "# stray\n");
  write("docs/stray.json", "{}");
  const errors = checkDocsStructure(root);
  assert.equal(errors.length, 2);
  assert.ok(errors.some((error) => error.includes("stray.md")), errors.join("\n"));
  assert.ok(errors.some((error) => error.includes("stray.json")), errors.join("\n"));
});

test("plans/specs/archive 新文件必须有日期前缀，旧文件豁免", () => {
  const { root, write } = fixture();
  write("docs/superpowers/plans/aac-export-notification-race.md");
  write("docs/superpowers/plans/2026-12-11-valid-plan.md");
  write("docs/archive/tela-image-research.md");
  assert.deepEqual(checkDocsStructure(root), []);

  write("docs/superpowers/plans/new-plan.md");
  write("docs/superpowers/specs/new-design.md");
  write("docs/archive/new-report.md");
  const errors = checkDocsStructure(root);
  assert.equal(errors.length, 3);
  for (const name of ["new-plan.md", "new-design.md", "new-report.md"]) {
    assert.ok(errors.some((error) => error.includes(name)), `${name}: ${errors.join("\n")}`);
  }
});

test("docs/README.md 的相对链接必须存在，外部链接与纯锚点跳过", () => {
  const { root, write } = fixture();
  write("docs/guides/guide.md", "# guide\n");
  write("AGENTS.md", "# rules\n");
  write("docs/README.md", [
    "[guide](guides/guide.md)",
    "[anchor](guides/guide.md#section)",
    "[root rules](../AGENTS.md)",
    "[self](#top)",
    "[web](https://example.com/path)",
    "[http](http://example.com)",
    "[mail](mailto:someone@example.com)",
  ].join("\n"));
  assert.deepEqual(checkDocsStructure(root), []);

  write("docs/README.md", "[missing](missing.md)\n[missing guide](guides/absent.md)\n");
  const errors = checkDocsStructure(root);
  assert.equal(errors.length, 2);
  assert.ok(errors.some((error) => error.includes("missing.md")), errors.join("\n"));
  assert.ok(errors.some((error) => error.includes("guides/absent.md")), errors.join("\n"));
});

test("仓库根只允许白名单文件，dot 目录不影响检查", () => {
  const { root, write } = fixture();
  write(".superpowers/sdd/scratch.md", "scratch");
  assert.deepEqual(checkDocsStructure(root), []);

  write(".env", "SECRET=local\n");
  const errors = checkDocsStructure(root);
  assert.equal(errors.length, 1, errors.join("\n"));
  assert.ok(errors[0].includes(".env"), errors.join("\n"));

  write("任务模板-电商套图自研版.csv", "name\nvalue\n");
  const csvErrors = checkDocsStructure(root);
  assert.equal(csvErrors.length, 2, csvErrors.join("\n"));
  assert.ok(csvErrors.some((error) => error.includes("任务模板-电商套图自研版.csv")), csvErrors.join("\n"));
});

test("构建产出的 .tsbuildinfo 不算游离根文件，游离 CSV 仍然报错", () => {
  const { root, write } = fixture();
  write("tsconfig.tsbuildinfo", "{}");
  write("tsconfig.server.tsbuildinfo", "{}");
  assert.deepEqual(checkDocsStructure(root), []);

  write("任务模板-电商套图自研版.csv", "name\nvalue\n");
  const errors = checkDocsStructure(root);
  assert.equal(errors.length, 1, errors.join("\n"));
  assert.ok(errors[0].includes("任务模板-电商套图自研版.csv"), errors.join("\n"));
});
