import assert from "node:assert/strict";
import { test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { listOwnVideos, ownVideo } from "../lib/ownVideo";
import OwnVideoResults from "./OwnVideoResults";

const sceneId = "scene_3a95a9cb-ed5e-468f-aac9-59b670b1f979";
const runId = "25000000-0000-4000-8000-000000000002";
const prompt = "First <Picture 1>\n原文 <script>alert(1)</script>";

function fixture(shape: "new" | "legacy" = "new") {
  const video = { __zaneRuntime: "media", mediaKind: "video", items: [
    { kind: "video", filename: "clip.mp4", locator: { type: "url", value: "/api/v1/runs/" + runId + "/media/clip.mp4" } },
  ] };
  const promptStep = shape === "new"
    ? { id: "h3_rewrite", capabilityId: "core.llm" }
    : { id: "normalized_prompt", capabilityId: "core.code" };
  const ports = [
    { key: "result", id: "select_video_output", port: "result", type: "video_list", value: video, capabilityId: "core.code" },
    { key: "normalized_prompt", id: promptStep.id, port: "prompt", type: "text", value: prompt, capabilityId: promptStep.capabilityId },
  ];
  return {
    runId, sceneId, status: "completed", ownerUserId: "owner", packageRunId: null, createdAt: "2026-12-14T00:00:00Z",
    inputValues: { prompt: "not-the-input" }, snapshot: { prompt: "not-the-snapshot" },
    workflow: {
      sceneId, steps: ports.map(p => ({ id: p.id, capabilityId: p.capabilityId, outputs: [{ key: p.port, type: p.type }] })),
      outputs: ports.map(p => ({ key: p.key, type: p.type, sourceRef: "step." + p.id + ".outputs." + p.port })),
    },
    steps: ports.map(p => ({ stepId: p.id, status: "completed", outputs: { [p.port]: p.value } })),
    outputs: ports.map(p => ({ key: p.id, value: { [p.port]: structuredClone(p.value), extra: "not-the-system-prompt" } })),
  };
}

test("本人作品按场景读取：先显示可下载的视频，再展示可复制的纯文本；不依赖旧版 progress", async () => {
  const previous = globalThis.fetch;
  const controller = new AbortController();
  try {
    globalThis.fetch = (async (path: string, init: RequestInit) => {
      assert.equal(path, "/api/v1/self/runs?sceneId=" + sceneId + "&status=completed&cursor=a%26b");
      assert.equal(new Headers(init.headers).get("X-Zane-Actor"), "owner");
      assert.equal(init.credentials, "same-origin");
      assert.equal(init.signal, controller.signal);
      return Response.json({ items: [fixture(), { ...fixture(), ownerUserId: "other" }], hasMore: true, nextCursor: "next" });
    }) as unknown as typeof fetch;
    const { videos, next } = await listOwnVideos("owner", controller.signal, "a&b");
    assert.equal(next, "next");
    assert.equal(videos.length, 1);
    assert.equal(videos[0].prompt, prompt);
    const html = renderToStaticMarkup(createElement(OwnVideoResults, { userId: "owner", selected: videos[0] }));
    const url = "/api/v1/self/runs/" + runId + "/media/clip.mp4";
    assert.ok(html.includes(url) && html.indexOf(url) < html.indexOf("H3 视频提示词"));
    assert.match(html, /download="clip\.mp4"/);
    assert.match(html, /<details[^>]* open/);
    assert.match(html, /First &lt;Picture 1&gt;\n原文 &lt;script&gt;/);
    assert.match(html, /复制提示词/);
    assert.doesNotMatch(html, /not-the-|<script>|\/api\/v1\/runs\//);
  } finally { globalThis.fetch = previous; }
});

test("新旧快照的提示词来源都能读取本人作品", () => {
  for (const shape of ["new", "legacy"] as const) {
    assert.equal(ownVideo(fixture(shape), "owner")?.prompt, prompt);
  }
});

test("跨账号、服务包内部任务、未完成任务、历史无声明及非唯一来源不展示", () => {
  for (const delta of [{ ownerUserId: "other" }, { packageRunId: "child" }, { sceneId: "other" },
    { status: "running" }, { workflow: {} }, { steps: null }, { runId: "../other" }]) {
    assert.equal(ownVideo({ ...fixture(), ...delta }, "owner"), undefined);
  }
  const sharedMutations = [
    (r: ReturnType<typeof fixture>) => { r.workflow.outputs[1].sourceRef = "step.skill.outputs.text"; },
    (r: ReturnType<typeof fixture>) => { r.workflow.outputs.push(r.workflow.outputs[1]); },
    (r: ReturnType<typeof fixture>) => { r.steps[1].status = "failed"; },
    (r: ReturnType<typeof fixture>) => { r.outputs.push(r.outputs[1]); },
  ];
  for (const shape of ["new", "legacy"] as const) {
    for (const mutate of sharedMutations) {
      const run = fixture(shape);
      mutate(run);
      assert.equal(ownVideo(run, "owner"), undefined);
    }
  }
  // capabilityId 与步骤形状强绑定，不能混搭。
  const newWrong = fixture("new");
  newWrong.workflow.steps[1].capabilityId = "core.code";
  assert.equal(ownVideo(newWrong, "owner"), undefined);
  const legacyWrong = fixture("legacy");
  legacyWrong.workflow.steps[1].capabilityId = "core.llm";
  assert.equal(ownVideo(legacyWrong, "owner"), undefined);
  // sourceRef 旧/新互不接受。
  const newLegacyRef = fixture("new");
  newLegacyRef.workflow.outputs[1].sourceRef = "step.normalized_prompt.outputs.prompt";
  assert.equal(ownVideo(newLegacyRef, "owner"), undefined);
  const legacyNewRef = fixture("legacy");
  legacyNewRef.workflow.outputs[1].sourceRef = "step.h3_rewrite.outputs.prompt";
  assert.equal(ownVideo(legacyNewRef, "owner"), undefined);
});

test("不同运行媒体、外链或路径不进入视频控件；文本不一致仍保留视频", () => {
  for (const url of ["https://external.test/clip.mp4", "/api/v1/runs/other/media/clip.mp4", "../clip.mp4"]) {
    const run = fixture();
    const video = run.steps[0].outputs.result;
    assert.ok(typeof video === "object");
    video.items[0].locator.value = url;
    assert.equal(ownVideo(run, "owner"), undefined);
  }
  const run = fixture();
  run.steps[1].outputs.prompt = "conflict";
  const selected = ownVideo(run, "owner");
  assert.ok(selected?.url && !selected.prompt);
  const html = renderToStaticMarkup(createElement(OwnVideoResults, { userId: "owner", selected }));
  assert.match(html, /clip\.mp4/);
  assert.doesNotMatch(html, /conflict|First|not-the-|复制提示词/);
});
