import { useState, type ReactNode } from "react";
import type { AssetSource } from "../lib/contracts/domainTypes";
import type { JsonValue } from "../types";
import { isRunMediaRecord, runOutputMediaItems } from "../lib/runMedia";
import { isProtectedMediaUrl, ProtectedMediaPreview, type UserMediaKind } from "./UserMediaInput";
import MediaDownloadButton from "./MediaDownloadButton";

const keyLabels: Record<string, string> = {
  assetId: "素材 ID", assetVersion: "素材版本", assetName: "素材名称", filename: "文件名", file: "文件",
  name: "名称", title: "标题", description: "说明", status: "状态", url: "地址", source: "来源",
  prompt: "提示词", text: "文本", content: "内容", value: "值", type: "类型", id: "ID",
  index: "序号", duration: "时长", durationMs: "时长（毫秒）", width: "宽度", height: "高度",
  createdAt: "创建时间", updatedAt: "更新时间", error: "错误", warnings: "提示", items: "项目",
  runId: "运行 ID", sourceRunId: "来源运行 ID", sceneId: "场景 ID", versionId: "发布版本 ID", stepId: "步骤 ID",
  outputKey: "输出字段", reviewId: "确认 ID", message: "消息", action: "操作", at: "时间", feedback: "反馈",
  outputs: "输出", originalOutputs: "原始输出", editedOutputs: "修改后输出",
  shots: "分镜", result: "结果", reply: "模型回复", request: "请求内容", seed: "随机种子", size: "尺寸",
  audio: "音频", frames: "帧数", references: "参考素材", refs: "参考素材", mode: "模式", seconds: "秒数",
  cuts: "镜头", definition: "说明", retention: "保留要点", label: "标签", analysis: "分析", kind: "类型",
  locator: "位置", media: "媒体", summary: "摘要", subject_definitions: "主体定义", camera: "镜头",
  negative: "反向提示词", negative_prompt: "反向提示词", speech: "对白", sound: "音效", dialogue: "对白",
  resolution: "分辨率", ratio: "画幅", fps: "帧率", total_seconds: "总时长（秒）", word_count: "字数",
  characters: "角色", location: "场景地点", visual_style: "视觉风格", continuity: "连贯性",
  reference_usage: "参考素材用法", scene_description: "场景描述", subject: "主体", action_description: "动作",
};

/** 把字段名转成可读标签；运行详情里的标签优先用显式标签，缺失时落到这里。 */
export function labelForKey(key: string) {
  return keyLabels[key] ?? key.replaceAll(/([a-z0-9])([A-Z])/g, "$1 $2").replaceAll(/[_.-]+/g, " ");
}

function parseStructuredString(value: unknown, type?: string): unknown {
  if (typeof value !== "string") return value;
  const trimmed = value.trim();
  if (type !== "json" && !trimmed.startsWith("{") && !trimmed.startsWith("[")) return value;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (type === "json") return parsed;
    // 只在整段字符串确实是对象/数组时展开；数字、字符串等标量仍按原文显示。
    return parsed !== null && typeof parsed === "object" ? parsed : value;
  } catch { return value; }
}

function isMediaType(type?: string) {
  return /^(image|video|audio)(_list)?$/.test(type ?? "");
}

function MediaValue({ value, type, source, mediaUserId }: { value: unknown; type?: string; source?: Omit<AssetSource, "mediaIndex">; mediaUserId?: string }): ReactNode {
  const media = runOutputMediaItems(value as JsonValue, isMediaType(type) ? type : undefined, source);
  if (!media.length) return isMediaType(type) ? <span className="run-value-empty">暂无可预览媒体</span> : null;
  return <div className="run-value-media">{media.map((item, index) => <figure key={`${item.url}:${item.mediaIndex}:${index}`}>
    {isProtectedMediaUrl(item.url) ? <ProtectedMediaPreview url={item.url} kind={(item.isVideo ? "video" : item.isAudio ? "audio" : "image") as UserMediaKind} userId={mediaUserId} label={item.filename || `${item.isVideo ? "视频" : item.isAudio ? "音频" : "图片"} ${index + 1}`} />
      : item.isVideo ? <video src={item.url} controls preload="metadata" aria-label={item.filename || `视频 ${index + 1}`} /> : item.isAudio ? <audio src={item.url} controls preload="metadata" aria-label={item.filename || `音频 ${index + 1}`} /> : <a href={item.url} target="_blank" rel="noreferrer"><img src={item.url} alt={item.filename || `图片 ${index + 1}`} loading="lazy" /></a>}
    <figcaption>{item.filename && <span>{item.filename}</span>}<MediaDownloadButton url={item.url} filename={item.filename} kind={item.isVideo ? "video" : item.isAudio ? "audio" : "image"} fallback={source?.outputKey ?? "媒体"} index={index} /></figcaption>
  </figure>)}</div>;
}

