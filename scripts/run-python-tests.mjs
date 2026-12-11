// Python runners are part of the production execution surface. Discover their
// unittest files with the same bounded, fail-closed behavior as the Node suite
// instead of relying on an operator to remember a separate command.
import { spawnSync } from "node:child_process";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const python = process.env.ZANE_PYTHON
  ?? (process.platform === "win32"
    ? "D:\\project\\comfyui\\new\\ComfyUI\\.venv\\Scripts\\python.exe"
    : "python3");
const result = spawnSync(python, ["-B", "-m", "unittest", "discover", "-s", "scripts", "-p", "test_*.py", "-v"], {
  cwd: root,
  stdio: "inherit",
  env: process.env,
  shell: false,
});
if (result.error) {
  console.error("无法启动 Python 测试解释器：" + result.error.message);
  process.exit(1);
}
process.exitCode = result.status ?? 1;
