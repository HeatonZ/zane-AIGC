import { generateUuidV4 } from "./ids";

/**
 * `crypto.randomUUID` is only available in secure contexts (https or
 * localhost). When the workbench is served over plain http to a LAN address,
 * the global exists but `randomUUID` is missing, which used to crash the whole
 * app shell on first render. Install a standards-shaped fallback backed by
 * `generateUuidV4()` (direct entropy source) so every direct
 * `crypto.randomUUID()` call site works over LAN http too. The fallback must
 * NOT call `createId()`: that helper delegates back to `crypto.randomUUID()`
 * when present and would recurse infinitely once the polyfill is installed.
 *
 * Idempotent: repeated installs are no-ops once a `randomUUID` function exists.
 */
export function installUuidPolyfill(): void {
  const cryptoObject = globalThis.crypto;
  if (!cryptoObject || typeof cryptoObject.randomUUID === "function") return;
  try {
    Object.defineProperty(cryptoObject, "randomUUID", {
      configurable: true,
      writable: true,
      value: () => generateUuidV4(),
    });
  } catch {
    // Some runtimes expose a non-configurable crypto object. Nothing else to
    // do here: callers that need an id can still use createId() directly.
  }
}
