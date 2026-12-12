import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const python = process.env.ZANE_PYTHON || (process.platform === "win32" ? "python" : "python3");
const args = ["-B", "-m", "backend.contracts.ai_docs", "--root", root];
if (process.argv.includes("--check")) args.push("--check");
const result = spawnSync(python, args, { cwd: root, stdio: "inherit" });
if (result.error) {
  console.error("AI contract export needs a Python interpreter (set ZANE_PYTHON):", result.error.message);
  process.exit(1);
}
process.exitCode = result.status ?? 1;
