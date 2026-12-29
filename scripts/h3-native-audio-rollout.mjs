#!/usr/bin/env bun
// H3 native-audio scene rollout. Dry-run never calls the admin API: it reads a
// saved scene snapshot from --snapshot and prints the transformed workflow.
// Only --apply (revision-CAS PATCH) and --apply --publish touch the admin API.
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { isDeepStrictEqual } from "node:util";
import { transformH3NativeAudioScene } from "../examples/scenes/h3-native-audio-publication.mjs";

function localAdminUrl(value) {
  let base;
  try { base = new URL(value); } catch { throw new Error("API 地址无效"); }
  if (base.protocol !== "http:" || !["127.0.0.1", "localhost", "[::1]"].includes(base.hostname)
    || base.username || base.password || base.pathname !== "/" || base.search || base.hash) {
    throw new Error("仅允许本机 HTTP 管理端，不接受 URL 内凭据或远端地址");
  }
  return base.origin;
}

function requireRevision(value) {
  if (!Number.isSafeInteger(value) || value < 1) throw new Error("必须显式提供正整数 --expected-revision");
}

export async function runH3NativeAudioRollout(options) {
  const {
    fetchImpl = globalThis.fetch,
    transformSnapshot = transformH3NativeAudioScene,
    apiUrl = "http://127.0.0.1:8799",
    token,
    sceneId,
    expectedRevision,
    apply = false,
    publish = false,
    publicationId,
    snapshot,
    log = console.log,
  } = options;
  if (publish && !apply) throw new Error("--publish 只能与 --apply 同时使用");
  if (publish && !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(publicationId || ""))) {
    throw new Error("--publish 必须提供预先保存的唯一 UUID --publication-id");
  }

  if (!apply) {
    if (!snapshot || typeof snapshot !== "object") throw new Error("dry-run 需要 --snapshot 本地场景快照，不调用管理端");
    const next = transformSnapshot(structuredClone(snapshot));
    log(JSON.stringify(next.workflow));
    return { mode: "dry-run", applied: false, published: false, workflow: next.workflow };
  }

  if (typeof fetchImpl !== "function" || !token || !sceneId) throw new Error("缺少本地管理凭据或目标场景");
  requireRevision(expectedRevision);
  const endpoint = localAdminUrl(apiUrl);
  const request = async (method, path, body) => {
    const response = await fetchImpl(endpoint + path, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      ...(body ? { body: JSON.stringify(body) } : {}),
    });
    if (!response.ok) {
      let code = "";
      try { const parsed = await response.json(); code = typeof parsed?.code === "string" ? parsed.code : ""; } catch { /* no payload needed */ }
      const error = new Error(`管理端 ${method} 失败：HTTP ${response.status}${code && /^[A-Z0-9_]{2,64}$/.test(code) ? ` ${code}` : ""}`);
      error.status = response.status;
      throw error;
    }
    return response.json();
  };
  const scenePath = `/api/v1/scenes/${encodeURIComponent(sceneId)}`;
  const current = await request("GET", scenePath);
  if (current.sceneId !== sceneId || current.draft?.workflow?.sceneId !== sceneId) throw new Error("场景身份不匹配");
  if (current.revision !== expectedRevision) throw new Error(`revision 已变化：期望 ${expectedRevision}，实际 ${current.revision}；停止，不自动重试`);
  const next = transformSnapshot(structuredClone(current.draft));
  const updated = await request("PATCH", scenePath, { revision: expectedRevision, scene: next.scene, workflow: next.workflow });
  if (updated.sceneId !== sceneId || !Number.isSafeInteger(updated.revision) || updated.revision === expectedRevision) {
    throw new Error("更新回执缺少新的 revision；停止，不发布");
  }
  if (!isDeepStrictEqual(updated.draft?.workflow, next.workflow) || !isDeepStrictEqual(updated.draft?.scene, next.scene)) {
    throw new Error("更新回执正文与候选不一致；停止，不发布");
  }
  const summary = { mode: "apply", sceneId, expectedRevision, applied: true, revision: updated.revision, published: false };
  log(JSON.stringify({ stage: "updated", revision: updated.revision, contentHash: updated.contentHash }));
  if (!publish) return summary;

  const published = await request("POST", `${scenePath}/publish`, { revision: updated.revision, publicationId });
  if (published.created !== true || !published.version || !Number.isInteger(published.version.version)
    || published.version.publicationId !== publicationId
    || !isDeepStrictEqual(published.version.snapshot?.workflow, updated.draft.workflow)
    || !isDeepStrictEqual(published.version.snapshot?.scene, updated.draft.scene)) {
    throw new Error("发布回执不符合候选或未创建；停止并人工核对，不自动重发");
  }
  log(JSON.stringify({ stage: "published", revision: updated.revision, version: published.version.version, publicationId }));
  return { ...summary, published: true, version: published.version.version, publicationId };
}

export function parseH3NativeAudioRolloutArgs(argv) {
  const result = { apiUrl: "http://127.0.0.1:8799", apply: false, publish: false };
  const valueFlags = new Set(["--api-url", "--scene-id", "--expected-revision", "--publication-id", "--snapshot"]);
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index];
    if (arg === "--apply") result.apply = true;
    else if (arg === "--publish") result.publish = true;
    else if (valueFlags.has(arg) && index + 1 < argv.length) {
      result[arg.slice(2).replace(/-([a-z])/g, (_, char) => char.toUpperCase())] = argv[++index];
    } else throw new Error(`未知或不完整参数：${arg}`);
  }
  result.expectedRevision = Number(result.expectedRevision);
  return result;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    const args = parseH3NativeAudioRolloutArgs(process.argv.slice(2));
    const snapshot = args.snapshot ? JSON.parse(readFileSync(args.snapshot, "utf8")) : undefined;
    await runH3NativeAudioRollout({ ...args, snapshot, token: process.env.ZANE_ADMIN_TOKEN });
  } catch (error) {
    console.error(String(error.message || error));
    process.exitCode = 1;
  }
}
