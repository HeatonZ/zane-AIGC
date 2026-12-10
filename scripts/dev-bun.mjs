import concurrently from "concurrently";

const terminal = process.stdin.isTTY === true;
const { commands, result } = concurrently([
  { name: "api", command: "tsx watch --exclude server/api/bottleneckReportHandler.ts server/index.ts --dev-hot-bottleneck" },
  { name: "web", command: "bun --bun ./node_modules/vite/bin/vite.js" },
], { raw: terminal, killOthersOn: ["success", "failure"] });
// A non-terminal pipe may remain open forever (IDE task runners on Windows). Neither child needs its input.
if (!terminal) for (const command of commands) command.stdin?.end();
try { await result; } catch { process.exitCode = 1; }
