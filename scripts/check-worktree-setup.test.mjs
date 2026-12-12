import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, lstatSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { afterEach, test } from "bun:test";

import { checkWorktreeSetup } from "./check-worktree-setup.mjs";

const roots = [];
afterEach(() => {
  for (const root of roots.splice(0)) {
    const modules = path.join(root, "wt", "node_modules");
    try {
      if (lstatSync(modules).isSymbolicLink()) rmSync(modules, { force: true });
    } catch {}
    rmSync(root, { recursive: true, force: true });
  }
});

function git(cwd, args) {
  execFileSync("git", ["-c", "user.name=test", "-c", "user.email=test@example.invalid", ...args], {
    cwd,
    stdio: "ignore",
  });
}

function fixture() {
  const root = mkdtempSync(path.join(tmpdir(), "worktree-check-"));
  roots.push(root);
  const main = path.join(root, "main");
  const worktree = path.join(root, "wt");
  mkdirSync(main, { recursive: true });
  git(main, ["init", "-q"]);
  git(main, ["commit", "-q", "--allow-empty", "-m", "init"]);
  git(main, ["worktree", "add", "-q", "-b", "feature", worktree]);

  const modules = path.join(main, "node_modules");
  for (const file of [
    path.join(modules, "typescript", "package.json"),
    path.join(modules, ".bin", "tsx"),
    path.join(modules, "bun-types", "package.json"),
  ]) {
    mkdirSync(path.dirname(file), { recursive: true });
    writeFileSync(file, "{}", "utf8");
  }
  return { root, main, worktree, modules };
}

function link(worktree, target) {
  const modules = path.join(worktree, "node_modules");
  try {
    if (lstatSync(modules).isSymbolicLink()) rmSync(modules, { force: true });
  } catch {}
  symlinkSync(target, modules, process.platform === "win32" ? "junction" : "dir");
  return modules;
}

test("裸建 linked worktree 被本地检查拒绝并提示 setup 脚本", () => {
  const { worktree } = fixture();
  const errors = checkWorktreeSetup(worktree);
  assert.equal(errors.length, 1, errors.join("\n"));
  assert.match(errors[0], /missing its node_modules junction/);
  assert.match(errors[0], /setup-worktree\.ps1/);
});

test("主工作树 / 普通 checkout 跳过检查，正确 junction 通过", () => {
  const { main, worktree, modules } = fixture();
  assert.deepEqual(checkWorktreeSetup(main), []);
  link(worktree, modules);
  assert.deepEqual(checkWorktreeSetup(worktree), []);
});

test("冲突目录与错误目标分别明确报错", () => {
  const { root, worktree, modules } = fixture();
  mkdirSync(path.join(worktree, "node_modules"), { recursive: true });
  writeFileSync(path.join(worktree, "node_modules", "keep.txt"), "conflict", "utf8");
  const conflictErrors = checkWorktreeSetup(worktree);
  assert.equal(conflictErrors.length, 1, conflictErrors.join("\n"));
  assert.match(conflictErrors[0], /not a junction\/symlink/);

  rmSync(path.join(worktree, "node_modules"), { recursive: true, force: true });
  const wrong = path.join(root, "wrong-modules");
  mkdirSync(wrong, { recursive: true });
  link(worktree, wrong);
  const wrongErrors = checkWorktreeSetup(worktree);
  assert.equal(wrongErrors.length, 1, wrongErrors.join("\n"));
  assert.match(wrongErrors[0], /junction points to .* expected /);
  assert.equal(existsSync(path.join(worktree, "node_modules")), true);
});

test("共享依赖缺失时明确报错", () => {
  const { worktree, modules } = fixture();
  link(worktree, modules);
  rmSync(path.join(modules, "bun-types", "package.json"));
  const errors = checkWorktreeSetup(worktree);
  assert.equal(errors.length, 1, errors.join("\n"));
  assert.match(errors[0], /bun-types is missing/);
});
