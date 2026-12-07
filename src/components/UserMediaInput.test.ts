import assert from "node:assert/strict";
import test from "node:test";
import { readFile } from "node:fs/promises";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import UserMediaInput from "./UserMediaInput";

test("新客户端不开放素材库：媒体输入只有上传，没有素材库入口或选择器", async () => {
  const [mediaInput, portal, accessApi] = await Promise.all([
    "src/components/UserMediaInput.tsx", "src/features/UserPortal.tsx", "src/lib/accessApi.ts",
  ].map(path => readFile(path, "utf8")));
  for (const text of [mediaInput, portal]) {
    assert.doesNotMatch(text, /我的素材库/);
    assert.doesNotMatch(text, /从(自己的)?素材库选择/);
  }
  // 选择器组件与它的数据源一并移除，避免留下死代码或半开的入口。
  assert.doesNotMatch(mediaInput, /OwnAssetPicker|listOwnAssets|user-asset-picker/);
  assert.doesNotMatch(portal, /onSelect=\{reference/);
  assert.doesNotMatch(accessApi, /listOwnAssets/);
  // 上传仍然保留：媒体输入的唯一入口。
  assert.match(mediaInput, /type="file" accept=\{acceptByKind\[kind\]\} multiple=\{multiple\}/);
  assert.match(mediaInput, /上传文件/);
});

test("参考图输入支持四张缩略卡、删除入口和上传中禁用状态", () => {
  const value = [1, 2, 3, 4].map(index => ({
    assetId: `asset-${index}`,
    assetVersion: 1,
    assetName: `参考图 ${index}.png`,
  }));
  const common = {
    label: "参考图",
    kind: "image" as const,
    multiple: true,
    value,
    userId: "user-test",
    onUpload: () => {},
    onMove: () => {},
    onRemove: () => {},
    onClear: () => {},
  };
  const html = renderToStaticMarkup(createElement(UserMediaInput, {
    ...common,
    disabled: false,
    uploading: false,
  }));
  assert.equal((html.match(/class="user-media-card"/g) ?? []).length, 4);
  assert.equal((html.match(/class="user-media-preview user-media-preview-image"/g) ?? []).length, 4);
  assert.equal((html.match(/class="user-media-remove"/g) ?? []).length, 4);
  assert.match(html, /上传文件/);
  assert.match(html, /已添加 4 个图片/);

  const uploading = renderToStaticMarkup(createElement(UserMediaInput, {
    ...common,
    disabled: true,
    uploading: true,
    uploadProgress: { completed: 1, total: 4 },
  }));
  assert.match(uploading, /正在上传图片 2\/4…/);
  assert.match(uploading, /上传中/);
  assert.match(uploading, /disabled=""/);
});

test("参考图输入在空态、单选和四张状态都保留删除或排序入口", () => {
  const reference = (index: number) => ({
    assetId: `asset-${index}`,
    assetVersion: 1,
    assetName: `参考图 ${index}.png`,
  });
  const render = (value: unknown[]) => renderToStaticMarkup(createElement(UserMediaInput, {
    label: "参考图",
    kind: "image",
    multiple: true,
    value,
    userId: "user-test",
    disabled: false,
    uploading: false,
    onUpload: () => {},
    onMove: () => {},
    onRemove: () => {},
    onClear: () => {},
  }));

  const empty = render([]);
  assert.match(empty, /尚未添加图片/);
  assert.doesNotMatch(empty, /class="user-media-card"/);
  assert.doesNotMatch(empty, /清除全部/);

  const one = render([reference(1)]);
  assert.equal((one.match(/class="user-media-card"/g) ?? []).length, 1);
  assert.equal((one.match(/aria-label="移除参考图 1\.png"/g) ?? []).length, 1);
  assert.equal((one.match(/aria-label="上移参考图 1\.png"/g) ?? []).length, 1);
  assert.equal((one.match(/aria-label="下移参考图 1\.png"/g) ?? []).length, 1);
  assert.doesNotMatch(one, /清除全部/);

  const four = render([1, 2, 3, 4].map(reference));
  assert.equal((four.match(/class="user-media-card"/g) ?? []).length, 4);
  assert.equal((four.match(/class="user-media-remove"/g) ?? []).length, 4);
  assert.match(four, /清除全部/);
});
