// Guards the docs/file layout approved in 2026-12-11-docs-files-governance-design.md.
// `checkDocsStructure(root)` is pure with respect to `root` (read-only) and returns
// every violation as a human-readable string; an empty array means the layout passes.
// The CLI invokes it with `process.cwd()`, so `bun run docs:structure:check` checks
// the repository root regardless of where Bun resolves this module from.
import { existsSync, readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT_WHITELIST = new Set([
  // `.git` is a git-worktree metadata file (not a directory) in worktrees.
  ".env.example", ".git", ".gitattributes", ".gitignore", ".oxlintrc.json", "AGENTS.md", "README.md",
  "index.html", "package-lock.json", "package.json", "tsconfig.json",
  // bun install 生成的工作锁文件；package-lock.json 仍是前端版本校验的锁定来源。
  "bun.lock",
  "vite.config.ts",
]);

const DOCS_ROOT_WHITELIST = new Set([
  "README.md", "ai-foundation.md", "ai-operator.md", "ai-operator-changelog.md",
  "ai-tools.md", "ai-operations.md", "ai-openapi.json",
]);

// Legacy files grandfathered in by the 2026-12-11 restructure: they were moved
// into these directories with their original, undated names. This list is the
// exact set of undated files present after Task 1 (13 plans, 0 specs, 13 archives).
const LEGACY_UNDATED = new Set([
  "docs/superpowers/plans/aac-export-notification-race.md",
  "docs/superpowers/plans/indexed-reads-size-pilot.md",
  "docs/superpowers/plans/package-submit-reconcile-plan.md",
  "docs/superpowers/plans/private-source-qwen-admin.md",
  "docs/superpowers/plans/python-auth-private-pg.md",
  "docs/superpowers/plans/python-qwen-settings-private-patch.md",
  "docs/superpowers/plans/python-qwen-settings-read.md",
  "docs/superpowers/plans/python-qwen-settings-write-repository.md",
  "docs/superpowers/plans/python-run-queue-claim.md",
  "docs/superpowers/plans/staged-runtime-persistence.md",
  "docs/superpowers/plans/windows-node26-only-plan.md",
  "docs/superpowers/plans/workbench-reliability-handoff.md",
  "docs/superpowers/plans/workbench-reliability-plan.md",
  "docs/archive/ai-usability.md",
  "docs/archive/backend-basic-first-2026-10-02.md",
  "docs/archive/backend-foundation-2026-10-02.md",
  "docs/archive/backend-upgrade-2026-10-02.md",
  "docs/archive/production-e2e-2026-10-01.md",
  "docs/archive/production-real-e2e-2026-10-01.md",
  "docs/archive/production-video-retest-2026-10-01.md",
  "docs/archive/prompt-regeneration-e2e-2026-10-01.md",
  "docs/archive/scene-consistency-2026-10-04.md",
  "docs/archive/security-public-deployment-2026-10-06.md",
  "docs/archive/tela-image-research.md",
  "docs/archive/tela-provider-evidence.md",
  "docs/archive/video-postproc-incident-2026-12-06.md",
]);

const DATED_NAME = /^\d{4}-\d{2}-\d{2}-/;
const DATE_RULE_DIRECTORIES = [
  "docs/superpowers/plans",
  "docs/superpowers/specs",
  "docs/archive",
];
const MARKDOWN_LINK = /\]\(([^)]+)\)/g;

function listFiles(directory) {
  if (!existsSync(directory)) return [];
  return readdirSync(directory, { withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => entry.name);
}

function checkRoot(root) {
  return listFiles(root)
    // .tsbuildinfo files are git-ignored build artifacts written by `bun run build`;
    // the structure gate runs in parallel with that build, so they are allowed.
    .filter((name) => !name.endsWith(".tsbuildinfo") && !ROOT_WHITELIST.has(name))
    .map((name) => `仓库根不允许文件：${name}（应放入 docs/ 或 examples/，或加入白名单）`);
}

function checkDocsRoot(root) {
  const docs = path.join(root, "docs");
  return listFiles(docs)
    .filter((name) => /\.(md|json)$/.test(name) && !DOCS_ROOT_WHITELIST.has(name))
    .map((name) => `docs/ 根不允许 .md/.json 文件：${name}（应按职责移入子目录）`);
}

function checkDatePrefixes(root) {
  const errors = [];
  for (const relative of DATE_RULE_DIRECTORIES) {
    for (const name of listFiles(path.join(root, relative))) {
      const file = `${relative}/${name}`;
      if (!DATED_NAME.test(name) && !LEGACY_UNDATED.has(file)) {
        errors.push(`新文件缺少 YYYY-MM-DD- 前缀：${file}`);
      }
    }
  }
  return errors;
}

function checkIndexLinks(root) {
  const absolute = path.resolve(root);
  const index = path.join(absolute, "docs", "README.md");
  if (!existsSync(index)) return ["docs/README.md 索引缺失"];
  const text = readFileSync(index, "utf8");
  const docs = path.join(absolute, "docs");
  const errors = [];
  for (const match of text.matchAll(MARKDOWN_LINK)) {
    const target = match[1].trim().split(/\s+"/)[0];
    if (!target || /^(?:https?:|mailto:|#)/.test(target)) continue;
    const href = target.split("#", 1)[0];
    if (!href) continue;
    // Resolve relative to docs/ per the design; ../AGENTS.md and ../scripts/...
    // are legitimate repository-root targets in the single index.
    const resolved = path.resolve(docs, href);
    if (resolved !== absolute && !resolved.startsWith(absolute + path.sep)) {
      errors.push(`docs/README.md 链接指向仓库之外：${target}`);
    } else if (!existsSync(resolved)) {
      errors.push(`docs/README.md 链接目标不存在：${target}`);
    }
  }
  return errors;
}

/** Check the repository layout under `root`. Returns all violations; [] means pass. */
export function checkDocsStructure(root) {
  const absolute = path.resolve(root);
  return [
    ...checkRoot(absolute),
    ...checkDocsRoot(absolute),
    ...checkDatePrefixes(absolute),
    ...checkIndexLinks(absolute),
  ];
}

const invokedDirectly = process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url);
if (invokedDirectly) {
  const errors = checkDocsStructure(process.cwd());
  for (const error of errors) console.error(error);
  if (errors.length) process.exit(1);
  console.log("docs structure check passed");
}
