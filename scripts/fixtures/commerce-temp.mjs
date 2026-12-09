import { mkdtemp, realpath, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

const prefix = "zane-commerce-ai-";

export async function createCommerceTemp(parent = os.tmpdir()) {
  // Windows runners can expose TEMP under an 8.3 alias. Give the real server
  // a canonical fixture path, not an alias that its archive checks must reject.
  const boundary = await realpath(parent);
  const directory = await mkdtemp(path.join(boundary, prefix));
  return {
    directory,
    async cleanup() {
      const target = await realpath(directory);
      if (target !== directory || path.dirname(target) !== boundary || !path.basename(target).startsWith(prefix)) {
        throw new Error("Unsafe temporary cleanup target");
      }
      await rm(target, { recursive: true, force: true });
    },
  };
}
