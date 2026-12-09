import { isProduction, databaseFile, localDirectory, port, host, publicUserPort, allowLanIngress } from "./config.js";

const operationId = process.env.ZANE_UPGRADE_OPERATION_ID;
if (operationId && !/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(operationId)) throw new Error("Invalid upgrade operation ID");
if (isProduction && operationId) {
  const { validatePublicListener } = await import("./security/publicEntry.js");
  validatePublicListener(host, port, publicUserPort, allowLanIngress);
  const { startCandidate } = await import("./runtime/candidateBoot.js");
  await startCandidate({ databaseFile, dataDirectory: localDirectory, host, port, operationId, releaseId: process.env.ZANE_RELEASE_ID },
    async handoff => (await import("./workbenchServer.js")).startWorkbench(handoff));
} else {
  await (await import("./workbenchServer.js")).startWorkbench();
}
