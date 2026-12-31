#!/usr/bin/env bun
// Static AST quality gate, NOT a sandbox. Inspected source is never imported or
// executed. Walk ALL JS/TS source, with or without a package manifest. Exclude
// ancestors named exactly `test` and filenames ending in `.test.mjs` (case
// insensitive); no other test suffix, directory or archive is excluded.
// The draft's direct/global WebSocket constructor rule is retained as well.
//
// Known blind spots: aliases/indirect calls, computed non-literal properties,
// Bun globals (Bun.spawn/file/$), process.binding, eval/new Function, URL imports
// (including data:/file:/http:), package-import maps (#), import.meta.resolve and
// require.resolve, transitive dependencies and other unlisted modules. No resolver,
// scope/type analysis or URL policy: a locally shadowed fetch/require is
// conservatively treated by spelling.
// Non-literal import()/require() is DIFFERENT from a blind spot: it is seen but
// cannot be classified, and produces a failing unverifiable diagnostic finding.

import { lstat, readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import ts from "typescript";

export const SOURCE_EXTENSIONS = new Set([".mjs", ".js", ".cjs", ".mts", ".cts", ".ts", ".tsx", ".jsx"]);

// These are MODULE ROOTS: every subpath and its node: alias is forbidden.
export const FORBIDDEN_NATIVE_MODULES = new Map([
  ["fs", "filesystem"],
  ["child_process", "process"],
  ["http", "network"],
  ["https", "network"],
  ["http2", "network"],
  ["net", "network"],
  ["tls", "network"],
  ["dgram", "network"],
  ["dns", "network"],
  ["worker_threads", "process"],
  ["cluster", "process"],
  ["vm", "code-execution"],
  ["module", "code-loading"],
  ["inspector", "process"],
  ["v8", "process"],
  ["process", "process"],
  ["os", "host"],
  ["tty", "host"],
  ["readline", "host"],
  ["sqlite", "filesystem"],
  ["bun", "runtime"],
]);

// Explicit HTTP/network client package roots (including all their subpaths).
export const FORBIDDEN_PACKAGES = new Set([
  "axios", "node-fetch", "got", "undici", "ky", "superagent", "request",
  "ws", "socket.io-client", "cross-fetch", "isomorphic-fetch",
]);
const GLOBAL_OBJECTS = new Set(["globalThis", "window", "self", "global"]);
const ADMIN_FETCH_FILES = new Set([
  "drama_studio/admin-ui/app.mjs",
  "drama_studio/admin-ui/owner-episodes.mjs",
  "story_video/admin-ui/app.mjs",
  "ugc_commerce/admin-ui/app.mjs",
]);
const LEGACY_FILE = "legacy/story_video/index-v2.mjs";

function scriptKindFor(file) {
  if (/\.tsx$/i.test(file)) return ts.ScriptKind.TSX;
  if (/\.jsx$/i.test(file)) return ts.ScriptKind.JSX;
  if (/\.(?:ts|mts|cts)$/i.test(file)) return ts.ScriptKind.TS;
  return ts.ScriptKind.JS;
}

function literalText(node) {
  return node && (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) ? node.text : null;
}

export function classifySpecifier(raw) {
  const native = raw.startsWith("node:");
  // Do not trim or resolve: module specifiers are exact parser-decoded strings.
  if (!native && (raw.startsWith(".") || raw.startsWith("/") || raw.startsWith("#") || /^[a-z][a-z0-9+.-]*:/i.test(raw))) {
    return null;
  }
  const name = native ? raw.slice(5) : raw;
  const parts = name.split("/");
  const root = parts[0].startsWith("@") ? parts.slice(0, 2).join("/") : parts[0];
  if (FORBIDDEN_NATIVE_MODULES.has(root)) {
    return { specifier: raw, capability: FORBIDDEN_NATIVE_MODULES.get(root) };
  }
  if (!native && FORBIDDEN_PACKAGES.has(root)) return { specifier: raw, capability: "http-client" };
  return null;
}

function bareFetchName(callee) {
  if (ts.isIdentifier(callee) && callee.text === "fetch") return "fetch";
  if (!(ts.isPropertyAccessExpression(callee) || ts.isElementAccessExpression(callee))) return null;
  if (!ts.isIdentifier(callee.expression) || !GLOBAL_OBJECTS.has(callee.expression.text)) return null;
  const member = ts.isPropertyAccessExpression(callee) ? callee.name.text : literalText(callee.argumentExpression);
  return member === "fetch" ? `${callee.expression.text}.fetch` : null;
}

function globalConstructorName(expression, name) {
  if (ts.isIdentifier(expression) && expression.text === name) return name;
  if (ts.isPropertyAccessExpression(expression) && ts.isIdentifier(expression.expression) &&
      GLOBAL_OBJECTS.has(expression.expression.text) && expression.name.text === name) {
    return `${expression.expression.text}.${name}`;
  }
  return null;
}

/** Positions are 1-based; module findings anchor the specifier, calls the call. */
export function scanSource(text, fileName) {
  const source = ts.createSourceFile(fileName, text, ts.ScriptTarget.Latest, true, scriptKindFor(fileName));
  const findings = [];
  const position = (offset) => {
    const { line, character } = source.getLineAndCharacterOfPosition(offset);
    return { line: line + 1, column: character + 1 };
  };
  const diagnostics = source.parseDiagnostics.map((diagnostic) => ({
    ...position(diagnostic.start ?? 0),
    rule: "parse-error",
    code: diagnostic.code,
    message: ts.flattenDiagnosticMessageText(diagnostic.messageText, "\n"),
  }));
  const report = (node, rule, specifier, kind, message) => {
    findings.push({ ...position(node.getStart(source)), rule, specifier, kind, message });
  };
  const reportSpecifier = (node, kind) => {
    const specifier = literalText(node);
    if (specifier === null) {
      report(node, "unverifiable-dynamic-specifier", null, kind, "module specifier is not a literal; cannot classify statically");
      return;
    }
    const verdict = classifySpecifier(specifier);
    if (verdict) report(node, "forbidden-module", specifier, kind, `forbidden ${verdict.capability} module: ${specifier}`);
  };
  function visit(node) {
    if (ts.isImportDeclaration(node)) {
      reportSpecifier(node.moduleSpecifier, "static-import");
    } else if (ts.isExportDeclaration(node) && node.moduleSpecifier) {
      reportSpecifier(node.moduleSpecifier, "reexport");
    } else if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference) && node.moduleReference.expression) {
      reportSpecifier(node.moduleReference.expression, "import-equals");
    } else if (ts.isCallExpression(node)) {
      const callee = node.expression;
      const dynamicImport = callee.kind === ts.SyntaxKind.ImportKeyword;
      const requireCall = ts.isIdentifier(callee) && callee.text === "require";
      if (dynamicImport || requireCall) {
        const argument = node.arguments[0];
        const kind = dynamicImport ? "dynamic-import" : "require";
        if (literalText(argument) === null) {
          report(node, "unverifiable-dynamic-specifier", null, kind, `${kind} specifier is not a literal; cannot classify statically`);
        } else {
          reportSpecifier(argument, kind);
        }
      } else {
        const name = bareFetchName(callee);
        if (name) report(node, "bare-fetch", name, "fetch-call", `must not call ${name}() directly`);
      }
    } else if (ts.isNewExpression(node)) {
      const name = globalConstructorName(node.expression, "WebSocket");
      if (name) report(node, "forbidden-global", name, "constructor", `must not construct ${name} directly`);
    }
    ts.forEachChild(node, visit); // Including unreachable branches; never evaluate source.
  }
  visit(source);
  return { findings, diagnostics };
}