const COLLAPSE_CHARS = 900;
const COLLAPSE_LINES = 14;

/** 长文本默认折叠，按真实换行显示；不用内滚动框，避免内容被藏在看不见的地方。 */
function TextBlock({ text, decodeEscapes = false }: { text: string; decodeEscapes?: boolean }) {
  const [expanded, setExpanded] = useState(false);
  // 只有在字符串来自被再次解析的 JSON（双重转义）时才还原字面量换行，普通文本与 Windows 路径原样显示。
  const looksLikeWindowsPath = /^[A-Za-z]:[\\/]/.test(text);
  const readable = decodeEscapes && !looksLikeWindowsPath && text.includes("\\n") ? text.replaceAll("\\r\\n", "\n").replaceAll("\\n", "\n") : text;
  const lines = readable.split("\n");
  const collapsible = readable.length > COLLAPSE_CHARS || lines.length > COLLAPSE_LINES;
  if (!collapsible) return <span className="run-value-text">{readable}</span>;
  let preview = readable.slice(0, COLLAPSE_CHARS);
  const previewLines = preview.split("\n");
  if (previewLines.length > COLLAPSE_LINES) preview = previewLines.slice(0, COLLAPSE_LINES - 2).join("\n");
  return <span className="run-value-text run-value-text-long">
    <span className="run-value-text-preview">{expanded ? readable : preview + (preview.length < readable.length ? "…" : "")}</span>
    <button type="button" className="run-value-toggle" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}>{expanded ? "收起" : `展开全文（${readable.length} 字）`}</button>
  </span>;
}
function scalar(value: unknown, decodeEscapes: boolean): ReactNode {
  if (value === undefined) return "未提供";
  if (value === null) return "空值";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (typeof value === "string") return <TextBlock text={value} decodeEscapes={decodeEscapes} />;
  if (typeof value === "number") return String(value);
  return String(value);
}

function ValueNode({ value, depth = 0, source, mediaUserId, fromJson = false }: { value: unknown; depth?: number; source?: Omit<AssetSource, "mediaIndex">; mediaUserId?: string; fromJson?: boolean }): ReactNode {
  const structured = typeof value === "string" ? parseStructuredString(value) : value;
  if (structured !== value) return <ValueNode value={structured} depth={depth} source={source} mediaUserId={mediaUserId} fromJson />;
  // 可预览媒体优先；但「判断得出是媒体叶子」与「渲染得出图」是两件事。认成媒体却拿不到任何
  // 可预览地址时（例如只剩展示名的固定素材引用）继续往下按原始字段渲染，而不是整块空白。
  const isMediaLeaf = isRunMediaRecord(value as JsonValue) || (typeof value === "string" && runOutputMediaItems(value, undefined, source).length > 0);
  if (isMediaLeaf && runOutputMediaItems(value as JsonValue, undefined, source).length) {
    return <MediaValue value={value as JsonValue} source={source} mediaUserId={mediaUserId} />;
  }
  if (Array.isArray(value)) {
    if (!value.length) return <span className="run-value-empty">暂无项目</span>;
    return <div className="run-value-array">
      <small className="run-value-count">共 {value.length} 项</small>
      <ol>{value.map((item, index) => <li key={index}><ValueNode value={item} depth={depth + 1} source={source} mediaUserId={mediaUserId} fromJson={fromJson} /></li>)}</ol>
    </div>;
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>);
    if (!entries.length) return <span className="run-value-empty">暂无字段</span>;
    return <dl className={`run-value-object${depth ? " nested" : ""}`}>
      {entries.map(([key, item]) => <div key={key}><dt>{labelForKey(key)}</dt><dd><ValueNode value={item} depth={depth + 1} source={source} mediaUserId={mediaUserId} fromJson={fromJson} /></dd></div>)}
    </dl>;
  }
  return scalar(value, fromJson);
}

/** Render structured run data as labeled fields and lists instead of a JSON dump. */
export default function RunValueView({ value, type, source, mediaUserId, className = "" }: { value: unknown; type?: string; source?: Omit<AssetSource, "mediaIndex">; mediaUserId?: string; className?: string }) {
  const parsed = parseStructuredString(value, type);
  if (isMediaType(type)) return <div className={`run-value-view${className ? ` ${className}` : ""}`}><MediaValue value={parsed as JsonValue} type={type} source={source} mediaUserId={mediaUserId} /></div>;
  return <div className={`run-value-view${className ? ` ${className}` : ""}`}><ValueNode value={parsed} source={source} mediaUserId={mediaUserId} fromJson={parsed !== value} /></div>;
}
