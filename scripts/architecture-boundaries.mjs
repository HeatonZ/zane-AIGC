import path from "node:path";
import ts from "typescript";

const browserStorage = new Set(["localStorage", "sessionStorage", "indexedDB"]);
const storageEntryPoints = new Set([
  "src/App.tsx",
  "src/features/SystemFeedback.tsx",
  "src/features/UserPortal.tsx",
  "src/lib/assetWriteRecovery.ts",
]);

function anyModuleSpecifier(node) {
  if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) return node.moduleSpecifier;
  if (ts.isImportEqualsDeclaration(node) && ts.isExternalModuleReference(node.moduleReference)) return node.moduleReference.expression;
  if (ts.isImportTypeNode(node) && ts.isLiteralTypeNode(node.argument) && ts.isStringLiteralLike(node.argument.literal)) return node.argument.literal;
  if (ts.isCallExpression(node) && (node.expression.kind === ts.SyntaxKind.ImportKeyword
    || (ts.isIdentifier(node.expression) && node.expression.text === "require"))) return node.arguments[0];
}

/** Browser storage remains an explicit boundary; all business state lives in the Python backend. */
export function architectureViolations(file, text) {
  if (/\.test\.tsx?$/.test(file)) return [];
  const browser = file.startsWith("src/");
  const source = ts.createSourceFile(file, text, ts.ScriptTarget.Latest, true);
  const violations = [];
  function visit(node) {
    if (browser) {
      const spec = anyModuleSpecifier(node);
      if (spec && ts.isStringLiteralLike(spec) && spec.text.startsWith(".")) {
        const target = path.posix.normalize(path.posix.join(path.posix.dirname(file), spec.text));
        if (target === "backend" || target.startsWith("backend/") || target === "server" || target.startsWith("server/")) {
          const { line, character } = source.getLineAndCharacterOfPosition(spec.getStart(source));
          violations.push(`${file}:${line + 1}:${character + 1}: Browser source must use the src/lib/contracts API, not backend internals`);
        }
      }
      const storage = ts.isIdentifier(node) ? node.text :
        ts.isElementAccessExpression(node) && ts.isStringLiteralLike(node.argumentExpression) ? node.argumentExpression.text : undefined;
      if (browserStorage.has(storage) && (storage !== "localStorage" || !storageEntryPoints.has(file))) {
        const { line, character } = source.getLineAndCharacterOfPosition(node.getStart(source));
        violations.push(`${file}:${line + 1}:${character + 1}: Use the backend API or an existing receipt recovery entry point instead of ${storage}`);
      }
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  return violations;
}