function isTestFile(relative) {
  const parts = relative.split("/");
  return parts.slice(0, -1).includes("test") || /\.test\.mjs$/i.test(parts.at(-1));
}

async function exists(file) {
  try {
    await lstat(file); // Any manifest presence (even invalid or a symlink) revokes legacy allowance.
    return true;
  } catch (error) {
    if (error.code === "ENOENT") return false;
    throw error;
  }
}

async function adminContext(root, packageId) {
  let text;
  try {
    text = await readFile(path.join(root, packageId, "package.json"), "utf8");
  } catch (error) {
    if (error.code === "ENOENT") return false;
    throw error;
  }
  let doc;
  try {
    doc = JSON.parse(text);
  } catch {
    return false; // Invalid/missing context cannot grant an exemption.
  }
  const runs = doc?.zaneScenePackage?.adminRuns;
  return runs?.enabled === true && runs.uiEntry === "admin-ui/index.html";
}

async function walk(dir, relative, files, diagnostics) {
  const entries = await readdir(dir, { withFileTypes: true });
  for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    const absolute = path.join(dir, entry.name);
    const next = relative ? `${relative}/${entry.name}` : entry.name;
    if (entry.isDirectory()) {
      await walk(absolute, next, files, diagnostics);
    } else if (entry.isFile() && SOURCE_EXTENSIONS.has(path.extname(entry.name).toLowerCase())) {
      files.push({ absolute, relative: next });
    } else if (entry.isSymbolicLink()) {
      diagnostics.push({ file: next, rule: "scan-error", message: "symlinks are not followed; source coverage cannot be verified" });
    }
  }
}

