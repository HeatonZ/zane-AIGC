// Single-source AI contract doctor: delegates to backend.contracts.ai_doctor.
// No dist-server, MCP client transport or live server is needed.
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const python = process.env.ZANE_PYTHON ?? "python3";
const result = spawnSync(python, ["-B", "-m", "backend.contracts.ai_doctor", "--root", root], {
  cwd: root,
  stdio: "inherit",
  env: process.env,
});
if (result.error) {
  console.error("无法启动 Python 诊断解释器：" + result.error.message);
  process.exit(1);
}
process.exitCode = result.status ?? 1;
