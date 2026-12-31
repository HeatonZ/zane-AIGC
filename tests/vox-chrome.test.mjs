import assert from "node:assert/strict";
import { describe, test } from "bun:test";
import {
  DEFAULT_VOX_CHROME,
  VOX_AI_BADGE_TEXT,
  resolveVoxChrome,
} from "../backend/domains/packages/vox_templates/vox_chrome.ts";

describe("vox 4.12 top-level chrome resolver", () => {
  test("absent chrome keeps legacy header + inline badge", () => {
    assert.deepEqual(resolveVoxChrome(undefined), {header: true, footer: true, badge: "inline"});
    assert.deepEqual(resolveVoxChrome({}), DEFAULT_VOX_CHROME);
    assert.equal(VOX_AI_BADGE_TEXT, "AI 生成 · 故事虚构");
  });

  test("header:false drops the header layer and the badge unless badge is given", () => {
    assert.deepEqual(resolveVoxChrome({header: false}), {header: false, footer: true, badge: "none"});
    assert.deepEqual(resolveVoxChrome({header: false, badge: "corner"}), {
      header: false,
      footer: true,
      badge: "corner",
    });
    assert.deepEqual(resolveVoxChrome({header: false, badge: "inline"}), {
      header: false,
      footer: true,
      badge: "inline",
    });
  });

  test("footer is accepted (reserved) and defaults to true", () => {
    assert.equal(resolveVoxChrome({footer: false}).footer, false);
    assert.equal(resolveVoxChrome({footer: "no"}).footer, true);
  });

  test("badge modes pass through; unknown values fall back to the header default", () => {
    assert.equal(resolveVoxChrome({badge: "none"}).badge, "none");
    assert.equal(resolveVoxChrome({badge: "corner"}).badge, "corner");
    assert.equal(resolveVoxChrome({badge: "badge"}).badge, "inline");
    assert.equal(resolveVoxChrome({header: false, badge: "badge"}).badge, "none");
  });

  test("non-object / malformed chrome falls back to defaults instead of throwing", () => {
    for (const raw of [null, true, 3, "chrome", [], ["inline"]]) {
      assert.deepEqual(resolveVoxChrome(raw), DEFAULT_VOX_CHROME);
    }
    assert.deepEqual(resolveVoxChrome({header: "yes", footer: 0, badge: 7}), DEFAULT_VOX_CHROME);
  });
});
