// Python runners are part of the production execution surface. Discover their
// unittest files with the same bounded, fail-closed behavior as the Bun suite
// instead of relying on an operator to remember a separate command.
//
// Full run (no options) keeps the exact historical argv. Subset runs exist for
// the daily inner loop only: `test:python:skip-slow` drops the slow files listed
// in tests/slow_tests.txt, and `--pattern` narrows explicit human picks. There is
// no automatic diff-based selection: unittest has no dependency graph, so a
// guessed subset would not be trustworthy.
import { spawnSync } from "node:child_process";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

export const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const DEFAULT_PATTERN = "test_*.py";
export const SLOW_LIST = "tests/slow_tests.txt";

export const USAGE = [
  "Usage: bun scripts/run-python-tests.mjs [--pattern <glob>]... [--skip-slow]",
  "",
  "  (no options)       run the full suite: unittest discover -s tests -p test_*.py -v",
  "  --pattern <glob>   discover one subset per glob (repeatable); the union is run.",
  "                     A glob that matches no file fails instead of passing silently.",
  "  --skip-slow        subtract the files listed in tests/slow_tests.txt",
  "                     (one repo-relative path per line, # comments and blank lines ignored).",
  "",
  "--pattern selects first, then --skip-slow removes the listed files from that union.",
].join("\n");

const defaultPython = () => process.env.ZANE_PYTHON ?? "python3";

/** The exact full-suite argv. No options on the CLI must produce this verbatim. */
export function buildDiscoverArgv(python = defaultPython(), pattern = DEFAULT_PATTERN) {
  return [python, "-B", "-m", "unittest", "discover", "-s", "tests", "-p", pattern, "-v"];
}

/**
 * Parse CLI arguments. Returns `{ patterns, skipSlow }` or `{ error }` for an
 * unknown option / a missing --pattern value.
 */
export function parseArgs(argv) {
  const patterns = [];
  let skipSlow = false;
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--pattern") {
      const value = argv[index + 1];
      if (value === undefined || value === "" || value.startsWith("--")) {
        return { error: "--pattern requires a glob value" };
      }
      patterns.push(value);
      index += 1;
    } else if (arg === "--skip-slow") {
      skipSlow = true;
    } else {
      return { error: `unknown argument: ${arg}` };
    }
  }
  return { patterns, skipSlow };
}

/** Compile a shell-style glob (`*`, `?`, `[...]`) into an anchored RegExp. */
export function globToRegExp(glob) {
  let source = "";
  for (let index = 0; index < glob.length; index += 1) {
    const char = glob[index];
    if (char === "*") source += "[^/]*";
    else if (char === "?") source += "[^/]";
    else if (char === "[") {
      const end = glob.indexOf("]", index + 1);
      if (end === -1) source += "\\[";
      else {
        const body = glob.slice(index + 1, end).replace(/^!/, "^");
        source += `[${body.replace(/\\/g, "\\\\")}]`;
        index = end;
      }
    } else source += char.replace(/[.+^${}()|[\]\\]/g, "\\$&");
  }
  return new RegExp(`^${source}$`);
}

/**
 * Files `unittest discover -s tests -p <pattern>` would load, as repo-relative
 * posix paths. unittest only descends into subdirectories that are importable
 * packages (`__init__.py` present), so mirror that instead of walking everything.
 */
export function discoverPythonTests(rootDir = root, pattern = DEFAULT_PATTERN) {
  const normalized = pattern.split("\\").join("/").replace(/^\.\//, "").replace(/^tests\//, "");
  const matcher = globToRegExp(normalized);
  const found = [];
  const walk = (directory, relative) => {
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
      const entryRelative = relative ? `${relative}/${entry.name}` : entry.name;
      if (entry.isDirectory()) {
        if (existsSync(path.join(directory, entry.name, "__init__.py"))) walk(path.join(directory, entry.name), entryRelative);
      } else if (entry.isFile() && (matcher.test(entry.name) || matcher.test(entryRelative))) {
        found.push(`tests/${entryRelative}`);
      }
    }
  };
  const testsDir = path.join(rootDir, "tests");
  if (!existsSync(testsDir)) return [];
  walk(testsDir, "");
  return found.sort();
}

/**
 * Read tests/slow_tests.txt. Fail-closed: a malformed entry or a path that no
 * longer exists is reported as an error, so renaming a test file cannot quietly
 * turn the skip list into "skip nothing".
 */
