import { describe, expect, test } from "bun:test";
import { createId, generateUuidV4 } from "./ids";
import { installUuidPolyfill } from "./uuidPolyfill";

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

/** Replace globalThis.crypto for the duration of fn, then restore it exactly. */
function withCrypto(value: Crypto | undefined, fn: () => void): void {
  const original = Object.getOwnPropertyDescriptor(globalThis, "crypto");
  try {
    Object.defineProperty(globalThis, "crypto", { configurable: true, writable: true, value });
    fn();
  } finally {
    if (original) Object.defineProperty(globalThis, "crypto", original);
    else delete (globalThis as { crypto?: Crypto }).crypto;
  }
}

/** A LAN-http-like crypto: getRandomValues works, randomUUID is absent. */
function fakeCryptoWithoutRandomUUID() {
  let seed = 0;
  let calls = 0;
  const cryptoObj = {
    getRandomValues(buf: Uint8Array) {
      calls += 1;
      for (let i = 0; i < buf.length; i += 1) buf[i] = (seed++ * 37 + 11) & 0xff;
      return buf;
    },
  } as unknown as Crypto;
  return { cryptoObj, entropyCalls: () => calls };
}

describe("installUuidPolyfill — LAN http (no native randomUUID)", () => {
  test("installs a working randomUUID that consumes entropy and returns distinct v4 ids", () => {
    const { cryptoObj, entropyCalls } = fakeCryptoWithoutRandomUUID();
    withCrypto(cryptoObj, () => {
      expect(typeof globalThis.crypto.randomUUID).not.toBe("function");
      installUuidPolyfill();
      expect(typeof globalThis.crypto.randomUUID).toBe("function");

      const a = globalThis.crypto.randomUUID();
      const b = globalThis.crypto.randomUUID();
      expect(UUID_V4.test(a)).toBe(true);
      expect(UUID_V4.test(b)).toBe(true);
      expect(a).not.toBe(b);
      // Decisive: a polyfill that delegates to createId() would recurse and
      // never reach the entropy source. Two ids must mean >= 2 entropy draws.
      expect(entropyCalls()).toBeGreaterThanOrEqual(2);
    });
  });

  test("installed randomUUID does not recurse via createId()", () => {
    const { cryptoObj } = fakeCryptoWithoutRandomUUID();
    withCrypto(cryptoObj, () => {
      installUuidPolyfill();
      // If the polyfill called createId(), this throws RangeError (stack
      // overflow) because createId() sees randomUUID and calls it back.
      expect(() => globalThis.crypto.randomUUID()).not.toThrow();
      expect(UUID_V4.test(createId())).toBe(true);
    });
  });

  test("is idempotent and never overwrites a native randomUUID", () => {
    const native = () => "native-uuid" as `${string}-${string}-${string}-${string}-${string}`;
    const cryptoObj = { randomUUID: native, getRandomValues: () => undefined } as unknown as Crypto;
    withCrypto(cryptoObj, () => {
      installUuidPolyfill();
      installUuidPolyfill();
      expect(globalThis.crypto.randomUUID).toBe(native);
    });
  });

  test("repeated installs on a polyfilled crypto keep a single working function", () => {
    const { cryptoObj, entropyCalls } = fakeCryptoWithoutRandomUUID();
    withCrypto(cryptoObj, () => {
      installUuidPolyfill();
      const first = globalThis.crypto.randomUUID;
      installUuidPolyfill();
      expect(globalThis.crypto.randomUUID).toBe(first);
      expect(UUID_V4.test(globalThis.crypto.randomUUID())).toBe(true);
      expect(entropyCalls()).toBeGreaterThanOrEqual(1);
    });
  });
});

describe("createId / generateUuidV4 fallback entropy branches", () => {
  test("generateUuidV4 returns valid v4 with only getRandomValues", () => {
    const { cryptoObj } = fakeCryptoWithoutRandomUUID();
    withCrypto(cryptoObj, () => expect(UUID_V4.test(generateUuidV4())).toBe(true));
  });

  test("generateUuidV4 returns valid v4 with no crypto at all", () => {
    withCrypto(undefined, () => expect(UUID_V4.test(generateUuidV4())).toBe(true));
  });

  test("installUuidPolyfill is a safe no-op when crypto is absent", () => {
    withCrypto(undefined, () => expect(() => installUuidPolyfill()).not.toThrow());
  });
});
