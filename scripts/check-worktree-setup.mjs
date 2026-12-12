// Local-only guard for linked Git worktrees. It is agent-agnostic: regular
// checkouts and GitHub Actions checkouts are skipped, so CI never sees a
// worktree junction that does not exist on the runner.
import { execFileSync } from "node:child_process";
import { existsSync, lstatSync, realpathSync } from "node:fs";
import path from "node:path";

const CORE_MARKERS = ["typescript/package.json", path.join(".bin", "tsx")];

function normalize(value) {
  const resolved = path.resolve(value).replace(/\\/g, "/").replace(/\/+$/, "");
  return process.platform === "win32" ? resolved.toLowerCase() : resolved;
}

function git(cwd, args) {
  return execFileSync("git", args, {
    cwd,
    encoding: "utf8",
    stdio: ["ignore", "pipe", "pipe"],
  }).trim();
}

function gitOrNull(cwd, args) {
  try {
    return git(cwd, args);
  } catch {
    return null;
  }
}

function gitPath(cwd, name) {
  const absolute = gitOrNull(cwd, ["rev-parse", "--path-format=absolute", name]);
  const raw = absolute ?? gitOrNull(cwd, ["rev-parse", name]);
  return raw ? path.resolve(cwd, raw) : null;
}

function setupHint(script, worktree, branch) {
  return `Run: powershell -ExecutionPolicy Bypass -File "${script}" -Path "${worktree}" -Branch "${branch ?? "<branch>"}"`;
}

/**
 * Return human-readable setup errors for the worktree containing `cwd`.
 * An empty array means the current directory is either a plain checkout or a
 * linked worktree that was initialized by scripts/setup-worktree.ps1.
 */
export function checkWorktreeSetup(cwd = process.cwd()) {
  const worktree = gitOrNull(cwd, ["rev-parse", "--show-toplevel"]);
  if (!worktree) return [];

  const gitDir = gitPath(cwd, "--git-dir");
  const commonDir = gitPath(cwd, "--git-common-dir");
  if (!gitDir || !commonDir) return [];

  const worktreesDir = normalize(path.join(commonDir, "worktrees"));
  const normalizedGitDir = normalize(gitDir);
  const isLinkedWorktree = normalizedGitDir !== normalize(commonDir) && normalizedGitDir.startsWith(`${worktreesDir}/`);
  if (!isLinkedWorktree) return [];

  const mainRoot = path.dirname(commonDir);
  const script = path.join(mainRoot, "scripts", "setup-worktree.ps1");
  const branch = gitOrNull(cwd, ["rev-parse", "--abbrev-ref", "HEAD"]);
  const hint = setupHint(script, worktree, branch);
  const candidate = path.join(worktree, "node_modules");
  const expectedTarget = path.join(mainRoot, "node_modules");

  let canonicalTarget;
  try {
    canonicalTarget = realpathSync(expectedTarget);
  } catch {
    canonicalTarget = expectedTarget;
  }

  let stat;
  try {
    stat = lstatSync(candidate);
  } catch (error) {
    if (error?.code === "ENOENT") {
      return [`Linked worktree is missing its node_modules junction: ${candidate}. ${hint}`];
    }
    return [`Cannot inspect node_modules in linked worktree (${candidate}): ${error?.message ?? error}. ${hint}`];
  }

  if (!stat.isSymbolicLink()) {
    return [`node_modules in linked worktree is a regular path, not a junction/symlink: ${candidate}. Remove the conflicting path, then ${hint}`];
  }

  let actualTarget;
  try {
    actualTarget = realpathSync(candidate);
  } catch (error) {
    return [`node_modules junction target is missing or invalid: ${candidate} -> ${canonicalTarget}. ${hint}`];
  }

  if (normalize(actualTarget) !== normalize(canonicalTarget)) {
    return [`node_modules junction points to ${actualTarget}, expected ${canonicalTarget}. Remove the wrong link, then ${hint}`];
  }

  for (const relative of CORE_MARKERS) {
    if (!existsSync(path.join(actualTarget, relative))) {
      return [`Dependency marker is missing in the shared node_modules: ${path.join(actualTarget, relative)}. Install repository dependencies in the main worktree, then ${hint}`];
    }
  }
  const bunTypes = path.join(actualTarget, "bun-types", "package.json");
  if (!existsSync(bunTypes)) {
    return [`bun-types is missing from the shared node_modules: ${bunTypes}. Install it once in the main worktree (npm install --no-save --no-package-lock --ignore-scripts bun-types), then ${hint}`];
  }
  return [];
}

if (import.meta.main) {
  const errors = checkWorktreeSetup(process.cwd());
  if (errors.length) {
    for (const error of errors) console.error(`[worktree:check] ${error}`);
    process.exit(1);
  }
  console.log("[worktree:check] ok");
}