export function readSlowList(rootDir = root) {
  const file = path.join(rootDir, SLOW_LIST);
  const entries = [];
  const errors = [];
  let text;
  try {
    text = readFileSync(file, "utf8");
  } catch (error) {
    return { entries, errors: [`${SLOW_LIST}: cannot read (${error.code ?? error.message})`] };
  }
  text.split(/\r?\n/).forEach((raw, index) => {
    const line = raw.replace(/#.*$/, "").trim();
    if (!line) return;
    const normalized = line.split("\\").join("/").replace(/^\.\//, "");
    if (!/^tests\/test_[^/]+\.py$/.test(normalized)) {
      errors.push(`${SLOW_LIST}:${index + 1}: expected a tests/test_*.py path, got ${line}`);
      return;
    }
    const absolute = path.join(rootDir, normalized);
    if (!existsSync(absolute) || !statSync(absolute).isFile()) {
      errors.push(`${SLOW_LIST}:${index + 1}: no such test file: ${normalized}`);
      return;
    }
    entries.push(normalized);
  });
  return { entries: [...new Set(entries)].sort(), errors };
}

/** Convert a repo-relative test file to the dotted name `python -m unittest` expects. */
export function toModuleName(relativeFile) {
  return relativeFile.replace(/\.py$/, "").split("/").join(".");
}

/**
 * Build the run plan without executing anything.
 *
 * Returns `{ code, mode, argv?, discoverSteps?, selected?, skipped?, errors?, usage? }`.
 * `code` is the exit code the CLI would use: 0 ok, 1 bad selection, 2 bad usage.
 */
export function planPythonRun({ argv = [], rootDir = root, python = defaultPython() } = {}) {
  const parsed = parseArgs(argv);
  if (parsed.error) return { code: 2, error: parsed.error, usage: true, mode: "none" };

  // No options: keep the historical full-suite invocation byte for byte.
  if (!parsed.patterns.length && !parsed.skipSlow) {
    return { code: 0, mode: "full", discoverSteps: [{ pattern: DEFAULT_PATTERN, files: null }], argv: buildDiscoverArgv(python) };
  }

  const patterns = parsed.patterns.length ? parsed.patterns : [DEFAULT_PATTERN];
  // One discover step per pattern; the run is the union of the results.
  const discoverSteps = patterns.map((pattern) => ({ pattern, files: discoverPythonTests(rootDir, pattern) }));
  const union = [...new Set(discoverSteps.flatMap((step) => step.files))].sort();
  if (!union.length) {
    return { code: 1, mode: "subset", error: "selected 0 files", discoverSteps };
  }

  let selected = union;
  let skipped = [];
  if (parsed.skipSlow) {
    const slow = readSlowList(rootDir);
    if (slow.errors.length) {
      return { code: 1, mode: "subset", errors: slow.errors, discoverSteps };
    }
    const slowSet = new Set(slow.entries);
    skipped = union.filter((file) => slowSet.has(file));
    selected = union.filter((file) => !slowSet.has(file));
    if (!selected.length) {
      return { code: 1, mode: "subset", error: "selected 0 files", discoverSteps, skipped };
    }
  }

  return {
    code: 0,
    mode: "subset",
    discoverSteps,
    selected,
    skipped,
    argv: [python, "-B", "-m", "unittest", "-v", ...selected.map(toModuleName)],
  };
}

function reportPlan(plan) {
  for (const step of plan.discoverSteps ?? []) {
    if (step.files === null) continue;
    console.log(`[python] discover pattern="${step.pattern}" -> ${step.files.length} file(s)`);
  }
  if (plan.skipped?.length) console.log(`[python] skipping ${plan.skipped.length} slow file(s) from ${SLOW_LIST}`);
}

function parseTestCount(output) {
  const match = /^Ran (\d+) tests? in /m.exec(output);
  return match ? Number(match[1]) : null;
}

/** Execute a plan. Returns the process exit code. */
export function executePlan(plan, { rootDir = root } = {}) {
  const started = Date.now();
  const result = spawnSync(plan.argv[0], plan.argv.slice(1), {
    cwd: rootDir,
    stdio: plan.mode === "full" ? "inherit" : ["ignore", "pipe", "pipe"],
    env: process.env,
    shell: false,
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
  if (result.error) {
    console.error("无法启动 Python 测试解释器：" + result.error.message);
    return 1;
  }
  if (plan.mode === "full") return result.status ?? 1;

  const stdout = result.stdout ?? "";
  const stderr = result.stderr ?? "";
  const combined = stdout + stderr;
  if (stdout) process.stdout.write(stdout);
  if (stderr) process.stderr.write(stderr);
  const seconds = ((Date.now() - started) / 1000).toFixed(1);
  const tests = parseTestCount(combined);
  console.log(
    `[python] subset: ${plan.selected.length} file(s), ${tests ?? "unknown"} test(s), ${seconds}s, exit ${result.status ?? 1}`,
  );
  return result.status ?? 1;
}

/** CLI entry point. Returns the exit code so tests can exercise it in-process. */
export function main({ argv = process.argv.slice(2), rootDir = root, python = defaultPython() } = {}) {
  const plan = planPythonRun({ argv, rootDir, python });
  if (plan.usage) {
    console.error(`${plan.error}\n\n${USAGE}`);
    return plan.code;
  }
  if (plan.code !== 0) {
    for (const error of plan.errors ?? [plan.error]) console.error(error);
    if (plan.error === "selected 0 files") console.error("Refusing to pass an empty selection.");
    return plan.code;
  }
  reportPlan(plan);
  return executePlan(plan, { rootDir });
}

if (import.meta.main) {
  process.exitCode = main();
}
