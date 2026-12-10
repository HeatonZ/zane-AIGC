import concurrently from "concurrently";

const terminal = process.stdin.isTTY === true;
const { commands, result } = concurrently([
  { name: "api", command: "tsx watch --exclude server/api/bottleneckReportHandler.ts server/index.ts --dev-hot-bottleneck" },
  { name: "web", command: "bun --bun ./node_modules/vite/bin/vite.js", raw: terminal },
], { killOthersOn: ["success", "failure"] });
// Only interactive Vite inherits the keyboard. tsx treats any input as a request to restart the API.
for (const command of commands) command.stdin?.end();
try { await result; } catch { process.exitCode = 1; }