/** JSON also covers missing roots, empty scans, parse errors and read failures. */
export async function scanRoot(root) {
  const report = {
    root,
    scannedFiles: [],
    skippedFiles: [],
    skippedTestFiles: 0,
    rawFindings: [],
    exemptions: [],
    violations: [],
    diagnostics: [],
  };
  try {
    const files = [];
    await walk(root, "", files, report.diagnostics);
    const adminPackages = new Set();
    // Manifests only validate these fixed exceptions, NEVER determine scan scope.
    for (const packageId of ["drama_studio", "story_video", "ugc_commerce"]) {
      if (await adminContext(root, packageId)) adminPackages.add(packageId);
    }
    const archived = !(await exists(path.join(root, "legacy", "package.json"))) &&
      !(await exists(path.join(root, "legacy", "story_video", "package.json")));
    let legacyExempted = false;
    for (const file of files) {
      if (isTestFile(file.relative)) {
        report.skippedFiles.push(file.relative);
        continue;
      }
      report.scannedFiles.push(file.relative);
      const text = await readFile(file.absolute, "utf8");
      const { findings, diagnostics } = scanSource(text, file.relative);
      report.diagnostics.push(...diagnostics.map((diagnostic) => ({ file: file.relative, ...diagnostic })));
      for (const finding of findings) {
        const entry = { file: file.relative, ...finding };
        report.rawFindings.push(entry);
        let reason;
        if (ADMIN_FETCH_FILES.has(file.relative) && adminPackages.has(file.relative.split("/")[0]) &&
            finding.rule === "bare-fetch" && finding.specifier === "fetch") {
          // Browser assets confirmed by backend read_admin_ui_asset; file-level
          // allowance only, not proof of same-origin URLs or safety of requests.
          reason = "explicit browser UI file with enabled admin-ui/index.html manifest";
        } else if (file.relative === LEGACY_FILE && archived && !legacyExempted &&
                   finding.rule === "forbidden-module" && finding.kind === "static-import" &&
                   finding.specifier === "node:fs/promises" && finding.line === 1) {
          legacyExempted = true;
          reason = "single first-line archived v2 static import; neither legacy manifest exists";
        }
        if (reason) report.exemptions.push({ ...entry, reason });
        else report.violations.push(entry);
      }
    }
  } catch (error) {
    report.diagnostics.push({ rule: "scan-error", message: error?.message ?? String(error) });
  }
  report.skippedTestFiles = report.skippedFiles.length;
  if (!report.scannedFiles.length) report.diagnostics.push({ rule: "empty-scan", message: "no non-test JS/TS source scanned" });
  report.scannedFiles.sort();
  report.skippedFiles.sort();
  const order = (a, b) => (a.file ?? "").localeCompare(b.file ?? "") ||
    (a.line ?? 0) - (b.line ?? 0) || (a.column ?? 0) - (b.column ?? 0) || a.rule.localeCompare(b.rule);
  for (const entries of [report.rawFindings, report.exemptions, report.violations, report.diagnostics]) entries.sort(order);
  return report;
}

async function main(argv) {
  let root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "scene-packages");
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--root" && argv[i + 1] && !argv[i + 1].startsWith("--")) {
      root = path.resolve(argv[++i]);
    } else if (argv[i] === "--help" || argv[i] === "-h") {
      console.log("usage: bun scripts/scene-package-import-gate.mjs [--root <scene-packages-dir>]");
      return 0;
    } else {
      console.log(JSON.stringify({ diagnostics: [{ rule: "argument-error", message: `unknown or incomplete argument: ${argv[i]}` }] }));
      return 2;
    }
  }
  const report = await scanRoot(root);
  process.stdout.write(`${JSON.stringify(report, null, 2)}\n`);
  if (report.diagnostics.length) return 2;
  return report.violations.length ? 1 : 0;
}

if (import.meta.main) process.exitCode = await main(process.argv.slice(2));
