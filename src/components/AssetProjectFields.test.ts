import assert from "node:assert/strict";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import AssetBrowser from "./AssetBrowser";
import AssetMetadataFields from "./AssetMetadataFields";

test("素材项目筛选与输入使用语义化DOM控件", () => {
  const browser = renderToStaticMarkup(createElement(AssetBrowser, {}));
  assert.match(browser, /<select[^>]*aria-label="按项目筛选"/);
  assert.match(browser, /<option value="" selected="">全部项目<\/option>/);
  const metadata = renderToStaticMarkup(createElement(AssetMetadataFields, {
    value: { name: "x", category: "material", description: "", group: "", project: "", tags: "" },
    kind: "image", externalSuggestions: ["颜域"], onChange: () => {},
  }));
  assert.match(metadata, /maxLength="160"/);
  assert.match(metadata, /placeholder="如：漫剧-司马光砸缸 \/ 颜域 \/ 不限题材"/);
  assert.match(metadata, /list="asset-project-suggestions"/);
  assert.match(metadata, /<datalist id="asset-project-suggestions"><option value="颜域"><\/option><\/datalist>|<datalist id="asset-project-suggestions"><option value="颜域"\/><\/datalist>/);
});
