import path from "node:path";
import ts from "typescript";

const browserStorage = new Set(["localStorage", "sessionStorage", "indexedDB"]);
const localStorageEntryPoints = new Set([
  "src/App.tsx",
  "src/features/SystemFeedback.tsx",
  "src/features/UserPortal.tsx",
  "src/lib/assetWriteRecovery.ts",
]);
const sqliteEntryPoints = new Set(["server/storage/sqliteStore.ts", "server/runtime/productionUpdater.ts"]);
const sqliteDrivers = new Set(["node:sqlite", "sqlite3", "better-sqlite3", "bun:sqlite", "sql.js"]);

function isTypeOnly(node) {
  if (ts.isImportDeclaration(node)) {
    const clause = node.importClause;
    if (!clause) return false;
    if (clause.isTypeOnly) return true;
    const bindings = clause.namedBindings;
    return !clause.name && bindings && ts.isNamedImports(bindings) && bindings.elements.length > 0
      && bindings.elements.every(element => element.isTypeOnly);
  }
  if (!ts.isExportDeclaration(node)) return false;
  const clause = node.exportClause;
  return node.isTypeOnly || Boolean(clause && ts.isNamedExports(clause) && clause.elements.length > 0
    && clause.elements.every(element => element.isTypeOnly));
}

function anyModuleSpecifier(node) {
  if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier) {
    return node.moduleSpecifier;
  }
  if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) {
    return node.moduleReference.expression;
  }
  if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument) && ts.isStringLiteralLike(node.argument.literal)) {
    return node.argument.literal;
  }
  if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
    || (ts.isIdentifier(node.expression) && node.expression.text === "require"))) return node.arguments[0];
}

function runtimeImport(node) {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) {
    return isTypeOnly(node) ? undefined : node.moduleSpecifier;
  }
  if (ts.isImportEqualsDeclaration(node) && !node.isTypeOnly && ts.isExternalModuleReference(node.moduleReference)) {
    return node.moduleReference.expression;
  }
  if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
    || (ts.isIdentifier(node.expression) && node.expression.text === "require"))) return node.arguments[0];
}

export function architectureViolations(file, text) {
  if (/\.test\.tsx?$/.test(file) || file.startsWith("server/testing/")) return [];
  const browser = file.startsWith("src/");
  const mcp = file.startsWith("server/mcp/");
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  const violations = [];
  function report(node, message) {
    const { line, character } = source.getLineAndCharacterOfPosition(node.getStart(source));
    violations.push(`${file}:${line + 1}:${character + 1}: ${message}`);
  }
  function visit(node) {
    if (browser) {
      const anySpec = anyModuleSpecifier(node);
      if (anySpec && ts.isStringLiteralLike(anySpec) && anySpec.text.startsWith(".")) {
        const target = path.posix.normalize(path.posix.join(path.posix.dirname(file), anySpec.text));
        if (target === "server" || target.startsWith("server/")) {
          report(anySpec, "Browser source files must not import from server/; use src/lib/contracts/");
        }
      }
      const storage = ts.isIdentifier(node) ? node.text :
        ts.isElementAccessExpression(node) && ts.isStringLiteralLike(node.argumentExpression) ? node.argumentExpression.text : undefined;
      if (browserStorage.has(storage) && (storage !== "localStorage" || !localStorageEntryPoints.has(file))) {
        report(node, `Use the server API or an existing receipt recovery entry point instead of ${storage}`);
      }
    }
    const specifier = runtimeImport(node);
    if (specifier && ts.isStringLiteralLike(specifier)) {
      if (sqliteDrivers.has(specifier.text) && !sqliteEntryPoints.has(file)) {
        report(specifier, "Open SQLite through the existing server storage boundary");
      }
      if (mcp && specifier.text.startsWith(".")) {
        const target = path.posix.normalize(path.posix.join(path.posix.dirname(file), specifier.text));
        if (/^server\/(?:api|storage|services|execution|capabilities)(?:\/|$)/.test(target)) {
          report(specifier, "MCP business operations must go through WorkbenchHttpClient");
        }
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  return violations;
}
