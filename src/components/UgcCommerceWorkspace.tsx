import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Download, Film, History, Lock, Music, Play, Plus, RefreshCw, Sparkles, Subtitles, Trash2, Upload, User, Package, Zap } from "lucide-react";
import type { ServiceRunSummary } from "../features/user-portal/types";
import { serviceStageLabel } from "../features/user-portal/types";
import { thumbUrl } from "../lib/mediaPreview";
import "../styles/ugc-commerce-workspace.css";

interface MediaLike {
  url?: string;
  previewUrl?: string;
  assetId?: string;
  assetVersion?: number;
}

interface CreatorSummary {
  creatorId: string;
  name: string;
  appearance?: string;
  personaNote?: string;
  anchorCount?: number;
  activeAnchorId?: string | null;
  activeAnchorPreview?: string;
  hasVoice?: boolean;
  voiceMode?: string;
  voiceDesign?: string;
  voicePreview?: string;
  updatedAt?: string;
}

interface CreatorDoc {
  creatorId: string;
  name: string;
  appearance?: string;
  personaNote?: string;
  anchorTakes?: Array<{ takeId: string; image?: MediaLike | string; source?: string; createdAt?: string }>;
  activeAnchorId?: string | null;
  voice?: {
    referenceAudio?: MediaLike | string | null;
    voiceDesign?: string;
    sampleText?: string;
  };
}

interface ProductSummary {
  productId: string;
  name: string;
  brand?: string;
  appearanceLock?: string;
  negativeConstraints?: string;
  featureChecklist?: string[];
  category?: string;
  sellingPoints?: string[];
  refCount?: number;
  primaryImagePreview?: string;
  videoNos?: string[];
  videoCount?: number;
  updatedAt?: string;
}

interface GenerationInputMeta {
  model?: string;
  prompt?: string;
  firstFrame?: string;
  lastFrame?: string;
  refImages?: string[];
  params?: Record<string, unknown>;
}

interface ProductDoc {
  productId: string;
  name: string;
  brand?: string;
  category?: string;
  appearanceLock?: string;
  negativeConstraints?: string;
  featureChecklist?: string[];
  sellingPoints?: string[];
  referenceImages?: Array<MediaLike | string>;
  anchorTakes?: Array<{
    takeId: string;
    image?: MediaLike | string;
    angle?: string;
    angleLabel?: string;
    source?: string;
    prompt?: string;
    generationInput?: GenerationInputMeta;
    createdAt?: string;
  }>;
  videoNos?: string[];
}

interface VideoSummary {
  videoKey: string;
  productId: string;
  productName?: string;
  videoNo: string;
  title?: string;
  creatorId?: string;
  creatorName?: string;
  hookAngle?: string;
  ratio?: string;
  targetSeconds?: number;
  plannedSeconds?: number;
  mergedDurationSeconds?: number | null;
  clipCount?: number;
  keyframeCount?: number;
  completedClipCount?: number;
  hasBgm?: boolean;
  bgmEnabled?: boolean;
  bgmTakeCount?: number;
  subtitleEnabled?: boolean;
  mergedFile?: MediaLike | string | null;
  mergedAt?: string | null;
  updatedAt?: string;
}

interface ClipDoc {
  clipId: string;
  durationSeconds?: number;
  shotType?: string;
  visualBrief?: string;
  spokenLine?: string;
  subtitleText?: string;
  audioMode?: string;
  keyframeTakes?: Array<{
    takeId: string;
    image?: MediaLike | string;
    prompt?: string;
    qaCheck?: {
      passed?: boolean;
      mode?: string;
      attempts?: number;
      checklist?: string[];
      items?: Array<{ feature: string; passed: boolean; note?: string }>;
      issues?: string[];
      checkedAt?: string;
    } | null;
    generationInput?: GenerationInputMeta;
    createdAt?: string;
  }>;
  activeKeyframeTakeId?: string | null;
  lastFrameImage?: MediaLike | string | null;
  takes?: Array<{
    takeId: string;
    video?: MediaLike | string;
    durationSeconds?: number;
    prompt?: string;
    refWeight?: string;
    generationInput?: GenerationInputMeta;
    createdAt?: string;
    postprocMode?: "both" | "upscale" | "interpolate";
    isUpscaled?: boolean;
    isInterpolated?: boolean;
    upscaledFrom?: string;
    targetFps?: number;
  }>;
  activeTakeId?: string | null;
}

interface BgmTakeDoc {
  takeId: string;
  audio?: MediaLike | string;
  prompt?: string;
  stylePreset?: string;
  durationSeconds?: number;
  source?: string;
  createdAt?: string;
}

interface VideoDoc {
  productId: string;
  videoNo: string;
  title?: string;
  creatorId?: string;
  hookAngle?: string;
  setting?: string;
  ratio?: string;
  outputResolution?: string;
  refWeight?: string;
  mergedResolution?: {
    resolution?: string;
    label?: string;
    width?: number;
    height?: number;
  } | null;
  mergedPostproc?: {
    interpolate60fps?: boolean;
    upscale2k?: boolean;
  } | null;
  targetSeconds?: number;
  clipOrder?: string[];
  clips?: Record<string, ClipDoc>;
  bgm?: BgmTakeDoc | null;
  bgmTakes?: BgmTakeDoc[];
  activeBgmId?: string | null;
  bgmEnabled?: boolean;
  bgmVolume?: number;
  subtitleConfig?: {
    enabled?: boolean;
    size?: string;
    position?: string;
    yPercent?: number | null;
    align?: string;
    lineHeight?: number;
    maxLines?: number;
    maxChars?: number;
    style?: string;
    color?: string;
    borderW?: number;
    box?: boolean;
  };
  mergedFile?: MediaLike | string | null;
  mergedClips?: string[];
  mergedAt?: string | null;
  mergedDurationSeconds?: number | null;
  mergedQc?: { probe?: { durationSec?: number } } | null;
  mergedUpscaled?: {
    mode?: "both" | "upscale" | "interpolate";
    isUpscaled?: boolean;
    isInterpolated?: boolean;
    targetFps?: number;
    trimFrames?: number;
    at?: string;
  } | null;
}

interface SummaryDoc {
  creators?: Record<string, CreatorSummary>;
  products?: Record<string, ProductSummary>;
  videos?: Record<string, VideoSummary>;
  updatedAt?: string;
}

const STANDARD_RES_TABLE: Record<string, Array<{ value: string; label: string; dims: string; note: string }>> = {
  "9:16": [
    { value: "480p", label: "480P", dims: "480×854", note: "流畅预览" },
    { value: "720p", label: "720P", dims: "720×1280", note: "标清交付" },
    { value: "1080p", label: "1080P", dims: "1080×1920", note: "全高清，推荐" },
    { value: "2k", label: "2K", dims: "1440×2560", note: "超清母版" },
  ],
  "16:9": [
    { value: "480p", label: "480P", dims: "854×480", note: "流畅预览" },
    { value: "720p", label: "720P", dims: "1280×720", note: "标清交付" },
    { value: "1080p", label: "1080P", dims: "1920×1080", note: "全高清，推荐" },
    { value: "2k", label: "2K", dims: "2560×1440", note: "超清母版" },
  ],
  "1:1": [
    { value: "480p", label: "480P", dims: "480×480", note: "流畅预览" },
    { value: "720p", label: "720P", dims: "720×720", note: "标清交付" },
    { value: "1080p", label: "1080P", dims: "1080×1080", note: "全高清，推荐" },
    { value: "2k", label: "2K", dims: "1440×1440", note: "超清母版" },
  ],
  "3:4": [
    { value: "480p", label: "480P", dims: "480×640", note: "流畅预览" },
    { value: "720p", label: "720P", dims: "720×960", note: "标清交付" },
    { value: "1080p", label: "1080P", dims: "1080×1440", note: "全高清，推荐" },
    { value: "2k", label: "2K", dims: "1440×1920", note: "超清母版" },
  ],
};

function getResolutionOptions(ratio?: string) {
  return STANDARD_RES_TABLE[String(ratio || "9:16").trim()] || STANDARD_RES_TABLE["9:16"];
}

function normalizeUiResolution(raw?: string) {
  const v = String(raw || "").trim().toLowerCase();
  if (v === "480p" || v === "720p" || v === "1080p" || v === "2k") return v;
  return "1080p";
}

function mediaUrl(item: MediaLike | string | null | undefined): string {
  if (!item) return "";
  if (typeof item === "string") return item.trim();
  if (item.previewUrl) return item.previewUrl;
  if (item.url) return item.url;
  if (item.assetId && item.assetVersion) {
    return `/api/v1/assets/${encodeURIComponent(item.assetId)}/versions/${item.assetVersion}/content`;
  }
  return "";
}

function formatSrtTime(sec: number): string {
  const safe = Math.max(0, Number.isFinite(sec) ? sec : 0);
  const h = Math.floor(safe / 3600);
  const m = Math.floor((safe % 3600) / 60);
  const s = Math.floor(safe % 60);
  const ms = Math.round((safe - Math.floor(safe)) * 1000);
  const pad = (n: number, len = 2) => String(n).padStart(len, "0");
  return `${pad(h)}:${pad(m)}:${pad(s)},${pad(ms, 3)}`;
}

function buildSrtText(clips: Array<{ clipId: string; durationSeconds?: number; text: string }>): string {
  let cursor = 0;
  const blocks: string[] = [];
  let idx = 1;
  for (const c of clips) {
    const dur = Math.max(1, Number(c.durationSeconds || 5));
    const text = c.text.trim();
    if (text) {
      blocks.push(`${idx}\n${formatSrtTime(cursor)} --> ${formatSrtTime(cursor + dur)}\n${text}`);
      idx += 1;
    }
    cursor += dur;
  }
  return blocks.join("\n\n") + (blocks.length ? "\n" : "");
}

function formatTime(iso?: string | null): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  } catch {
    return iso;
  }
}

export interface PendingReceiptItem {
  packageId: string;
  operation: "submit" | "create_episode" | "run_segment" | "select_take" | "run_stage";
  runId: string;
}

export interface UgcCommerceWorkspaceProps {
  title: string;
  badge?: string;
  accountBar?: ReactNode;
  packageRuns: ServiceRunSummary[];
  busy: boolean;
  packagePricing?: {
    base?: number;
    items?: Record<string, { unit?: string; credits?: number }>;
  };
  pendingReceipts?: PendingReceiptItem[];
  checkingReceiptIds?: string[];
  onReconcileReceipt?: (item: PendingReceiptItem) => Promise<unknown>;
  onReleaseReceipt?: (item: PendingReceiptItem) => Promise<unknown>;
  readState: <T>(key: string) => Promise<{ key: string; value: T | null; revision: number }>;
  runAction: (action: string, inputValues: Record<string, unknown>, label?: string) => Promise<boolean>;
  uploadFiles: (kind: "image" | "audio", files: File[]) => Promise<unknown[]>;
  onRefreshRuns: () => Promise<void>;
  renderRunGallery: (packageRunId: string) => ReactNode;
}

export function UgcCommerceWorkspace({
  title,
  badge = "UGC VIDEO STUDIO",
  accountBar,
  packageRuns,
  busy,
  packagePricing,
  pendingReceipts = [],
  checkingReceiptIds = [],
  onReconcileReceipt,
  onReleaseReceipt,
  readState,
  runAction,
  uploadFiles,
  onRefreshRuns,
  renderRunGallery,
}: UgcCommerceWorkspaceProps) {
  const [topTab, setTopTab] = useState<"products" | "creators">("products");
  const [productSubTab, setProductSubTab] = useState<"produce" | "bgm" | "subtitles" | "history">("produce");
  const [summary, setSummary] = useState<SummaryDoc>({});
  const [loading, setLoading] = useState(true);
  const [localNotice, setLocalNotice] = useState("");
  const [localError, setLocalError] = useState("");
  const [actionBusy, setActionBusy] = useState("");
  const [savingAction, setSavingAction] = useState("");
  const [mergedVideoDuration, setMergedVideoDuration] = useState<number | null>(null);
  const [batchClipStates, setBatchClipStates] = useState<Record<string, { status: "queued" | "running" | "retrying" | "done" | "failed"; error?: string }>>({});
  // Selections
  const [creatorSearch, setCreatorSearch] = useState("");
  const [productSearch, setProductSearch] = useState("");
  const [selectedCreatorKey, setSelectedCreatorKey] = useState("");
  const [creatingCreator, setCreatingCreator] = useState(false);
  const [selectedProductKey, setSelectedProductKey] = useState("");
  const [creatingProduct, setCreatingProduct] = useState(false);
  const [editingProduct, setEditingProduct] = useState(false);
  const [selectedVideoKey, setSelectedVideoKey] = useState("");
  const [creatingVideo, setCreatingVideo] = useState(false);

  // Loaded full docs
  const [creatorDoc, setCreatorDoc] = useState<CreatorDoc | null>(null);
  const [productDoc, setProductDoc] = useState<ProductDoc | null>(null);
  const [videoDoc, setVideoDoc] = useState<VideoDoc | null>(null);

  // Creator form
  const [cId, setCId] = useState("");
  const [cName, setCName] = useState("");
  const [cAppearance, setCAppearance] = useState("");
  const [cNote, setCNote] = useState("");
  const [cVoiceDesign, setCVoiceDesign] = useState("");
  const [cVoiceSample, setCVoiceSample] = useState("");
  const [cAnchorUploads, setCAnchorUploads] = useState<unknown[]>([]);
  const [cVoiceUploads, setCVoiceUploads] = useState<unknown[]>([]);

  // Product form
  const [pId, setPId] = useState("");
  const [pName, setPName] = useState("");
  const [pBrand, setPBrand] = useState("");
  const [pCategory, setPCategory] = useState("");
  const [pLock, setPLock] = useState("");
  const [pNegativeConstraints, setPNegativeConstraints] = useState("");
  const [pFeatureChecklist, setPFeatureChecklist] = useState("");
  const [pSellingPoints, setPSellingPoints] = useState("");
  const [pImageUploads, setPImageUploads] = useState<unknown[]>([]);
  const [pAnchorNotes, setPAnchorNotes] = useState("");
  const [selectedAnchorIds, setSelectedAnchorIds] = useState<string[]>([]);
  // Video form (create / edit)
  const [vNo, setVNo] = useState("v01");
  const [vTitle, setVTitle] = useState("");
  const [vCreatorId, setVCreatorId] = useState("");
  const [vHook, setVHook] = useState("");
  const [vSetting, setVSetting] = useState("");
  const [vRatio, setVRatio] = useState("9:16");
  const [vTargetSec, setVTargetSec] = useState(24);
  const [vResolution, setVResolution] = useState("1080p");
  const [vRefWeight, setVRefWeight] = useState("high");
  const [vClipsJson, setVClipsJson] = useState("");
  const [postprocInterpolate, setPostprocInterpolate] = useState(false);
  const [postprocUpscale, setPostprocUpscale] = useState(false);
  const [vPostprocMode, setVPostprocMode] = useState<"both" | "upscale" | "interpolate">("both");
  const [vPostprocFps, setVPostprocFps] = useState(30);
  // BGM form
  const [bgmEnabled, setBgmEnabled] = useState(true);
  const [bgmVolume, setBgmVolume] = useState(0.2);
  const [bgmStyle, setBgmStyle] = useState("upbeat_acoustic");
  const [bgmPrompt, setBgmPrompt] = useState("");
  const [bgmUploadUrl, setBgmUploadUrl] = useState("");
  const [bgmUploadedAudio, setBgmUploadedAudio] = useState<unknown[]>([]);
  // Subtitles form
  const [subEnabled, setSubEnabled] = useState(true);
  const [subSize, setSubSize] = useState("large");
  const [subCustomPx, setSubCustomPx] = useState(54);
  const [subPosition, setSubPosition] = useState("bottom");
  const [subYPercent, setSubYPercent] = useState(84);
  const [subAlign, setSubAlign] = useState<"center" | "left" | "right">("center");
  const [subLineHeight, setSubLineHeight] = useState(1.06);
  const [subMaxLines, setSubMaxLines] = useState(2);
  const [subMaxChars, setSubMaxChars] = useState(16);
  const [subStyle, setSubStyle] = useState("bold_outline");
  const [subColor, setSubColor] = useState("#FFFFFF");
  const [subBorderW, setSubBorderW] = useState(4);
  const [subBox, setSubBox] = useState(false);
  const [clipSubs, setClipSubs] = useState<Record<string, string>>({});
  // History filter & expanded run
  const [historyFilter, setHistoryFilter] = useState<"all" | "running" | "completed" | "failed">("all");
  const [expandedRunId, setExpandedRunId] = useState("");
  const [historyLimit, setHistoryLimit] = useState(15);
  const [activeVideoKey, setActiveVideoKey] = useState("");
  const [liteMode, setLiteMode] = useState(false);
  const toggleLiteMode = useCallback(() => {
    setLiteMode(prev => {
      const next = !prev;
      if (next) setActiveVideoKey("");
      return next;
    });
  }, []);
  const batchRunningRef = useRef(false);
  const batchInitialCountsRef = useRef<Record<string, number>>({});
  const videoLoadSeqRef = useRef(0);

  const creatorsList = useMemo(() => {
    const entries = Object.entries(summary.creators || {});
    entries.sort((a, b) => String(b[1]?.updatedAt || "").localeCompare(String(a[1]?.updatedAt || "")));
    const q = creatorSearch.trim().toLowerCase();
    if (!q) return entries;
    return entries.filter(([, c]) =>
      `${c.creatorId} ${c.name} ${c.appearance || ""}`.toLowerCase().includes(q),
    );
  }, [summary.creators, creatorSearch]);

  const productsList = useMemo(() => {
    const entries = Object.entries(summary.products || {});
    entries.sort((a, b) => String(b[1]?.updatedAt || "").localeCompare(String(a[1]?.updatedAt || "")));
    const q = productSearch.trim().toLowerCase();
    if (!q) return entries;
    return entries.filter(([, p]) =>
      `${p.productId} ${p.name} ${p.brand || ""} ${p.category || ""}`.toLowerCase().includes(q),
    );
  }, [summary.products, productSearch]);

  const selectedProductSummary = selectedProductKey ? summary.products?.[selectedProductKey] : undefined;

  const productVideos = useMemo(() => {
    if (!selectedProductSummary) return [];
    return Object.entries(summary.videos || {})
      .filter(([, v]) => v.productId === selectedProductSummary.productId)
      .sort((a, b) => String(a[1].videoNo || "").localeCompare(String(b[1].videoNo || "")));
  }, [summary.videos, selectedProductSummary]);

  const refreshSummary = useCallback(async () => {
    setLoading(true);
    try {
      const res = await readState<SummaryDoc>("summary");
      const next = res.value || {};
      setSummary(next);
      setSelectedProductKey(prev => {
        if (prev && next.products?.[prev]) return prev;
        return Object.keys(next.products || {})[0] || "";
      });
      setSelectedCreatorKey(prev => {
        if (prev && next.creators?.[prev]) return prev;
        return Object.keys(next.creators || {})[0] || "";
      });
    } catch (e) {
      setLocalError((e as Error).message || "读取工作区状态失败");
    } finally {
      setLoading(false);
    }
  }, [readState]);

  useEffect(() => {
    void refreshSummary();
  }, [refreshSummary]);
  // Load selected creator full doc
  useEffect(() => {
    setCreatorDoc(null);
    if (!selectedCreatorKey || creatingCreator) {
      return;
    }
    let alive = true;
    void readState<CreatorDoc>(selectedCreatorKey).then(res => {
      if (!alive) return;
      const doc = res.value;
      setCreatorDoc(doc);
      if (doc) {
        setCId(doc.creatorId || "");
        setCName(doc.name || "");
        setCAppearance(doc.appearance || "");
        setCNote(doc.personaNote || "");
        setCVoiceDesign(doc.voice?.voiceDesign || "");
        setCVoiceSample(doc.voice?.sampleText || "");
        setCAnchorUploads([]);
        setCVoiceUploads([]);
      }
    }).catch(() => { /* ignore */ });
    return () => { alive = false; };
  }, [selectedCreatorKey, creatingCreator, readState]);
  // Load selected product full doc & pick default video
  useEffect(() => {
    // 切换商品时立刻清空旧商品预览与勾选状态，彻底避免短暂闪现上一个商品的图。
    setProductDoc(null);
    setSelectedAnchorIds([]);
    if (!selectedProductKey || creatingProduct) {
      return;
    }
    let alive = true;
    void readState<ProductDoc>(selectedProductKey).then(res => {
      if (!alive) return;
      const doc = res.value;
      setProductDoc(doc);
      if (doc) {
        setPId(doc.productId || "");
        setPName(doc.name || "");
        setPBrand(doc.brand || "");
        setPCategory(doc.category || "");
        setPLock(doc.appearanceLock || "");
        setPNegativeConstraints(doc.negativeConstraints || "");
        setPFeatureChecklist((doc.featureChecklist || []).join("\n"));
        setPSellingPoints((doc.sellingPoints || []).join("\n"));
        setPImageUploads([]);
      }
    }).catch(() => { /* ignore */ });
    return () => { alive = false; };
  }, [selectedProductKey, creatingProduct, readState]);
  useEffect(() => {
    if (!productVideos.length) {
      setSelectedVideoKey("");
      return;
    }
    setSelectedVideoKey(prev => (prev && productVideos.some(([k]) => k === prev) ? prev : productVideos[0]![0]));
  }, [productVideos]);

  // Load selected video full doc
  const reloadVideoDoc = useCallback(async (vKey: string) => {
    const seq = ++videoLoadSeqRef.current;
    setActiveVideoKey("");
    if (!vKey) {
      setVideoDoc(null);
      setMergedVideoDuration(null);
      return;
    }
    try {
      const res = await readState<VideoDoc>(vKey);
      if (seq !== videoLoadSeqRef.current) return;
      const doc = res.value;
      setVideoDoc(doc);
      if (doc) {
        setVNo(doc.videoNo || "v01");
        setVTitle(doc.title || "");
        setVCreatorId(doc.creatorId || "");
        setVHook(doc.hookAngle || "");
        setVSetting(doc.setting || "");
        setVRatio(doc.ratio || "9:16");
        setVResolution(normalizeUiResolution(doc.outputResolution));
        setVRefWeight(doc.refWeight === "low" || doc.refWeight === "medium" ? doc.refWeight : "high");
        setVTargetSec(Number(doc.targetSeconds || 24));
        setPostprocInterpolate(Boolean(doc.mergedPostproc?.interpolate60fps));
        setPostprocUpscale(Boolean(doc.mergedPostproc?.upscale2k));
        setBgmEnabled(doc.bgmEnabled !== false);
        const sc = doc.subtitleConfig || {};
        setSubEnabled(sc.enabled !== false);
        const savedSize = String(sc.size || "large");
        const parsedPx = Number(savedSize);
        if (Number.isFinite(parsedPx) && parsedPx >= 20 && parsedPx <= 140) {
          setSubSize("custom");
          setSubCustomPx(Math.round(parsedPx));
        } else {
          setSubSize(savedSize);
          setSubCustomPx(savedSize === "small" ? 38 : savedSize === "medium" ? 48 : savedSize === "xlarge" ? 64 : 54);
        }
        const savedPos = sc.position || "bottom";
        setSubPosition(savedPos);
        setSubYPercent(
          sc.yPercent !== null && sc.yPercent !== undefined
            ? Number(sc.yPercent)
            : (savedPos === "top" ? 10 : savedPos === "center" ? 50 : savedPos === "lower_third" ? 74 : 84),
        );
        setSubAlign((sc.align === "left" || sc.align === "right" ? sc.align : "center"));
        setSubLineHeight(Number(sc.lineHeight ?? 1.06));
        setSubMaxLines(Number(sc.maxLines ?? 2));
        setSubMaxChars(Number(sc.maxChars ?? 16));
        const savedStyle = sc.style || "bold_outline";
        setSubStyle(savedStyle);
        setSubColor(sc.color && /^#[0-9a-fA-F]{6}$/.test(sc.color) ? sc.color : (savedStyle === "yellow_outline" ? "#FFE44D" : "#FFFFFF"));
        setSubBorderW(Number(sc.borderW ?? 4));
        setSubBox(typeof sc.box === "boolean" ? sc.box : savedStyle === "box");
        const order = doc.clipOrder || Object.keys(doc.clips || {});
        const nextSubs: Record<string, string> = {};
        for (const cid of order) {
          const clip = doc.clips?.[cid];
          if (clip) nextSubs[cid] = clip.subtitleText !== undefined && clip.subtitleText !== "" ? clip.subtitleText : (clip.spokenLine || "");
        }
        setClipSubs(nextSubs);
        setVClipsJson(
          JSON.stringify(
            order.map(cid => {
              const c = doc.clips?.[cid];
              return {
                clip_id: cid,
                duration_seconds: c?.durationSeconds || 6,
                shot_type: c?.shotType || "talking_head",
                visual_brief: c?.visualBrief || "",
                spoken_line: c?.spokenLine || "",
                audio_mode: c?.audioMode || "auto",
              };
            }),
            null,
            2,
          ),
        );
        // 服务端状态回写同步：若某镜已落地新成片（或非批量运行期已有成片），自动把残留的「失败」状态纠正为「已完成」并清理过时报错。
        setBatchClipStates(prev => {
          const keys = Object.keys(prev);
          if (!keys.length) return prev;
          let changed = false;
          const next = { ...prev };
          for (const cid of keys) {
            const st = prev[cid];
            const takeCount = doc.clips?.[cid]?.takes?.length || 0;
            const prevCount = batchInitialCountsRef.current[cid] ?? 0;
            const landedNewTake = takeCount > prevCount;
            if (st.status === "failed" && (landedNewTake || (!batchRunningRef.current && takeCount > 0))) {
              next[cid] = { status: "done" };
              changed = true;
            }
          }
          if (!changed) return prev;
          if (Object.values(next).every(item => item.status === "done")) {
            setLocalError(err => (err.includes("批量出片") || err.includes("还没有确认") ? "" : err));
          }
          return next;
        });
      }
    } catch { /* ignore */ }
  }, [readState]);
  useEffect(() => {
    setBatchClipStates({});
    batchInitialCountsRef.current = {};
    setVideoDoc(null);
    setMergedVideoDuration(null);
  }, [selectedVideoKey]);

  useEffect(() => {
    if (selectedVideoKey && !creatingVideo) {
      void reloadVideoDoc(selectedVideoKey);
    } else if (!selectedVideoKey) {
      setVideoDoc(null);
    }
  }, [selectedVideoKey, creatingVideo, reloadVideoDoc]);

  const isBusy = busy || Boolean(actionBusy);

  async function exec(action: string, inputValues: Record<string, unknown>, label: string, after?: () => Promise<void> | void) {
    const fastSaveActions = new Set([
      "upsert_creator", "select_creator_anchor", "delete_creator",
      "upsert_product", "lock_product_image", "delete_product",
      "create_video", "update_video", "delete_video",
      "select_keyframe_take", "select_take",
      "manage_bgm", "manage_subtitles",
    ]);
    const isFastSave = fastSaveActions.has(action);
    setLocalError("");
    setLocalNotice("");
    if (isFastSave) {
      setSavingAction(label);
    } else {
      setActionBusy(label);
    }
    try {
      const ok = await runAction(action, inputValues, label);
      if (ok) {
        if (action === "produce_clip" && typeof inputValues.clip_id === "string" && inputValues.clip_id) {
          const doneCid = inputValues.clip_id;
          setBatchClipStates(prev => (prev[doneCid] ? { ...prev, [doneCid]: { status: "done" } } : prev));
        }
        setLocalNotice(`${label}已完成`);
        const tasks: Array<Promise<unknown>> = [refreshSummary()];
        const needCreator = !isFastSave || action.includes("creator");
        const needProduct = !isFastSave || action.includes("product");
        const needVideo = !isFastSave || action.includes("video") || action.includes("subtitles") || action.includes("bgm") || action.includes("take");
        if (needCreator && selectedCreatorKey && !creatingCreator) {
          tasks.push(
            readState<CreatorDoc>(selectedCreatorKey).then(r => { if (r?.value) setCreatorDoc(r.value); }).catch(() => undefined),
          );
        }
        if (needProduct && selectedProductKey && !creatingProduct) {
          tasks.push(
            readState<ProductDoc>(selectedProductKey).then(r => { if (r?.value) setProductDoc(r.value); }).catch(() => undefined),
          );
        }
        if (needVideo && selectedVideoKey && !creatingVideo) {
          tasks.push(reloadVideoDoc(selectedVideoKey));
        }
        await Promise.all(tasks);
        if (after) await after();
      }
    } catch (e) {
      setLocalError((e as Error).message || `${label}失败`);
    } finally {
      if (isFastSave) {
        setSavingAction("");
      } else {
        setActionBusy("");
      }
    }
  }

  async function handleGenerateMultiAngleAnchors() {
    if (!selectedProductSummary) return;
    const angles: Array<{ key: string; label: string }> = [
      { key: "front", label: "正面平视" },
      { key: "side", label: "侧面轮廓" },
      { key: "angle45", label: "45° 斜拍" },
      { key: "handheld", label: "手持特写" },
    ];
    setLocalError("");
    setLocalNotice("");
    const done: string[] = [];
    const failed: string[] = [];
    try {
      for (let i = 0; i < angles.length; i += 1) {
        const a = angles[i];
        setActionBusy(`生成多角度商品图 (${i + 1}/${angles.length}) · ${a.label}`);
        try {
          const ok = await runAction("generate_product_anchor", {
            product_id: selectedProductSummary.productId,
            angles: [a.key],
            ...(pAnchorNotes.trim() ? { director_notes: pAnchorNotes.trim() } : {}),
          }, `生成商品图（${a.label}）`);
          if (ok) {
            done.push(a.label);
            if (selectedProductKey) {
              const r = await readState<ProductDoc>(selectedProductKey).catch(() => null);
              if (r?.value) setProductDoc(r.value);
            }
          } else {
            failed.push(a.label);
          }
        } catch (err) {
          failed.push(`${a.label}(${(err as Error).message || "失败"})`);
        }
      }
      await refreshSummary();
      if (failed.length) {
        setLocalError(`多角度商品图完成 ${done.length} 张，失败 ${failed.length} 张：${failed.join("、")}`);
      } else {
        setLocalNotice(`已生成 ${done.length} 张多角度商品候选图，请勾选满意角度后点击「批量锁定已选」`);
      }
    } finally {
      setActionBusy("");
    }
  }

  async function handleBatchRenderClips() {
    if (!videoDoc) return;
    const order = videoDoc.clipOrder || Object.keys(videoDoc.clips || {});
    const missing = order.filter(cid => {
      const c = videoDoc.clips?.[cid];
      return c && !(Array.isArray(c.takes) && c.takes.length > 0);
    });
    const targets = missing.length ? missing : order;
    if (!targets.length) {
      setLocalError("当前视频没有可出片的镜头，请先配置镜头表");
      return;
    }
    setLocalError("");
    setLocalNotice("");
    const initialCounts: Record<string, number> = {};
    const initialStates: Record<string, { status: "queued" | "running" | "retrying" | "done" | "failed"; error?: string }> = {};
    for (const cid of targets) {
      initialCounts[cid] = videoDoc.clips?.[cid]?.takes?.length || 0;
      initialStates[cid] = { status: "queued" };
    }
    batchRunningRef.current = true;
    batchInitialCountsRef.current = initialCounts;
    setBatchClipStates(initialStates);

    const productId = videoDoc.productId;
    const videoNo = videoDoc.videoNo;
    const vKey = selectedVideoKey;
    const done = new Set<string>();
    const failed = new Map<string, string>();
    const CONCURRENCY = Math.min(3, targets.length);
    let cursor = 0;

    async function checkClipLandedOnServer(cid: string): Promise<boolean> {
      if (!vKey) return false;
      const r = await readState<VideoDoc>(vKey).catch(() => null);
      const count = r?.value?.clips?.[cid]?.takes?.length || 0;
      return count > (initialCounts[cid] || 0);
    }

    const updateBusyLabel = () => {
      const finished = done.size + failed.size;
      setActionBusy(`并行批量出片（并发 ${CONCURRENCY}）· 已完成 ${done.size}/${targets.length}${failed.size ? ` · 失败 ${failed.size}` : ""}${finished < targets.length ? "…" : ""}`);
    };

    async function runOneClip(cid: string) {
      setBatchClipStates(prev => ({ ...prev, [cid]: { status: "running" } }));
      updateBusyLabel();
      for (let attempt = 0; attempt < 2; attempt += 1) {
        if (attempt === 1) {
          setBatchClipStates(prev => ({ ...prev, [cid]: { status: "retrying" } }));
          updateBusyLabel();
        }
        try {
          // UserPortal.runAction 内置 POST /runs 严格互斥锁：自动等待上一镜提交释放槽位后立即并行轮询。
          const ok = await runAction("produce_clip", {
            product_id: productId,
            video_no: videoNo,
            clip_id: cid,
            video_resolution: vResolution,
            ref_weight: vRefWeight,
          }, `出片 ${cid}${attempt === 1 ? "（自动重试）" : ""}`);
          if (ok) {
            done.add(cid);
            setBatchClipStates(prev => ({ ...prev, [cid]: { status: "done" } }));
            updateBusyLabel();
            if (vKey) await reloadVideoDoc(vKey);
            return;
          }
          throw new Error("未确认完成");
        } catch (err) {
          const landed = await checkClipLandedOnServer(cid);
          if (landed) {
            done.add(cid);
            setBatchClipStates(prev => ({ ...prev, [cid]: { status: "done" } }));
            updateBusyLabel();
            if (vKey) await reloadVideoDoc(vKey);
            return;
          }
          const msg = (err as Error).message || "失败";
          if (attempt === 1) {
            failed.set(cid, msg);
            setBatchClipStates(prev => ({ ...prev, [cid]: { status: "failed", error: msg } }));
            updateBusyLabel();
          }
        }
      }
    }

    try {
      updateBusyLabel();
      const workers = Array.from({ length: CONCURRENCY }, async () => {
        while (cursor < targets.length) {
          const nextIdx = cursor;
          cursor += 1;
          await runOneClip(targets[nextIdx]);
        }
      });
      await Promise.all(workers);
      // 最终核对：若仍有标记失败的镜头，再查一次服务端状态，防止晚到落地导致「成功了还显示失败」。
      if (vKey && failed.size > 0) {
        const finalState = await readState<VideoDoc>(vKey).catch(() => null);
        const finalClips = finalState?.value?.clips || {};
        for (const cid of Array.from(failed.keys())) {
          const count = finalClips[cid]?.takes?.length || 0;
          if (count > (initialCounts[cid] || 0)) {
            failed.delete(cid);
            done.add(cid);
            setBatchClipStates(prev => ({ ...prev, [cid]: { status: "done" } }));
          }
        }
      }
      await refreshSummary();
      if (vKey) {
        await reloadVideoDoc(vKey);
      }
      if (failed.size > 0 || done.size < targets.length) {
        const failList = Array.from(failed.entries()).map(([cid, msg]) => `${cid}(${msg})`).join("、");
        setLocalError(`批量出片完成 ${done.size}/${targets.length} 镜，失败 ${failed.size} 镜：${failList || "部分镜头未完成"}（已完成镜头已自动保存，可单独重抽失败镜头）`);
      } else {
        setLocalNotice(`整条并行批量出片全部完成（共 ${done.size}/${targets.length} 镜）`);
      }
    } finally {
      batchRunningRef.current = false;
      setActionBusy("");
    }
  }

  async function handleUpload(kind: "image" | "audio", fileList: FileList | null, onDone: (refs: unknown[]) => void) {
    if (!fileList?.length) return;
    setActionBusy(kind === "image" ? "上传图片中…" : "上传音频中…");
    setLocalError("");
    try {
      const refs = await uploadFiles(kind, Array.from(fileList));
      onDone(refs);
      setLocalNotice(`已上传 ${refs.length} 个${kind === "image" ? "图片" : "音频"}素材`);
    } catch (e) {
      setLocalError((e as Error).message || "上传失败");
    } finally {
      setActionBusy("");
    }
  }

  function openNewCreator() {
    setCreatingCreator(true);
    setCreatorDoc(null);
    setCId("");
    setCName("");
    setCAppearance("");
    setCNote("");
    setCVoiceDesign("");
    setCVoiceSample("");
    setCAnchorUploads([]);
    setCVoiceUploads([]);
  }

  function openNewProduct() {
    setCreatingProduct(true);
    setEditingProduct(false);
    setProductDoc(null);
    setPId("");
    setPName("");
    setPBrand("");
    setPCategory("");
    setPLock("");
    setPNegativeConstraints("");
    setPFeatureChecklist("");
    setPSellingPoints("");
  }

  function openNewVideo() {
    const nextIdx = productVideos.length + 1;
    setCreatingVideo(true);
    setVNo(`v${String(nextIdx).padStart(2, "0")}`);
    setVTitle(`${selectedProductSummary?.name || ""} 带货视频 ${nextIdx}`);
    setVCreatorId(Object.values(summary.creators || {})[0]?.creatorId || "");
    setVHook("");
    setVSetting("居家自然窗光环境，手机前置或手持近景实拍，真实生活感背景");
    setVRatio("9:16");
    setVResolution("1080p");
    setVTargetSec(24);
  }

  function downloadSrt() {
    if (!videoDoc) return;
    const order = videoDoc.clipOrder || Object.keys(videoDoc.clips || {});
    const srt = buildSrtText(
      order.map(cid => ({
        clipId: cid,
        durationSeconds: videoDoc.clips?.[cid]?.durationSeconds || 5,
        text: clipSubs[cid] ?? videoDoc.clips?.[cid]?.subtitleText ?? videoDoc.clips?.[cid]?.spokenLine ?? "",
      })),
    );
    const blob = new Blob([srt], { type: "text/plain;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${videoDoc.productId}_${videoDoc.videoNo}.srt`;
    a.click();
    URL.revokeObjectURL(url);
  }

  const allCreators = useMemo(() => Object.values(summary.creators || {}), [summary.creators]);
  const bgmTakes = useMemo<BgmTakeDoc[]>(() => {
    if (!videoDoc) return [];
    if (Array.isArray(videoDoc.bgmTakes) && videoDoc.bgmTakes.length) return videoDoc.bgmTakes;
    if (videoDoc.bgm?.audio) return [videoDoc.bgm];
    return [];
  }, [videoDoc]);

  const filteredRuns = useMemo(() => {
    const list = packageRuns.filter(r => {
      if (historyFilter === "all") return true;
      if (historyFilter === "running") return ["queued", "running", "waiting_confirm"].includes(r.stage || "");
      return r.stage === historyFilter;
    });
    return list;
  }, [packageRuns, historyFilter]);

  return (
    <div className="ugc-shell">
      <header className="ugc-header">
        <div className="ugc-brand">
          <span className="ugc-badge">{badge}</span>
          <h1 className="ugc-title">{title}</h1>
        </div>

        <nav className="ugc-top-tabs" role="tablist" aria-label="工作台视图">
          <button
            type="button"
            role="tab"
            aria-selected={topTab === "products"}
            className={"ugc-top-tab" + (topTab === "products" ? " is-active" : "")}
            onClick={() => setTopTab("products")}
          >
            <Package size={15} />
            商品管理
            <span className="ugc-count-pill">{Object.keys(summary.products || {}).length}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={topTab === "creators"}
            className={"ugc-top-tab" + (topTab === "creators" ? " is-active" : "")}
            onClick={() => setTopTab("creators")}
          >
            <User size={15} />
            人物管理
            <span className="ugc-count-pill">{Object.keys(summary.creators || {}).length}</span>
          </button>
        </nav>

        <div className="ugc-header-right">
          <button
            type="button"
            className={"ugc-btn ugc-btn-sm" + (liteMode ? " ugc-btn-primary" : "")}
            onClick={toggleLiteMode}
            title="开启后隐藏侧栏缩略图并按需加载视频，弱网环境更流畅"
          >
            <Zap size={14} />
            {liteMode ? "流畅模式：开" : "流畅模式"}
          </button>
          <button
            type="button"
            className="ugc-btn ugc-btn-sm"
            disabled={isBusy}
            onClick={() => { void refreshSummary(); void onRefreshRuns(); }}
          >
            刷新
          </button>
          {accountBar}
        </div>
      </header>
      {(actionBusy || savingAction || localNotice || localError || pendingReceipts.length > 0) && (
        <div className="ugc-status-bar">
          {pendingReceipts.map(item => (
            <div key={`${item.packageId}:${item.operation}:${item.runId}`} className="ugc-banner" style={{ background: "rgba(245,158,11,0.16)", borderColor: "rgba(245,158,11,0.45)", color: "#fde68a" }}>
              <span>上一次执行阶段状态未确认（编号 {item.runId.slice(0, 8)}），导致后续提交被拦截。</span>
              <div style={{ display: "flex", gap: 6 }}>
                {onReconcileReceipt && (
                  <button
                    type="button"
                    className="ugc-btn ugc-btn-sm"
                    disabled={checkingReceiptIds.includes(item.runId)}
                    onClick={() => void onReconcileReceipt(item)}
                  >
                    {checkingReceiptIds.includes(item.runId) ? "核对中…" : "核对原编号状态"}
                  </button>
                )}
                {onReleaseReceipt && (
                  <button
                    type="button"
                    className="ugc-btn ugc-btn-sm"
                    onClick={() => void onReleaseReceipt(item)}
                  >
                    解除锁定
                  </button>
                )}
              </div>
            </div>
          ))}
          {actionBusy && <div className="ugc-banner is-info">正在执行：{actionBusy}…</div>}
          {savingAction && <div className="ugc-banner is-info">正在保存：{savingAction}…</div>}
          {localNotice && <div className="ugc-banner is-good"><span>{localNotice}</span><button type="button" className="ugc-btn ugc-btn-sm" onClick={() => setLocalNotice("")}>关闭</button></div>}
          {localError && <div className="ugc-banner is-bad"><span>{localError}（失败不扣费）</span><button type="button" className="ugc-btn ugc-btn-sm" onClick={() => setLocalError("")}>关闭</button></div>}
        </div>
      )}

      {/* ==================== 人物管理 ==================== */}
      {topTab === "creators" && (
        <div className="ugc-body">
          <aside className="ugc-sidebar">
            <div className="ugc-sidebar-head">
              <h2>全局人物库</h2>
              <button type="button" className="ugc-btn ugc-btn-primary ugc-btn-sm" disabled={isBusy} onClick={openNewCreator}>
                <Plus size={14} /> 新建人物
              </button>
            </div>
            <input
              className="ugc-search"
              type="search"
              placeholder="搜索人物名称 / 外观…"
              value={creatorSearch}
              onChange={e => setCreatorSearch(e.target.value)}
            />
            <div className="ugc-list">
              {loading && !creatorsList.length && <div className="ugc-empty">加载中…</div>}
              {!loading && !creatorsList.length && <div className="ugc-empty">还没有人物，点上方「新建人物」开始。</div>}
              {creatorsList.map(([key, c]) => (
                <button
                  key={key}
                  type="button"
                  className={"ugc-list-item" + (!creatingCreator && selectedCreatorKey === key ? " is-active" : "")}
                  onClick={() => { setCreatingCreator(false); setSelectedCreatorKey(key); }}
                >
                  <div className="ugc-thumb">
                    {!liteMode && c.activeAnchorPreview ? <img src={thumbUrl(c.activeAnchorPreview, 160)} alt={c.name} loading="lazy" decoding="async" /> : <User size={20} />}
                  </div>
                  <div className="ugc-item-meta">
                    <div className="ugc-item-title">{c.name || c.creatorId}</div>
                    <div className="ugc-item-sub">{c.appearance || "未填写外观描述"}</div>
                    <div className="ugc-item-tags">
                      <span className="ugc-tag">{c.anchorCount || 0} 张锚点图</span>
                      <span className={"ugc-tag " + (c.hasVoice ? "is-accent" : "")}>{c.hasVoice ? "音色已锁" : "H3 默认音色"}</span>
                    </div>
                  </div>
                </button>
              ))}
            </div>
          </aside>

          <main className="ugc-main">
            {!creatingCreator && !selectedCreatorKey ? (
              <div className="ugc-empty">请从左侧选择一位人物，或点击「新建人物」创建第一位带货达人。</div>
            ) : (
              <>
                <section className="ugc-card">
                  <div className="ugc-card-head">
                    <div>
                      <h3>{creatingCreator ? "新建全局人物" : `人物档案 · ${creatorDoc?.name || cName || cId}`}</h3>
                      <p className="ugc-card-sub">人物在全包内全局通用，所有商品视频都可直接选用该人物的锚点脸和锁定音色。</p>
                    </div>
                    {!creatingCreator && creatorDoc && (
                      <button
                        type="button"
                        className="ugc-btn ugc-btn-danger ugc-btn-sm"
                        disabled={isBusy}
                        onClick={() => {
                          if (!window.confirm(`确定删除人物「${creatorDoc.name}」吗？`)) return;
                          void exec("delete_creator", { creator_id: creatorDoc.creatorId }, "删除人物", () => {
                            setSelectedCreatorKey("");
                            setCreatorDoc(null);
                          });
                        }}
                      >
                        <Trash2 size={14} /> 删除人物
                      </button>
                    )}
                  </div>

                  <div className="ugc-form-grid">
                    <div className="ugc-field">
                      <label>人物 ID（唯一标识，如 小美）</label>
                      <input className="ugc-input" value={cId} disabled={!creatingCreator} onChange={e => setCId(e.target.value)} placeholder="例如：小美" />
                    </div>
                    <div className="ugc-field">
                      <label>人物显示名</label>
                      <input className="ugc-input" value={cName} onChange={e => setCName(e.target.value)} placeholder="例如：小美（居家护肤达人）" />
                    </div>
                    <div className="ugc-field is-full">
                      <label>固定外观与气质（年龄、发型、肤质、日常穿搭）</label>
                      <textarea className="ugc-textarea" value={cAppearance} onChange={e => setCAppearance(e.target.value)} placeholder="例如：26岁中国女生，齐肩微卷黑发，自然淡妆，米白色针织开衫，温柔亲切居家感" />
                    </div>
                    <div className="ugc-field is-full">
                      <label>口吻与人设备注（可选）</label>
                      <input className="ugc-input" value={cNote} onChange={e => setCNote(e.target.value)} placeholder="例如：真实闺蜜分享语气，语速自然偏轻快" />
                    </div>
                    <div className="ugc-field">
                      <label>上传真人锚点照（可选，支持多张）</label>
                      <input type="file" accept="image/*" multiple className="ugc-input" onChange={e => void handleUpload("image", e.target.files, refs => setCAnchorUploads(prev => [...prev, ...refs]))} />
                      {cAnchorUploads.length > 0 && <span className="ugc-card-sub">已待保存 {cAnchorUploads.length} 张新锚点照</span>}
                    </div>
                    <div className="ugc-field">
                      <label>上传固定参考音色（可选，音频）</label>
                      <input type="file" accept="audio/*" className="ugc-input" onChange={e => void handleUpload("audio", e.target.files, refs => setCVoiceUploads(refs))} />
                      {cVoiceUploads.length > 0 && <span className="ugc-card-sub">已上传 1 段参考音频</span>}
                    </div>
                    <div className="ugc-field is-full">
                      <label>AI 音色描述（用于生成固定参考音色，可选）</label>
                      <input className="ugc-input" value={cVoiceDesign} onChange={e => setCVoiceDesign(e.target.value)} placeholder="例如：25岁女生，自然亲切口语感，语速偏快带笑意" />
                    </div>
                  </div>

                  <div className="ugc-actions" style={{ marginTop: 14 }}>
                    <button
                      type="button"
                      className="ugc-btn ugc-btn-primary"
                      disabled={isBusy || !cId.trim()}
                      onClick={() => void exec("upsert_creator", {
                        creator_id: cId.trim(),
                        creator_name: cName.trim() || cId.trim(),
                        appearance: cAppearance.trim(),
                        persona_note: cNote.trim(),
                        voice_design: cVoiceDesign.trim(),
                        ...(cAnchorUploads.length ? { anchor_images: cAnchorUploads } : {}),
                        ...(cVoiceUploads.length ? { voice_audio: cVoiceUploads } : {}),
                      }, "保存人物档案", () => {
                        setCreatingCreator(false);
                        setCAnchorUploads([]);
                        setCVoiceUploads([]);
                      })}
                    >
                      保存人物档案
                    </button>
                    {!creatingCreator && creatorDoc && (
                      <button
                        type="button"
                        className="ugc-btn"
                        disabled={isBusy}
                        onClick={() => void exec("generate_creator_anchor", {
                          creator_id: creatorDoc.creatorId,
                          appearance: cAppearance.trim(),
                        }, "AI 生成人物锚点图")}
                      >
                        <Sparkles size={14} /> AI 生成新锚点图
                      </button>
                    )}
                  </div>
                </section>

                {!creatingCreator && creatorDoc && (
                  <>
                    <section className="ugc-card">
                      <div className="ugc-card-head">
                        <div>
                          <h3>人物锚点图库（{creatorDoc.anchorTakes?.length || 0}）</h3>
                          <p className="ugc-card-sub">点击「设为当前」可切换该人物出片时锁定的参考脸。</p>
                        </div>
                      </div>
                      {!creatorDoc.anchorTakes?.length ? (
                        <div className="ugc-empty">暂无锚点图，可上传生活照或点击上方「AI 生成新锚点图」。</div>
                      ) : (
                        <div className="ugc-media-grid">
                          {creatorDoc.anchorTakes.map(t => {
                            const url = mediaUrl(t.image);
                            const active = creatorDoc.activeAnchorId === t.takeId;
                            return (
                              <div key={t.takeId} className={"ugc-media-card" + (active ? " is-active" : "")}>
                                {url && <img src={thumbUrl(url, 320)} alt={t.takeId} loading="lazy" decoding="async" />}
                                <div className="ugc-media-foot">
                                  <span>{active ? "当前选用" : t.takeId.slice(0, 10)}</span>
                                  <div style={{ display: "flex", gap: 4 }}>
                                    {url && (
                                      <a className="ugc-btn ugc-btn-sm" href={url} download={`${creatorDoc.creatorId}_${t.takeId}.png`} target="_blank" rel="noreferrer" title="下载锚点图">
                                        <Download size={12} />
                                      </a>
                                    )}
                                    {!active && (
                                      <button
                                        type="button"
                                        className="ugc-btn ugc-btn-sm"
                                        disabled={isBusy}
                                        onClick={() => void exec("select_creator_anchor", {
                                          creator_id: creatorDoc.creatorId,
                                          take_id: t.takeId,
                                        }, "切换人物锚点图")}
                                      >
                                        设为当前
                                      </button>
                                    )}
                                  </div>
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </section>

                    <section className="ugc-card">
                      <div className="ugc-card-head">
                        <div>
                          <h3>人物固定音色锁</h3>
                          <p className="ugc-card-sub">锁定音色后，该人物的所有口播镜头都会自动保持一致声线；未锁定时默认使用 H3 原生声音。</p>
                        </div>
                      </div>
                      {mediaUrl(creatorDoc.voice?.referenceAudio) && (
                        <div style={{ marginBottom: 12 }}>
                          <audio controls src={mediaUrl(creatorDoc.voice?.referenceAudio)} style={{ width: "100%", maxWidth: 420 }} />
                        </div>
                      )}
                      <div className="ugc-form-grid">
                        <div className="ugc-field is-full">
                          <label>试听样音台词</label>
                          <input className="ugc-input" value={cVoiceSample} onChange={e => setCVoiceSample(e.target.value)} placeholder="哈喽大家好，今天来跟你们真实分享一款我最近天天在用的宝藏好物。" />
                        </div>
                      </div>
                      <div className="ugc-actions" style={{ marginTop: 10 }}>
                        <button
                          type="button"
                          className="ugc-btn"
                          disabled={isBusy || (!cVoiceDesign.trim() && !creatorDoc.voice?.referenceAudio)}
                          onClick={() => void exec("synthesize_voice", {
                            creator_id: creatorDoc.creatorId,
                            voice_design: cVoiceDesign.trim(),
                            voice_sample_text: cVoiceSample.trim(),
                          }, "AI 生成人物音色锁")}
                        >
                          <Sparkles size={14} /> AI 生成 / 刷新人物音色锁
                        </button>
                      </div>
                    </section>
                  </>
                )}
              </>
            )}
          </main>
        </div>
      )}

      {/* ==================== 商品管理 ==================== */}
      {topTab === "products" && (
        <div className="ugc-body">
          <aside className="ugc-sidebar">
            <div className="ugc-sidebar-head">
              <h2>商品资产库</h2>
              <button type="button" className="ugc-btn ugc-btn-primary ugc-btn-sm" disabled={isBusy} onClick={openNewProduct}>
                <Plus size={14} /> 新建商品
              </button>
            </div>
            <input
              className="ugc-search"
              type="search"
              placeholder="搜索商品名 / 品牌 / 类目…"
              value={productSearch}
              onChange={e => setProductSearch(e.target.value)}
            />
            <div className="ugc-list">
              {loading && !productsList.length && <div className="ugc-empty">加载中…</div>}
              {!loading && !productsList.length && <div className="ugc-empty">还没有商品，点上方「新建商品」开始建档。</div>}
              {productsList.map(([key, p]) => (
                <button
                  key={key}
                  type="button"
                  className={"ugc-list-item" + (!creatingProduct && selectedProductKey === key ? " is-active" : "")}
                  onClick={() => {
                    setCreatingProduct(false);
                    setEditingProduct(false);
                    setCreatingVideo(false);
                    setSelectedProductKey(key);
                  }}
                >
                  <div className="ugc-thumb">
                    {!liteMode && p.primaryImagePreview ? <img src={thumbUrl(p.primaryImagePreview, 160)} alt={p.name} loading="lazy" decoding="async" /> : <Package size={20} />}
                  </div>
                  <div className="ugc-item-meta">
                    <div className="ugc-item-title">{p.name || p.productId}</div>
                    <div className="ugc-item-sub">{[p.brand, p.category].filter(Boolean).join(" · ") || p.productId}</div>
                    <div className="ugc-item-tags">
                      <span className="ugc-tag">{p.refCount || 0} 张商品图</span>
                      <span className="ugc-tag is-accent">{p.videoCount || 0} 条视频</span>
                    </div>
                  </div>
                </button>
              ))}
            </div>
          </aside>

          <main className="ugc-main">
            {(creatingProduct || editingProduct) ? (
              <section className="ugc-card">
                <div className="ugc-card-head">
                  <div>
                    <h3>{creatingProduct ? "新建商品档案" : `编辑商品 · ${productDoc?.name || pId}`}</h3>
                    <p className="ugc-card-sub">上传多角度商品实拍图并写清外观硬约束，下面可挂任意多条 30 秒带货视频。</p>
                  </div>
                  {editingProduct && (
                    <button type="button" className="ugc-btn ugc-btn-sm" onClick={() => setEditingProduct(false)}>取消编辑</button>
                  )}
                </div>

                <div className="ugc-form-grid">
                  <div className="ugc-field">
                    <label>商品 ID（唯一标识）</label>
                    <input className="ugc-input" value={pId} disabled={!creatingProduct} onChange={e => setPId(e.target.value)} placeholder="例如：vitamin-c-serum" />
                  </div>
                  <div className="ugc-field">
                    <label>商品名称</label>
                    <input className="ugc-input" value={pName} onChange={e => setPName(e.target.value)} placeholder="例如：早 C 维 C 焕亮精华液" />
                  </div>
                  <div className="ugc-field">
                    <label>品牌（可选）</label>
                    <input className="ugc-input" value={pBrand} onChange={e => setPBrand(e.target.value)} placeholder="例如：GlowLab" />
                  </div>
                  <div className="ugc-field">
                    <input className="ugc-input" value={pCategory} onChange={e => setPCategory(e.target.value)} placeholder="例如：护肤精华" />
                  </div>
                    <label>类目（可选）</label>
                  <div className="ugc-field is-full">
                    <label>外观硬约束（瓶身形状、配色、Logo、材质等不可跑偏细节）</label>
                    <textarea className="ugc-textarea" value={pLock} onChange={e => setPLock(e.target.value)} placeholder="例如：30ml 琥珀色玻璃滴管瓶，白色极简标签印黑色 GlowLab 字样，黑色橡胶滴管头" />
                  </div>
                  <div className="ugc-field is-full">
                    <label>商品细节负面约束（严禁出现的元素，将强制写入商品锁定并全程生效）</label>
                    <textarea className="ugc-textarea" value={pNegativeConstraints} onChange={e => setPNegativeConstraints(e.target.value)} placeholder="例如：无可见刀片；刻度只要横线不要水滴图标；严禁出现多余英文商标或塑料反光" />
                  </div>
                  <div className="ugc-field is-full">
                    <label>首帧商品关键特征核对清单（可选，每行一条；留空时自动从外观硬约束与负面约束提取）</label>
                    <textarea className="ugc-textarea" value={pFeatureChecklist} onChange={e => setPFeatureChecklist(e.target.value)} placeholder={"无可见刀片\n刻度线仅为简洁横线\n瓶身磨砂浅米色无水印"} />
                  </div>
                  <div className="ugc-field is-full">
                    <label>核心卖点（每行一条）</label>
                    <textarea className="ugc-textarea" value={pSellingPoints} onChange={e => setPSellingPoints(e.target.value)} placeholder={"15% 原型维C不暗沉\n水感质地 3 秒吸收不搓泥\n敏感肌可用"} />
                  </div>
                  <div className="ugc-field is-full">
                    <label>上传商品实拍参考图（支持多张）</label>
                    <input type="file" accept="image/*" multiple className="ugc-input" onChange={e => void handleUpload("image", e.target.files, refs => setPImageUploads(prev => [...prev, ...refs]))} />
                    {pImageUploads.length > 0 && <span className="ugc-card-sub">已上传 {pImageUploads.length} 张商品参考图</span>}
                  </div>
                </div>

                <div className="ugc-actions" style={{ marginTop: 14 }}>
                  <button
                    type="button"
                    className="ugc-btn ugc-btn-primary"
                    disabled={isBusy || Boolean(savingAction) || !pId.trim()}
                    onClick={() => void exec("upsert_product", {
                      product_id: pId.trim(),
                      product_name: pName.trim() || pId.trim(),
                      brand: pBrand.trim(),
                      category: pCategory.trim(),
                      appearance_lock: pLock.trim(),
                      negative_constraints: pNegativeConstraints.trim(),
                      feature_checklist: pFeatureChecklist.split("\n").map(s => s.trim()).filter(Boolean),
                      selling_points: pSellingPoints.split("\n").map(s => s.trim()).filter(Boolean),
                      ...(pImageUploads.length ? { product_images: pImageUploads } : {}),
                    }, "保存商品档案", () => {
                      setCreatingProduct(false);
                      setEditingProduct(false);
                      setPImageUploads([]);
                    })}
                  >
                    {savingAction === "保存商品档案" ? "保存中…" : "保存商品档案"}
                  </button>
                </div>
              </section>
            ) : !selectedProductSummary ? (
              <div className="ugc-empty">请从左侧选择一个商品，或点击「新建商品」开始创建带货项目。</div>
            ) : (
              <>
                {/* 商品顶部概览 + 视频条切换 */}
                <section className="ugc-card">
                  <div className="ugc-card-head">
                    <div style={{ display: "flex", gap: 12, alignItems: "center" }}>
                      <div className="ugc-thumb" style={{ width: 56, height: 56 }}>
                        {!liteMode && selectedProductSummary.primaryImagePreview
                          ? <img src={thumbUrl(selectedProductSummary.primaryImagePreview, 160)} alt={selectedProductSummary.name} loading="lazy" decoding="async" />
                          : <Package size={24} />}
                      </div>
                      <div>
                        <h3>{selectedProductSummary.name}</h3>
                        <p className="ugc-card-sub">
                          {[selectedProductSummary.brand, selectedProductSummary.category, selectedProductSummary.appearanceLock].filter(Boolean).join(" · ") || selectedProductSummary.productId}
                        </p>
                        {(productDoc?.negativeConstraints || selectedProductSummary.negativeConstraints) && (
                          <p className="ugc-card-sub" style={{ color: "#fca5a5", marginTop: 2 }}>
                            负面禁忌：{productDoc?.negativeConstraints || selectedProductSummary.negativeConstraints}
                          </p>
                        )}
                      </div>
                    </div>
                    <div className="ugc-actions">
                      <button type="button" className="ugc-btn ugc-btn-sm" disabled={isBusy} onClick={() => setEditingProduct(true)}>编辑商品</button>
                      <button
                        type="button"
                        className="ugc-btn ugc-btn-danger ugc-btn-sm"
                        disabled={isBusy}
                        onClick={() => {
                          if (!window.confirm(`确定删除商品「${selectedProductSummary.name}」及其视频吗？`)) return;
                          void exec("delete_product", { product_id: selectedProductSummary.productId, delete_videos: true }, "删除商品", () => {
                            setSelectedProductKey("");
                            setSelectedVideoKey("");
                            setProductDoc(null);
                            setVideoDoc(null);
                          });
                        }}
                      >
                        <Trash2 size={14} /> 删除
                      </button>
                    </div>
                  </div>

                  <div className="ugc-video-strip">
                    <span className="ugc-card-sub" style={{ margin: 0 }}>商品视频：</span>
                    {productVideos.map(([vKey, v]) => (
                      <button
                        key={vKey}
                        type="button"
                        className={"ugc-video-pill" + (!creatingVideo && selectedVideoKey === vKey ? " is-active" : "")}
                        onClick={() => { setCreatingVideo(false); setSelectedVideoKey(vKey); }}
                      >
                        {v.videoNo} · {v.title || "未命名"} ({v.completedClipCount || 0}/{v.clipCount || 0}镜)
                      </button>
                    ))}
                    <button type="button" className="ugc-btn ugc-btn-sm" disabled={isBusy} onClick={openNewVideo}>
                      <Plus size={13} /> 新建视频
                    </button>
                  </div>
                {/* 商品参考图（已锁定）与商品锚点图 */}
                <section className="ugc-card">
                  <div className="ugc-card-head">
                    <div>
                      <h3>商品参考图 & 锚点锁定（已锁 {productDoc?.referenceImages?.length || 0} 张 · 候选锚点 {productDoc?.anchorTakes?.length || 0} 张）</h3>
                      <p className="ugc-card-sub">已锁定的商品参考图会自动用于所有分镜首帧和视频防漂移；AI 生成商品锚点图后可一键保存/锁定为商品图，也支持直接下载。</p>
                    </div>
                  </div>

                  {/* 快速生成 / 上传工具栏 */}
                  <div className="ugc-actions" style={{ marginBottom: 12, flexWrap: "wrap" }}>
                    <input
                      className="ugc-input"
                      style={{ flex: 1, minWidth: 220 }}
                      value={pAnchorNotes}
                      onChange={e => setPAnchorNotes(e.target.value)}
                      placeholder="补充商品锚点图拍摄角度/背景要求（可选，留空按外观硬约束生成）"
                    />
                    <button
                      type="button"
                      className="ugc-btn ugc-btn-primary ugc-btn-sm"
                      disabled={isBusy}
                      onClick={() => void exec("generate_product_anchor", {
                        product_id: selectedProductSummary.productId,
                        ...(pAnchorNotes.trim() ? { director_notes: pAnchorNotes.trim() } : {}),
                      }, "AI 生成商品锚点图")}
                    >
                      <Sparkles size={14} /> AI 生成商品锚点图
                    </button>
                    <button
                      type="button"
                      className="ugc-btn ugc-btn-sm"
                      disabled={isBusy}
                      onClick={() => void handleGenerateMultiAngleAnchors()}
                    >
                      <Sparkles size={14} /> 一键出 4 角度候选（正面/侧面/45°/手持）
                    </button>
                    <label className="ugc-btn ugc-btn-sm" style={{ cursor: isBusy ? "not-allowed" : "pointer" }}>
                      <Upload size={14} /> 上传并锁定商品图
                      <input
                        type="file"
                        accept="image/*"
                        multiple
                        style={{ display: "none" }}
                        disabled={isBusy}
                        onChange={e => {
                          const files = e.target.files;
                          e.target.value = "";
                          void handleUpload("image", files, refs => {
                            if (refs.length) {
                              void exec("lock_product_image", {
                                product_id: selectedProductSummary.productId,
                                product_images: refs,
                                lock_mode: "append",
                              }, "上传并锁定商品图");
                            }
                          });
                        }}
                      />
                    </label>
                  </div>

                  {/* 已锁定商品参考图 */}
                  <div style={{ marginBottom: 14 }}>
                    <h4 style={{ margin: "0 0 8px", fontSize: 13 }}>已锁定商品图（出片生效）</h4>
                    {!(productDoc?.referenceImages?.length) ? (
                      <div className="ugc-empty">暂无已锁定商品图。可点击上方「AI 生成商品锚点图」或「上传并锁定商品图」。</div>
                    ) : (
                      <div className="ugc-media-grid">
                        {productDoc.referenceImages.map((img, idx) => {
                          const url = mediaUrl(img);
                          return (
                            <div key={`${url}-${idx}`} className={"ugc-media-card" + (idx === 0 ? " is-active" : "")}>
                              {url && <img src={thumbUrl(url, 320)} alt={`商品图 #${idx + 1}`} loading="lazy" decoding="async" />}
                              <div className="ugc-media-foot" style={{ flexWrap: "wrap", gap: 4 }}>
                                <span>{idx === 0 ? "主锁定图" : `已锁 #${idx + 1}`}</span>
                                <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                                  {url && (
                                    <a
                                      className="ugc-btn ugc-btn-sm"
                                      href={url}
                                      download={`${selectedProductSummary.productId}_product_${idx + 1}.png`}
                                      target="_blank"
                                      rel="noreferrer"
                                      title="下载商品图"
                                    >
                                      <Download size={12} /> 下载
                                    </a>
                                  )}
                                  {idx > 0 && (
                                    <button
                                      type="button"
                                      className="ugc-btn ugc-btn-sm"
                                      disabled={isBusy}
                                      onClick={() => void exec("lock_product_image", {
                                        product_id: selectedProductSummary.productId,
                                        lock_mode: "set_primary",
                                        image_index: idx,
                                      }, "设为主锁定商品图")}
                                    >
                                      设为主图
                                    </button>
                                  )}
                                  <button
                                    type="button"
                                    className="ugc-btn ugc-btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void exec("lock_product_image", {
                                      product_id: selectedProductSummary.productId,
                                      lock_mode: "remove",
                                      image_index: idx,
                                    }, "移除商品参考图")}
                                  >
                                    移除
                                  </button>
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* AI 生成的商品锚点候选图 */}
                  {Boolean(productDoc?.anchorTakes?.length) && (
                    <div>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
                        <h4 style={{ margin: 0, fontSize: 13 }}>商品锚点候选图（可勾选多张批量锁定，或单张点击保存）</h4>
                        {selectedAnchorIds.length > 0 && (
                          <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary ugc-btn-sm"
                              disabled={isBusy}
                              onClick={() => void exec("lock_product_image", {
                                product_id: selectedProductSummary.productId,
                                take_ids: selectedAnchorIds,
                                lock_mode: "append",
                              }, `批量锁定 ${selectedAnchorIds.length} 张商品图`, () => setSelectedAnchorIds([]))}
                            >
                              <Lock size={12} /> 批量锁定已选 ({selectedAnchorIds.length})
                            </button>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-sm"
                              onClick={() => setSelectedAnchorIds([])}
                            >
                              清空勾选
                            </button>
                          </div>
                        )}
                      </div>
                      <div className="ugc-media-grid">
                        {[...(productDoc?.anchorTakes || [])].reverse().map((t, revIdx) => {
                          const url = mediaUrl(t.image);
                          const isLocked = Boolean(url && (productDoc?.referenceImages || []).some(r => mediaUrl(r) === url));
                          const isChecked = selectedAnchorIds.includes(t.takeId);
                          return (
                            <div key={t.takeId} className={"ugc-media-card" + (isLocked ? " is-active" : "")}>
                              {url && <img src={thumbUrl(url, 320)} alt={`商品锚点 ${t.takeId}`} loading="lazy" decoding="async" />}
                              <div className="ugc-media-foot" style={{ flexWrap: "wrap", gap: 4 }}>
                                <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer", fontSize: 12 }}>
                                  <input
                                    type="checkbox"
                                    checked={isChecked}
                                    onChange={e => {
                                      setSelectedAnchorIds(prev => e.target.checked
                                        ? [...prev, t.takeId]
                                        : prev.filter(id => id !== t.takeId));
                                    }}
                                  />
                                  <span>{t.angleLabel ? `${t.angleLabel} · ` : ""}{isLocked ? "已锁定" : `候选 #${(productDoc?.anchorTakes?.length || 0) - revIdx}`}</span>
                                </label>
                                <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                                  {url && (
                                    <a
                                      className="ugc-btn ugc-btn-sm"
                                      href={url}
                                      download={`${selectedProductSummary.productId}_anchor_${t.takeId}.png`}
                                      target="_blank"
                                      rel="noreferrer"
                                      title="下载锚点图"
                                    >
                                      <Download size={12} /> 下载
                                    </a>
                                  )}
                                  <button
                                    type="button"
                                    className="ugc-btn ugc-btn-primary ugc-btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void exec("lock_product_image", {
                                      product_id: selectedProductSummary.productId,
                                      take_id: t.takeId,
                                      lock_mode: "append",
                                    }, "保存并锁定为商品图")}
                                  >
                                    <Lock size={12} /> {isLocked ? "设为主图" : "保存为商品图"}
                                  </button>
                                  {(productDoc?.referenceImages?.length || 0) > 0 && (
                                    <button
                                      type="button"
                                      className="ugc-btn ugc-btn-sm"
                                      disabled={isBusy}
                                      onClick={() => void exec("lock_product_image", {
                                        product_id: selectedProductSummary.productId,
                                        take_id: t.takeId,
                                        lock_mode: "replace",
                                      }, "仅锁定此图为商品图")}
                                    >
                                      仅锁此图
                                    </button>
                                  )}
                                </div>
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    </div>
                  )}
                </section>
                </section>

                {/* 商品内 4 大功能子标签页：提交出片 / BGM 管理 / 字幕管理 / 历史记录 */}
                <section className="ugc-card">
                  <div className="ugc-subtabs" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={productSubTab === "produce"}
                      className={"ugc-subtab" + (productSubTab === "produce" ? " is-active" : "")}
                      onClick={() => setProductSubTab("produce")}
                    >
                      <Film size={14} style={{ verticalAlign: -2, marginRight: 5 }} />
                      提交与出片
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={productSubTab === "bgm"}
                      className={"ugc-subtab" + (productSubTab === "bgm" ? " is-active" : "")}
                      onClick={() => setProductSubTab("bgm")}
                    >
                      <Music size={14} style={{ verticalAlign: -2, marginRight: 5 }} />
                      BGM 管理
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={productSubTab === "subtitles"}
                      className={"ugc-subtab" + (productSubTab === "subtitles" ? " is-active" : "")}
                      onClick={() => setProductSubTab("subtitles")}
                    >
                      <Subtitles size={14} style={{ verticalAlign: -2, marginRight: 5 }} />
                      字幕管理
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={productSubTab === "history"}
                      className={"ugc-subtab" + (productSubTab === "history" ? " is-active" : "")}
                      onClick={() => setProductSubTab("history")}
                    >
                      <History size={14} style={{ verticalAlign: -2, marginRight: 5 }} />
                      历史记录 ({packageRuns.length})
                    </button>
                  </div>

                  {/* ---------- 子标签 1：提交与出片 ---------- */}
                  {productSubTab === "produce" && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 16, marginTop: 14 }}>
                      {creatingVideo ? (
                        <div>
                          <h4 style={{ margin: "0 0 10px" }}>新建商品视频</h4>
                          {(productDoc?.referenceImages?.length || 0) === 0 && (
                            <div
                              style={{
                                marginBottom: 12,
                                padding: "10px 12px",
                                borderRadius: 10,
                                background: "rgba(245, 158, 11, 0.14)",
                                border: "1px solid rgba(245, 158, 11, 0.4)",
                                color: "#fde68a",
                                fontSize: 12,
                                display: "flex",
                                justifyContent: "space-between",
                                alignItems: "center",
                                gap: 10,
                                flexWrap: "wrap",
                              }}
                            >
                              <span>提醒：当前商品尚未锁定商品参考图，直接出片容易导致商品外观变形。建议先在上方锁定 1–4 张多角度商品图。</span>
                              <button
                                type="button"
                                className="ugc-btn ugc-btn-sm"
                                onClick={() => setCreatingVideo(false)}
                              >
                                先去锁定商品图
                              </button>
                            </div>
                          )}
                          <div className="ugc-form-grid">
                            <div className="ugc-field">
                              <label>视频编号</label>
                              <input className="ugc-input" value={vNo} onChange={e => setVNo(e.target.value)} placeholder="v01" />
                            </div>
                            <div className="ugc-field">
                              <label>视频标题</label>
                              <input className="ugc-input" value={vTitle} onChange={e => setVTitle(e.target.value)} placeholder="早八快速提亮种草版" />
                            </div>
                            <div className="ugc-field">
                              <label>选择出镜人物（全局人物库）</label>
                              <select className="ugc-select" value={vCreatorId} onChange={e => setVCreatorId(e.target.value)}>
                                <option value="">不指定人物</option>
                                {allCreators.map(c => (
                                  <option key={c.creatorId} value={c.creatorId}>
                                    {c.name || c.creatorId}（{c.hasVoice ? "已锁音色" : "H3默认音色"}）
                                  </option>
                                ))}
                              </select>
                              {vCreatorId && (() => {
                                const dupVideos = productVideos
                                  .filter(([, v]) => v.creatorId && v.creatorId === vCreatorId)
                                  .map(([, v]) => v.videoNo);
                                if (!dupVideos.length) return null;
                                return (
                                  <div style={{ marginTop: 4, fontSize: 11, color: "#fbbf24" }}>
                                    提示：当前商品下 {dupVideos.join("、")} 已使用该达人，建议换人避免多条视频撞脸。
                                  </div>
                                );
                              })()}
                            </div>
                            <div className="ugc-field">
                              <label>画面比例</label>
                              <select className="ugc-select" value={vRatio} onChange={e => setVRatio(e.target.value)}>
                                <option value="9:16">9:16 竖屏（抖音/Reels/TikTok）</option>
                                <option value="16:9">16:9 横屏</option>
                                <option value="1:1">1:1 方形</option>
                                <option value="3:4">3:4 竖版</option>
                              </select>
                            </div>
                            <div className="ugc-field">
                              <label>出品清晰度</label>
                              <select className="ugc-select" value={vResolution} onChange={e => setVResolution(e.target.value)}>
                                {getResolutionOptions(vRatio).map(opt => (
                                  <option key={opt.value} value={opt.value}>
                                    {opt.label} · {opt.dims}（{opt.note}）
                                  </option>
                                ))}
                              </select>
                            </div>
                            <div className="ugc-field is-full">
                              <label>开头钩子 / 卖点切入角度</label>
                              <input className="ugc-input" value={vHook} onChange={e => setVHook(e.target.value)} placeholder="例如：熬夜黄气脸别再乱涂，这瓶 3 秒吸收不搓泥" />
                            </div>
                            <div className="ugc-field is-full">
                              <label>拍摄环境与光线</label>
                              <input className="ugc-input" value={vSetting} onChange={e => setVSetting(e.target.value)} />
                            </div>
                          </div>
                          <div className="ugc-actions" style={{ marginTop: 12 }}>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy || !vNo.trim()}
                              onClick={() => {
                                const targetPid = selectedProductSummary.productId;
                                const rawNo = vNo.trim();
                                const normNo = /^\d+$/.test(rawNo) ? `v${rawNo.padStart(2, "0")}` : rawNo;
                                void exec("create_video", {
                                  product_id: targetPid,
                                  video_no: rawNo,
                                  title: vTitle.trim(),
                                  creator_id: vCreatorId,
                                  hook_angle: vHook.trim(),
                                  setting: vSetting.trim(),
                                  ratio: vRatio,
                                  video_resolution: vResolution,
                                  target_seconds: vTargetSec,
                                }, "新建商品视频", async () => {
                                  setCreatingVideo(false);
                                  const latest = await readState<SummaryDoc>("summary").catch(() => null);
                                  const vids = latest?.value?.videos || {};
                                  const hit = Object.entries(vids).find(([, v]) => v.productId === targetPid && v.videoNo === normNo);
                                  if (hit?.[0]) {
                                    setSelectedVideoKey(hit[0]);
                                  }
                                });
                              }}
                            >
                              创建视频
                            </button>
                            <button type="button" className="ugc-btn" onClick={() => setCreatingVideo(false)}>取消</button>
                          </div>
                        </div>
                      ) : !videoDoc ? (
                        <div className="ugc-empty">该商品下还没有视频，点击上方「+ 新建视频」开始制作第一条带货短片。</div>
                      ) : (
                        <>
                          {/* 成片预览与下载 */}
                          {mediaUrl(videoDoc.mergedFile) && (() => {
                            const plannedSec = Math.round((videoDoc.clipOrder || []).reduce((s, cid) => s + Number(videoDoc.clips?.[cid]?.durationSeconds || 0), 0) * 10) / 10;
                            const realSec = mergedVideoDuration
                              || Number(videoDoc.mergedDurationSeconds || 0)
                              || Number(videoDoc.mergedQc?.probe?.durationSec || 0)
                              || plannedSec
                              || Number(videoDoc.targetSeconds || 0);
                            const displaySec = Math.round(realSec);
                            const showPlannedDiff = plannedSec > 0 && Math.abs(realSec - plannedSec) >= 0.8;
                            const firstClipId = (videoDoc.clipOrder || [])[0];
                            const firstClip = firstClipId ? videoDoc.clips?.[firstClipId] : undefined;
                            const firstKfObj = firstClip
                              ? (firstClip.keyframeTakes || []).find(t => t.takeId === firstClip.activeKeyframeTakeId) || (firstClip.keyframeTakes || [])[0]
                              : undefined;
                            const mergedPoster = mediaUrl(firstKfObj?.image);
                            const mergedPlaying = activeVideoKey === "merged";
                            return (
                            <div className="ugc-merged-box">
                              {mergedPlaying ? (
                                <video
                                  src={mediaUrl(videoDoc.mergedFile)}
                                  controls
                                  autoPlay
                                  playsInline
                                  preload="metadata"
                                  onLoadedMetadata={e => {
                                    const d = e.currentTarget.duration;
                                    if (Number.isFinite(d) && d > 0) {
                                      setMergedVideoDuration(Math.round(d * 10) / 10);
                                    }
                                  }}
                                />
                              ) : (
                                <button
                                  type="button"
                                  onClick={() => setActiveVideoKey("merged")}
                                  title="点击加载并播放成片（按需加载以节省带宽）"
                                  style={{
                                    position: "relative",
                                    width: 140,
                                    height: 220,
                                    borderRadius: 10,
                                    overflow: "hidden",
                                    border: "1px solid rgba(148,163,184,0.3)",
                                    background: "#0f172a",
                                    cursor: "pointer",
                                    padding: 0,
                                    flexShrink: 0,
                                    display: "flex",
                                    alignItems: "center",
                                    justifyContent: "center",
                                    color: "#f8fafc",
                                  }}
                                >
                                  {mergedPoster && !liteMode && (
                                    <img
                                      src={thumbUrl(mergedPoster, 320)}
                                      alt="成片封面"
                                      loading="lazy"
                                      decoding="async"
                                      style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "cover", opacity: 0.55 }}
                                    />
                                  )}
                                  <span style={{ position: "relative", zIndex: 1, display: "inline-flex", flexDirection: "column", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 600, background: "rgba(15,23,42,0.72)", padding: "8px 12px", borderRadius: 999 }}>
                                    <Play size={18} />
                                    点击播放成片
                                  </span>
                                </button>
                              )}
                              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                                <div style={{ fontSize: 15, fontWeight: 700 }}>{displaySec ? `${displaySec} 秒成片已合成` : "成片已合成"}</div>
                                <div className="ugc-card-sub">
                                  合成时间：{formatTime(videoDoc.mergedAt)} · 镜头数：{(videoDoc.mergedClips || []).length}{showPlannedDiff ? ` · 计划 ${plannedSec} 秒 / 实测 ${Math.round(realSec * 10) / 10} 秒` : ""}
                                </div>
                                <div className="ugc-tags">
                                  {videoDoc.mergedResolution?.label && (
                                    <span className="ugc-tag is-accent">
                                      {videoDoc.mergedResolution.label} · {videoDoc.mergedResolution.width}×{videoDoc.mergedResolution.height}
                                    </span>
                                  )}
                                  {videoDoc.mergedUpscaled && (
                                    <span className="ugc-tag is-accent">
                                      {videoDoc.mergedUpscaled.mode === "interpolate"
                                        ? `已补帧 · ${videoDoc.mergedUpscaled.targetFps || 30}fps`
                                        : videoDoc.mergedUpscaled.mode === "upscale"
                                          ? "已超分"
                                          : `已超分补帧 · ${videoDoc.mergedUpscaled.targetFps || 30}fps`}
                                    </span>
                                  )}
                                  <span className={"ugc-tag " + (videoDoc.bgmEnabled !== false && bgmTakes.length ? "is-accent" : "")}>
                                    {videoDoc.bgmEnabled !== false && bgmTakes.length ? `BGM 开启 (${Math.round((videoDoc.bgmVolume ?? 0.2) * 100)}%)` : "无 BGM"}
                                  </span>
                                  <span className={"ugc-tag " + (videoDoc.subtitleConfig?.enabled !== false ? "is-accent" : "")}>
                                    {videoDoc.subtitleConfig?.enabled !== false ? "字幕开启" : "无字幕"}
                                  </span>
                                  {videoDoc.mergedPostproc?.interpolate60fps && (
                                    <span className="ugc-tag is-accent">60fps 补帧（算法后处理）</span>
                                  )}
                                  {videoDoc.mergedPostproc?.upscale2k && (
                                    <span className="ugc-tag is-accent">2K AI 超分（算法后处理）</span>
                                  )}
                                </div>
                                <div className="ugc-actions" style={{ marginTop: 6 }}>
                                  <a
                                    className="ugc-btn ugc-btn-primary ugc-btn-sm"
                                    href={mediaUrl(videoDoc.mergedFile)}
                                    download={`${videoDoc.productId}_${videoDoc.videoNo}_final.mp4`}
                                    target="_blank"
                                    rel="noreferrer"
                                  >
                                    <Download size={14} /> 下载成片 MP4
                                  </a>
                                  <button
                                    type="button"
                                    className="ugc-btn ugc-btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void exec("upscale_video", {
                                      product_id: videoDoc.productId,
                                      video_no: videoDoc.videoNo,
                                      upscale_scope: "merged",
                                      postproc_mode: vPostprocMode,
                                      ...(vPostprocMode !== "upscale" ? { target_fps: vPostprocFps } : {}),
                                    }, vPostprocMode === "upscale" ? "成片超分" : vPostprocMode === "interpolate" ? `成片补帧 (${vPostprocFps}fps)` : `成片超分补帧 (${vPostprocFps}fps)`)}
                                  >
                                    <Sparkles size={14} /> {vPostprocMode === "upscale" ? "成片仅超分" : vPostprocMode === "interpolate" ? `成片仅补帧 (${vPostprocFps}fps)` : `成片超分补帧 (${vPostprocFps}fps)`}
                                  </button>
                                  <button
                                    type="button"
                                    className="ugc-btn ugc-btn-sm"
                                    disabled={isBusy}
                                    onClick={() => void exec("export_editing_plan", {
                                      product_id: videoDoc.productId,
                                      video_no: videoDoc.videoNo,
                                    }, "导出剪辑工程 (.otio)")}
                                  >
                                    导出 .otio 工程
                                  </button>
                                </div>
                              </div>
                            </div>
                            );
                          })()}
                          <div className="ugc-form-grid">
                            <div className="ugc-field">
                              <label>视频标题</label>
                              <input className="ugc-input" value={vTitle} onChange={e => setVTitle(e.target.value)} />
                            </div>
                            <div className="ugc-field">
                              <label>出镜人物</label>
                              <select className="ugc-select" value={vCreatorId} onChange={e => setVCreatorId(e.target.value)}>
                                <option value="">不指定人物</option>
                                {allCreators.map(c => (
                                  <option key={c.creatorId} value={c.creatorId}>
                                    {c.name || c.creatorId}（{c.hasVoice ? "已锁音色" : "H3默认音色"}）
                                  </option>
                                ))}
                              </select>
                              {vCreatorId && (() => {
                                const dupVideos = productVideos
                                  .filter(([, v]) => v.videoNo !== videoDoc.videoNo && v.creatorId && v.creatorId === vCreatorId)
                                  .map(([, v]) => v.videoNo);
                                if (!dupVideos.length) return null;
                                return (
                                  <div style={{ marginTop: 4, fontSize: 11, color: "#fbbf24" }}>
                                    提示：当前商品下 {dupVideos.join("、")} 已使用该达人，建议换人避免多条视频撞脸。
                                  </div>
                                );
                              })()}
                            </div>
                            <div className="ugc-field">
                              <label>出品清晰度</label>
                              <select className="ugc-select" value={vResolution} onChange={e => setVResolution(e.target.value)}>
                                {getResolutionOptions(videoDoc.ratio || vRatio).map(opt => (
                                  <option key={opt.value} value={opt.value}>
                                    {opt.label} · {opt.dims}（{opt.note}）
                                  </option>
                                ))}
                              </select>
                            </div>
                            <div className="ugc-field">
                              <label>商品参考图权重</label>
                              <select className="ugc-select" value={vRefWeight} onChange={e => setVRefWeight(e.target.value)}>
                                <option value="high">高（强锁定商品外观，推荐）</option>
                                <option value="medium">中（平衡还原与动作自然）</option>
                                <option value="low">低（优先动作流畅）</option>
                              </select>
                            </div>
                            <div className="ugc-field">
                              <label>开头钩子</label>
                              <input className="ugc-input" value={vHook} onChange={e => setVHook(e.target.value)} />
                            </div>
                          </div>

                          <div className="ugc-actions">
                            <button
                              type="button"
                              className="ugc-btn"
                              disabled={isBusy}
                              onClick={() => void exec("update_video", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                title: vTitle.trim(),
                                creator_id: vCreatorId,
                                hook_angle: vHook.trim(),
                                video_resolution: vResolution,
                                ref_weight: vRefWeight,
                              }, "保存视频配置")}
                            >
                              保存配置
                            </button>
                            <button
                              type="button"
                              className="ugc-btn"
                              disabled={isBusy}
                              onClick={() => void exec("generate_keyframes", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                              }, "批量生成首帧")}
                            >
                              <Sparkles size={14} /> 批量生成首帧
                            </button>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy}
                              onClick={() => void handleBatchRenderClips()}
                            >
                              <Film size={14} /> 并行批量出片
                            </button>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy}
                              onClick={() => {
                                const plannedSec = Math.round((videoDoc.clipOrder || []).reduce((s, cid) => s + Number(videoDoc.clips?.[cid]?.durationSeconds || 0), 0) * 10) / 10;
                                const secLabel = plannedSec > 0 ? `${plannedSec} 秒` : "";
                                const postTags = [
                                  postprocInterpolate ? "60fps补帧" : "",
                                  postprocUpscale ? "2K超分" : "",
                                ].filter(Boolean).join("+");
                                void exec("assemble_video", {
                                  product_id: videoDoc.productId,
                                  video_no: videoDoc.videoNo,
                                  video_resolution: vResolution,
                                  postproc_interpolate: postprocInterpolate,
                                  postproc_upscale: postprocUpscale,
                                }, `合成${secLabel}成片${postTags ? `（${postTags}）` : ""}`);
                              }}
                            >
                              合成成片 MP4
                            </button>
                            <select
                              className="ugc-select"
                              style={{ width: "auto" }}
                              aria-label="独立后处理模式"
                              value={vPostprocMode}
                              onChange={e => setVPostprocMode(e.target.value as "both" | "upscale" | "interpolate")}
                            >
                              <option value="both">超分 + 补帧</option>
                              <option value="upscale">仅超分（原帧率）</option>
                              <option value="interpolate">仅补帧（原分辨率）</option>
                            </select>
                            {vPostprocMode !== "upscale" && (
                              <select
                                className="ugc-select"
                                style={{ width: "auto" }}
                                aria-label="超分补帧目标帧率"
                                value={String(vPostprocFps)}
                                onChange={e => setVPostprocFps(Number(e.target.value) || 30)}
                              >
                                <option value="24">补帧 24fps</option>
                                <option value="30">补帧 30fps（推荐）</option>
                                <option value="60">补帧 60fps</option>
                              </select>
                            )}
                            <button
                              type="button"
                              className="ugc-btn"
                              disabled={isBusy}
                              title="仅对已出片分镜执行独立超分/补帧后处理，不重新生成视频"
                              onClick={() => void exec("upscale_video", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                upscale_scope: "clips",
                                postproc_mode: vPostprocMode,
                                ...(vPostprocMode !== "upscale" ? { target_fps: vPostprocFps } : {}),
                              }, vPostprocMode === "upscale" ? "批量仅超分" : vPostprocMode === "interpolate" ? `批量仅补帧 (${vPostprocFps}fps)` : `批量超分补帧 (${vPostprocFps}fps)`)}
                            >
                              <Sparkles size={14} /> {vPostprocMode === "upscale" ? "批量仅超分（不重出片）" : vPostprocMode === "interpolate" ? "批量仅补帧（不重出片）" : "批量超分补帧（不重出片）"}
                            </button>
                          </div>

                          <div
                            style={{
                              display: "flex",
                              alignItems: "center",
                              gap: 14,
                              flexWrap: "wrap",
                              padding: "8px 12px",
                              borderRadius: 10,
                              background: "rgba(15, 23, 42, 0.45)",
                              border: "1px solid rgba(148, 163, 184, 0.16)",
                              fontSize: 12,
                              color: "#cbd5e1",
                            }}
                          >
                            <span style={{ color: "#94a3b8", fontWeight: 600 }}>交付后处理（可选 · 算法后处理）：</span>
                            <label style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                              <input
                                type="checkbox"
                                checked={postprocInterpolate}
                                onChange={e => setPostprocInterpolate(e.target.checked)}
                              />
                              <span>60fps 补帧（RIFE）</span>
                            </label>
                            <label style={{ display: "inline-flex", alignItems: "center", gap: 6, cursor: "pointer" }}>
                              <input
                                type="checkbox"
                                checked={postprocUpscale}
                                onChange={e => setPostprocUpscale(e.target.checked)}
                              />
                              <span>2K AI 超分（RelayVSR）</span>
                            </label>
                            {(() => {
                              const order = videoDoc.clipOrder || [];
                              const missingKf = order.filter(cid => !(videoDoc.clips?.[cid]?.keyframeTakes?.length)).length;
                              const missingVid = order.filter(cid => !(videoDoc.clips?.[cid]?.takes?.length)).length;
                              const kfTargets = missingKf || order.length;
                              const vidTargets = missingVid || order.length;
                              const imgUnit = Number(packagePricing?.items?.image?.credits ?? 0.05);
                              const vidUnit = Number(packagePricing?.items?.video?.credits ?? 0.35);
                              const baseUnit = Number(packagePricing?.base ?? 0);
                              const kfPerClip = baseUnit + imgUnit;
                              const vidPerClip = baseUnit + imgUnit + vidUnit;
                              const lockedProdCount = productDoc?.referenceImages?.length || 0;
                              return (
                                <span style={{ marginLeft: "auto", color: "#94a3b8", fontSize: 11 }}>
                                  {lockedProdCount > 0 ? `已复用 ${lockedProdCount} 张锁定商品图 · ` : ""}
                                  预估上限：首帧 ≈ {(kfTargets * kfPerClip).toFixed(2)}（{kfTargets}镜） · 出片 ≈ {(vidTargets * vidPerClip).toFixed(2)}（{vidTargets}镜） · 合片 0{postprocInterpolate || postprocUpscale ? "+后处理" : ""} · 失败不扣费
                                </span>
                              );
                            })()}
                          </div>

                          {Object.keys(batchClipStates).length > 0 && (
                            <div
                              style={{
                                display: "flex",
                                alignItems: "center",
                                gap: 8,
                                flexWrap: "wrap",
                                padding: "8px 12px",
                                borderRadius: 10,
                                background: "rgba(30, 41, 59, 0.65)",
                                border: "1px solid rgba(148, 163, 184, 0.2)",
                                fontSize: 12,
                              }}
                            >
                              <strong style={{ color: "#e2e8f0" }}>批量出片进度：</strong>
                              {Object.entries(batchClipStates).map(([cid, st]) => {
                                const labelMap = {
                                  queued: "排队中",
                                  running: "生成中",
                                  retrying: "重试中",
                                  done: "已完成",
                                  failed: "失败",
                                } as const;
                                const colorMap = {
                                  queued: "#94a3b8",
                                  running: "#38bdf8",
                                  retrying: "#fbbf24",
                                  done: "#4ade80",
                                  failed: "#f87171",
                                } as const;
                                return (
                                  <span
                                    key={cid}
                                    title={st.error || ""}
                                    style={{
                                      padding: "2px 8px",
                                      borderRadius: 999,
                                      border: `1px solid ${colorMap[st.status]}`,
                                      color: colorMap[st.status],
                                      fontSize: 11,
                                    }}
                                  >
                                    {cid}：{labelMap[st.status]}
                                  </span>
                                );
                              })}
                            </div>
                          )}
                          <div>
                            <h4 style={{ margin: "0 0 10px" }}>分镜列表（{(videoDoc.clipOrder || []).length} 镜）</h4>
                            {!(videoDoc.clipOrder || []).length ? (
                              <div className="ugc-empty">暂无分镜，可展开下方「编辑镜头表」添加镜头。</div>
                            ) : (
                              <div className="ugc-clip-grid">
                                {(videoDoc.clipOrder || []).map((cid, clipIdx) => {
                                  const clip = videoDoc.clips?.[cid];
                                  if (!clip) return null;
                                  const activeKf = clip.keyframeTakes?.find(t => t.takeId === clip.activeKeyframeTakeId) || clip.keyframeTakes?.[clip.keyframeTakes.length - 1];
                                  const activeTake = clip.takes?.find(t => t.takeId === clip.activeTakeId) || clip.takes?.[clip.takes.length - 1];
                                  const kfUrl = mediaUrl(activeKf?.image);
                                  const lastFrameUrl = mediaUrl(clip.lastFrameImage);
                                  const vidUrl = mediaUrl(activeTake?.video);
                                  const nextClipId = (videoDoc.clipOrder || [])[clipIdx + 1];
                                  const nextClip = nextClipId ? videoDoc.clips?.[nextClipId] : null;
                                  const nextActiveKf = nextClip
                                    ? (nextClip.keyframeTakes?.find(t => t.takeId === nextClip.activeKeyframeTakeId) || nextClip.keyframeTakes?.[nextClip.keyframeTakes.length - 1])
                                    : null;
                                  return (
                                    <div key={cid} className="ugc-clip-card">
                                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                        <strong>{cid} · {clip.durationSeconds || 5}s</strong>
                                        <div style={{ display: "flex", gap: 4, alignItems: "center" }}>
                                          {batchClipStates[cid] && (() => {
                                            const rawStatus = batchClipStates[cid].status;
                                            const effectiveStatus = rawStatus === "failed" && !actionBusy && Boolean(activeTake)
                                              ? "done"
                                              : rawStatus;
                                            return (
                                              <span
                                                className={"ugc-tag" + (effectiveStatus === "done" ? " is-accent" : "")}
                                                title={effectiveStatus === "failed" ? (batchClipStates[cid].error || "") : ""}
                                              >
                                                {effectiveStatus === "queued" ? "排队中"
                                                  : effectiveStatus === "running" ? "生成中…"
                                                  : effectiveStatus === "retrying" ? "重试中…"
                                                  : effectiveStatus === "done" ? "已完成"
                                                  : "失败"}
                                              </span>
                                            );
                                          })()}
                                          {(activeTake?.isUpscaled || activeTake?.isInterpolated || activeTake?.upscaledFrom) && (
                                            <span className="ugc-tag is-accent">
                                              {activeTake.isUpscaled && activeTake.isInterpolated
                                                ? `已超分 · ${activeTake.targetFps || 30}fps`
                                                : activeTake.isInterpolated
                                                  ? `已补帧 · ${activeTake.targetFps || 30}fps`
                                                  : "已超分"}
                                            </span>
                                          )}
                                          {lastFrameUrl && (
                                            <span className="ugc-tag is-accent" title="已绑定尾帧参考图，出片将走首尾帧平滑过渡">
                                              首尾帧
                                            </span>
                                          )}
                                          <span className="ugc-tag">{clip.shotType || "talking_head"}</span>
                                        </div>
                                      </div>
                                      <div className="ugc-card-sub" style={{ margin: 0 }}>{clip.spokenLine || clip.visualBrief || "无台词"}</div>
                                      <div className="ugc-clip-media">
                                        {kfUrl ? <img src={thumbUrl(kfUrl, 480)} alt={`${cid} 首帧`} loading="lazy" decoding="async" /> : <div className="ugc-empty" style={{ padding: 12 }}>未生首帧</div>}
                                        {vidUrl ? (
                                          activeVideoKey === `clip:${cid}` ? (
                                            <video src={vidUrl} controls autoPlay playsInline preload="metadata" />
                                          ) : (
                                            <button
                                              type="button"
                                              onClick={() => setActiveVideoKey(`clip:${cid}`)}
                                              title="点击加载并播放本镜视频（不自动预加载以节省带宽）"
                                              style={{
                                                position: "relative",
                                                width: "100%",
                                                minHeight: 160,
                                                borderRadius: 8,
                                                overflow: "hidden",
                                                border: "1px solid rgba(148,163,184,0.28)",
                                                background: "#0f172a",
                                                cursor: "pointer",
                                                padding: 0,
                                                display: "flex",
                                                alignItems: "center",
                                                justifyContent: "center",
                                                color: "#f8fafc",
                                              }}
                                            >
                                              {kfUrl && !liteMode && (
                                                <img
                                                  src={thumbUrl(kfUrl, 320)}
                                                  alt={`${cid} 封面`}
                                                  loading="lazy"
                                                  decoding="async"
                                                  style={{ position: "absolute", inset: 0, width: "100%", height: "100%", objectFit: "cover", opacity: 0.42 }}
                                                />
                                              )}
                                              <span style={{ position: "relative", zIndex: 1, display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12, fontWeight: 600, background: "rgba(15,23,42,0.78)", padding: "7px 12px", borderRadius: 999 }}>
                                                <Play size={14} /> 点击播放
                                              </span>
                                            </button>
                                          )
                                        ) : <div className="ugc-empty" style={{ padding: 12 }}>未出片</div>}
                                      </div>
                                      <div
                                        style={{
                                          display: "flex",
                                          alignItems: "center",
                                          justifyContent: "space-between",
                                          gap: 8,
                                          flexWrap: "wrap",
                                          padding: "6px 8px",
                                          borderRadius: 8,
                                          background: lastFrameUrl ? "rgba(249,115,22,0.08)" : "rgba(15,23,42,0.38)",
                                          border: `1px solid ${lastFrameUrl ? "rgba(249,115,22,0.35)" : "rgba(148,163,184,0.16)"}`,
                                          fontSize: 12,
                                        }}
                                      >
                                        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                          {lastFrameUrl ? (
                                            <img
                                              src={thumbUrl(lastFrameUrl, 160)}
                                              alt={`${cid} 尾帧`}
                                              title="当前尾帧参考图"
                                              loading="lazy"
                                              decoding="async"
                                              style={{ width: 32, height: 44, objectFit: "cover", borderRadius: 4, border: "1px solid rgba(249,115,22,0.6)" }}
                                            />
                                          ) : null}
                                          <span style={{ color: lastFrameUrl ? "#fdba74" : "#94a3b8" }}>
                                            {lastFrameUrl ? "已设尾帧参考（出片首尾帧过渡）" : "尾帧参考（可选，不设则仅首帧参考）"}
                                          </span>
                                        </div>
                                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                          <label
                                            className="ugc-btn ugc-btn-sm"
                                            style={{ cursor: isBusy ? "not-allowed" : "pointer", opacity: isBusy ? 0.55 : 1, margin: 0 }}
                                          >
                                            <Upload size={12} /> {lastFrameUrl ? "换尾帧" : "上传尾帧"}
                                            <input
                                              type="file"
                                              accept="image/*"
                                              disabled={isBusy}
                                              style={{ display: "none" }}
                                              onChange={e => {
                                                const files = e.target.files;
                                                e.currentTarget.value = "";
                                                void handleUpload("image", files, refs => {
                                                  if (!refs.length) return;
                                                  void exec("update_video", {
                                                    product_id: videoDoc.productId,
                                                    video_no: videoDoc.videoNo,
                                                    clip_id: cid,
                                                    last_frame_image: [refs[0]],
                                                  }, `设置 ${cid} 尾帧参考`);
                                                });
                                              }}
                                            />
                                          </label>
                                          {nextActiveKf?.image && (
                                            <button
                                              type="button"
                                              className="ugc-btn ugc-btn-sm"
                                              disabled={isBusy}
                                              title={`直接把下一镜（${nextClipId}）的首帧设为本镜尾帧，实现无缝衔接`}
                                              onClick={() => void exec("update_video", {
                                                product_id: videoDoc.productId,
                                                video_no: videoDoc.videoNo,
                                                clip_id: cid,
                                                last_frame_image: [nextActiveKf.image],
                                              }, `用 ${nextClipId} 首帧作 ${cid} 尾帧`)}
                                            >
                                              用下镜首帧
                                            </button>
                                          )}
                                          {lastFrameUrl && (
                                            <button
                                              type="button"
                                              className="ugc-btn ugc-btn-sm"
                                              disabled={isBusy}
                                              onClick={() => void exec("update_video", {
                                                product_id: videoDoc.productId,
                                                video_no: videoDoc.videoNo,
                                                clip_id: cid,
                                                clear_last_frame: true,
                                              }, `清空 ${cid} 尾帧参考`)}
                                            >
                                              清空尾帧
                                            </button>
                                          )}
                                        </div>
                                      </div>
                                      {activeKf?.qaCheck && (activeKf.qaCheck.items?.length || activeKf.qaCheck.issues?.length) ? (
                                        <details style={{ fontSize: 12, margin: "4px 0", padding: "6px 8px", borderRadius: 8, background: activeKf.qaCheck.passed !== false ? "rgba(34,197,94,0.08)" : "rgba(239,68,68,0.12)", border: `1px solid ${activeKf.qaCheck.passed !== false ? "rgba(34,197,94,0.3)" : "rgba(239,68,68,0.4)"}` }}>
                                          <summary style={{ cursor: "pointer", fontWeight: 600, color: activeKf.qaCheck.passed !== false ? "#86efac" : "#fca5a5" }}>
                                            首帧商品核对清单：{activeKf.qaCheck.passed !== false ? "已通过" : `未通过（${activeKf.qaCheck.issues?.length || 1} 项）`}
                                            {activeKf.qaCheck.attempts && activeKf.qaCheck.attempts > 1 ? ` · 自动重抽 ${activeKf.qaCheck.attempts - 1} 次` : ""}
                                            {activeKf.qaCheck.items?.length ? `（${activeKf.qaCheck.items.length} 项）` : ""}
                                          </summary>
                                          <ul style={{ margin: "6px 0 0 16px", padding: 0, display: "flex", flexDirection: "column", gap: 3 }}>
                                            {(activeKf.qaCheck.items || []).map((item, idx) => (
                                              <li key={idx} style={{ color: item.passed ? "#cbd5e1" : "#fca5a5" }}>
                                                {item.passed ? "✓" : "✗"} {item.feature}{item.note ? `（${item.note}）` : ""}
                                              </li>
                                            ))}
                                          </ul>
                                          {activeKf.qaCheck.passed === false && (
                                            <button
                                              type="button"
                                              className="ugc-btn ugc-btn-sm"
                                              style={{ marginTop: 6 }}
                                              disabled={isBusy}
                                              onClick={() => void exec("generate_keyframe", {
                                                product_id: videoDoc.productId,
                                                video_no: videoDoc.videoNo,
                                                clip_id: cid,
                                                director_notes: `必须修正以下商品特征问题：${(activeKf.qaCheck?.issues || []).join("；")}`,
                                              }, `修正重抽 ${cid} 首帧`)}
                                            >
                                              按核对问题重抽首帧
                                            </button>
                                          )}
                                        </details>
                                      ) : null}
                                      <div className="ugc-actions">
                                        <button
                                          type="button"
                                          className="ugc-btn ugc-btn-sm"
                                          disabled={isBusy}
                                          onClick={() => void exec("generate_keyframe", {
                                            product_id: videoDoc.productId,
                                            video_no: videoDoc.videoNo,
                                            clip_id: cid,
                                          }, `生成 ${cid} 首帧`)}
                                        >
                                          生首帧
                                        </button>
                                        <button
                                          type="button"
                                          className="ugc-btn ugc-btn-primary ugc-btn-sm"
                                          disabled={isBusy}
                                          onClick={() => void exec("produce_clip", {
                                            product_id: videoDoc.productId,
                                            video_no: videoDoc.videoNo,
                                            clip_id: cid,
                                            video_resolution: vResolution,
                                            ref_weight: vRefWeight,
                                          }, `生成 ${cid} 视频`)}
                                        >
                                          出本镜
                                        </button>
                                        {kfUrl && (
                                          <>
                                            <a className="ugc-btn ugc-btn-sm" href={kfUrl} download={`${videoDoc.productId}_${videoDoc.videoNo}_${cid}_kf.png`} target="_blank" rel="noreferrer">
                                              <Download size={12} /> 下载首帧
                                            </a>
                                            {activeKf?.image && (
                                              <button
                                                type="button"
                                                className="ugc-btn ugc-btn-sm"
                                                disabled={isBusy}
                                                onClick={() => void exec("lock_product_image", {
                                                  product_id: videoDoc.productId,
                                                  product_images: [activeKf.image],
                                                  lock_mode: "append",
                                                }, `保存 ${cid} 首帧为商品图`)}
                                              >
                                                <Lock size={12} /> 存为商品图
                                              </button>
                                            )}
                                          </>
                                        )}
                                        {vidUrl && (
                                          <>
                                            <button
                                              type="button"
                                              className="ugc-btn ugc-btn-sm"
                                              disabled={isBusy}
                                              title="仅对当前单镜视频做独立超分/补帧后处理，不重新出片"
                                              onClick={() => void exec("upscale_clip", {
                                                product_id: videoDoc.productId,
                                                video_no: videoDoc.videoNo,
                                                clip_id: cid,
                                                postproc_mode: vPostprocMode,
                                                ...(vPostprocMode !== "upscale" ? { target_fps: vPostprocFps } : {}),
                                              }, `${cid} ${vPostprocMode === "upscale" ? "仅超分" : vPostprocMode === "interpolate" ? `仅补帧 (${vPostprocFps}fps)` : `超分补帧 (${vPostprocFps}fps)`}`)}
                                            >
                                              <Sparkles size={12} /> {vPostprocMode === "upscale" ? "仅超分" : vPostprocMode === "interpolate" ? "仅补帧" : "超分补帧"}
                                            </button>
                                            <a className="ugc-btn ugc-btn-sm" href={vidUrl} download={`${videoDoc.productId}_${videoDoc.videoNo}_${cid}.mp4`} target="_blank" rel="noreferrer">
                                              <Download size={12} /> 下载视频
                                            </a>
                                          </>
                                        )}
                                      </div>
                                      {(activeTake?.generationInput || activeKf?.generationInput) && (
                                        <details style={{ fontSize: 12, marginTop: 4 }}>
                                          <summary style={{ cursor: "pointer", color: "#94a3b8" }}>查看本次生成实际输入（模型/提示词/参考图/参数）</summary>
                                          <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6, padding: 8, borderRadius: 8, background: "rgba(15,23,42,0.55)" }}>
                                            {[
                                              activeTake?.generationInput ? { label: "视频出片", meta: activeTake.generationInput } : null,
                                              activeKf?.generationInput ? { label: "首帧生图", meta: activeKf.generationInput } : null,
                                            ].filter(Boolean).map(entry => entry && (
                                              <div key={entry.label} style={{ borderBottom: "1px solid rgba(255,255,255,0.06)", paddingBottom: 6 }}>
                                                <div style={{ fontWeight: 600, marginBottom: 2 }}>
                                                  {entry.label} · 模型：{entry.meta.model || "默认"}
                                                </div>
                                                {entry.meta.params && (
                                                  <div style={{ color: "#94a3b8", fontSize: 11, marginBottom: 4 }}>
                                                    参数：{JSON.stringify(entry.meta.params)}
                                                  </div>
                                                )}
                                                {(entry.meta.firstFrame || entry.meta.lastFrame || (entry.meta.refImages && entry.meta.refImages.length > 0)) && (
                                                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 4 }}>
                                                    {entry.meta.firstFrame && (
                                                      <img src={thumbUrl(entry.meta.firstFrame, 160)} alt="首帧" title="首帧输入" loading="lazy" decoding="async" style={{ width: 40, height: 54, objectFit: "cover", borderRadius: 4, border: "1px solid #38bdf8" }} />
                                                    )}
                                                    {entry.meta.lastFrame && (
                                                      <img src={thumbUrl(entry.meta.lastFrame, 160)} alt="尾帧" title="尾帧输入" loading="lazy" decoding="async" style={{ width: 40, height: 54, objectFit: "cover", borderRadius: 4, border: "1px solid #f97316" }} />
                                                    )}
                                                    {(entry.meta.refImages || []).map((ru, rIdx) => (
                                                      <img key={`${ru}-${rIdx}`} src={thumbUrl(ru, 160)} alt={`参考图${rIdx + 1}`} title={`参考图 #${rIdx + 1}`} loading="lazy" decoding="async" style={{ width: 40, height: 54, objectFit: "cover", borderRadius: 4 }} />
                                                    ))}
                                                  </div>
                                                )}
                                                {entry.meta.prompt && (
                                                  <pre style={{ margin: 0, whiteSpace: "pre-wrap", fontSize: 11, color: "#cbd5e1", maxHeight: 110, overflow: "auto" }}>{entry.meta.prompt}</pre>
                                                )}
                                              </div>
                                            ))}
                                          </div>
                                        </details>
                                      )}
                                      {Array.isArray(clip.takes) && clip.takes.length > 1 && (
                                        <div className="ugc-actions">
                                          <span className="ugc-card-sub" style={{ margin: 0 }}>选片：</span>
                                          {clip.takes.map((t, idx) => (
                                            <button
                                              key={t.takeId}
                                              type="button"
                                              className={"ugc-btn ugc-btn-sm" + (activeTake?.takeId === t.takeId ? " ugc-btn-primary" : "")}
                                              disabled={isBusy}
                                              onClick={() => void exec("select_take", {
                                                product_id: videoDoc.productId,
                                                video_no: videoDoc.videoNo,
                                                clip_id: cid,
                                                take_id: t.takeId,
                                              }, `切换 ${cid} 成片版本`)}
                                            >
                                              v{idx + 1}{t.isUpscaled && t.isInterpolated ? " · 超分补帧" : t.isInterpolated ? " · 补帧" : (t.isUpscaled || t.upscaledFrom) ? " · 超分" : ""}
                                            </button>
                                          ))}
                                        </div>
                                      )}
                                    </div>
                                  );
                                })}
                              </div>
                            )}
                          </div>

                          <details className="ugc-details">
                            <summary>高级：编辑 / 批量导入镜头表（JSON）</summary>
                            <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 8 }}>
                              <textarea className="ugc-textarea" style={{ minHeight: 140, fontFamily: "monospace", fontSize: 12 }} value={vClipsJson} onChange={e => setVClipsJson(e.target.value)} />
                              <div className="ugc-actions">
                                <button
                                  type="button"
                                  className="ugc-btn ugc-btn-sm"
                                  disabled={isBusy}
                                  onClick={() => {
                                    let parsed: unknown;
                                    try {
                                      parsed = JSON.parse(vClipsJson);
                                    } catch {
                                      setLocalError("镜头表 JSON 格式无效，请检查逗号、引号与括号。");
                                      return;
                                    }
                                    void exec("update_video", {
                                      product_id: videoDoc.productId,
                                      video_no: videoDoc.videoNo,
                                      clips: parsed,
                                    }, "保存镜头表");
                                  }}
                                >
                                  保存镜头表
                                </button>
                              </div>
                            </div>
                          </details>
                        </>
                      )}
                    </div>
                  )}

                  {/* ---------- 子标签 2：BGM 管理 ---------- */}
                  {productSubTab === "bgm" && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 16, marginTop: 14 }}>
                      {!videoDoc ? (
                        <div className="ugc-empty">请先在「提交与出片」中创建或选择一条商品视频。</div>
                      ) : (
                        <>
                          <div className="ugc-bgm-row">
                            <label className="ugc-checkbox">
                              <input type="checkbox" checked={bgmEnabled} onChange={e => setBgmEnabled(e.target.checked)} />
                              合片时启用背景音乐（BGM）
                            </label>
                            <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                              <span className="ugc-card-sub" style={{ margin: 0 }}>音量：{Math.round(bgmVolume * 100)}%</span>
                              <input type="range" min={0.05} max={0.6} step={0.05} value={bgmVolume} onChange={e => setBgmVolume(Number(e.target.value))} />
                              <button
                                type="button"
                                className="ugc-btn ugc-btn-primary ugc-btn-sm"
                                disabled={isBusy}
                                onClick={() => void exec("manage_bgm", {
                                  product_id: videoDoc.productId,
                                  video_no: videoDoc.videoNo,
                                  bgm_mode: "toggle",
                                  bgm_enabled: bgmEnabled,
                                  bgm_volume: bgmVolume,
                                }, "保存 BGM 设置")}
                              >
                                保存设置
                              </button>
                              <button
                                type="button"
                                className="ugc-btn ugc-btn-sm"
                                disabled={isBusy}
                                onClick={() => void exec("manage_bgm", {
                                  product_id: videoDoc.productId,
                                  video_no: videoDoc.videoNo,
                                  bgm_mode: "clear",
                                }, "静音/清空 BGM")}
                              >
                                静音清空
                              </button>
                            </div>
                          </div>

                          <div>
                            <h4 style={{ margin: "0 0 8px" }}>已有 BGM 版本（{bgmTakes.length}）</h4>
                            {!bgmTakes.length ? (
                              <div className="ugc-empty">暂无 BGM，可在下方 AI 生成一版，或上传自有音频。</div>
                            ) : (
                              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                                {bgmTakes.map((t, idx) => {
                                  const active = videoDoc.bgmEnabled !== false && (videoDoc.activeBgmId === t.takeId || (!videoDoc.activeBgmId && idx === bgmTakes.length - 1));
                                  const url = mediaUrl(t.audio);
                                  return (
                                    <div key={t.takeId} className={"ugc-bgm-row" + (active ? " is-active" : "")}>
                                      <div style={{ display: "flex", flexDirection: "column", gap: 4, flex: 1, minWidth: 200 }}>
                                        <div style={{ fontSize: 13, fontWeight: 600 }}>
                                          #{idx + 1} · {t.stylePreset || "custom"} {active && <span className="ugc-tag is-accent">当前生效</span>}
                                        </div>
                                        <div className="ugc-card-sub" style={{ margin: 0 }}>{t.prompt || t.source || ""}</div>
                                      </div>
                                      {url && <audio controls src={url} style={{ height: 34 }} />}
                                      {!active && (
                                        <button
                                          type="button"
                                          className="ugc-btn ugc-btn-sm"
                                          disabled={isBusy}
                                          onClick={() => void exec("manage_bgm", {
                                            product_id: videoDoc.productId,
                                            video_no: videoDoc.videoNo,
                                            bgm_mode: "select",
                                            take_id: t.takeId,
                                          }, "切换 BGM 版本")}
                                        >
                                          切换使用
                                        </button>
                                      )}
                                    </div>
                                  );
                                })}
                              </div>
                            )}
                          </div>

                          <div className="ugc-form-grid">
                            <div className="ugc-field">
                              <label>AI 生成新 BGM · 风格预设</label>
                              <select className="ugc-select" value={bgmStyle} onChange={e => setBgmStyle(e.target.value)}>
                                <option value="upbeat_acoustic">轻快原声吉他（推荐）</option>
                                <option value="energetic_pop">活力潮流流行</option>
                                <option value="warm_lofi">温暖治愈 Lo-Fi</option>
                                <option value="minimal_piano">极简舒缓钢琴</option>
                                <option value="tech_modern">现代数码电子</option>
                              </select>
                            </div>
                            <div className="ugc-field">
                              <label>自定义音乐描述（可选，留空走预设）</label>
                              <input className="ugc-input" value={bgmPrompt} onChange={e => setBgmPrompt(e.target.value)} placeholder="例如：轻快夏日海风吉他，纯音乐无人声" />
                            </div>
                          </div>
                          <div className="ugc-actions">
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy}
                              onClick={() => void exec("generate_bgm", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                bgm_style: bgmStyle,
                                ...(bgmPrompt.trim() ? { bgm_prompt: bgmPrompt.trim() } : {}),
                              }, "AI 生成新 BGM")}
                            >
                              <Sparkles size={14} /> AI 生成新 BGM
                            </button>
                          </div>

                          <div className="ugc-form-grid" style={{ paddingTop: 10, borderTop: "1px solid rgba(255,255,255,0.07)" }}>
                            <div className="ugc-field">
                              <label>上传自有 BGM 音频文件</label>
                              <input type="file" accept="audio/*" className="ugc-input" onChange={e => void handleUpload("audio", e.target.files, refs => setBgmUploadedAudio(refs))} />
                            </div>
                            <div className="ugc-field">
                              <label>或粘贴自有 BGM 直链 URL</label>
                              <input className="ugc-input" value={bgmUploadUrl} onChange={e => setBgmUploadUrl(e.target.value)} placeholder="https://..." />
                            </div>
                          </div>
                          <div className="ugc-actions">
                            <button
                              type="button"
                              className="ugc-btn"
                              disabled={isBusy || (!bgmUploadedAudio.length && !bgmUploadUrl.trim())}
                              onClick={() => void exec("manage_bgm", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                bgm_mode: "upload",
                                bgm_audio: bgmUploadedAudio.length ? bgmUploadedAudio : bgmUploadUrl.trim(),
                              }, "绑定自有 BGM", () => {
                                setBgmUploadedAudio([]);
                                setBgmUploadUrl("");
                              })}
                            >
                              <Upload size={14} /> 绑定自有 BGM
                            </button>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy}
                              onClick={() => void exec("assemble_video", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                video_resolution: vResolution,
                                postproc_interpolate: postprocInterpolate,
                                postproc_upscale: postprocUpscale,
                              }, "用当前 BGM 重新合成成片")}
                            >
                              重新合成成片
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  )}

                  {/* ---------- 子标签 3：字幕管理 ---------- */}
                  {productSubTab === "subtitles" && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 16, marginTop: 14 }}>
                      {!videoDoc ? (
                        <div className="ugc-empty">请先在「提交与出片」中创建或选择一条商品视频。</div>
                      ) : (
                        <>
                          {/* 实时字幕效果预览条 */}
                          <div
                            style={{
                              position: "relative",
                              height: 150,
                              borderRadius: 12,
                              background: "linear-gradient(180deg, #1b2232 0%, #10141e 100%)",
                              border: "1px solid rgba(255,255,255,0.12)",
                              overflow: "hidden",
                            }}
                          >
                            <span style={{ position: "absolute", top: 8, left: 10, fontSize: 11, color: "#94a3b8" }}>
                              实时位置与排版预览（距顶部 {subYPercent}% · {subMaxLines}行上限 · 行距 {subLineHeight.toFixed(2)}×）
                            </span>
                            {subEnabled && (
                              <div
                                style={{
                                  position: "absolute",
                                  left: subAlign === "left" ? "6%" : subAlign === "right" ? "auto" : "50%",
                                  right: subAlign === "right" ? "6%" : "auto",
                                  top: `${Math.max(18, Math.min(88, subYPercent))}%`,
                                  transform: subAlign === "center" ? "translate(-50%, -50%)" : "translateY(-50%)",
                                  textAlign: subAlign,
                                  fontWeight: 800,
                                  fontSize: Math.max(13, Math.min(28, Math.round(subCustomPx * 0.36))),
                                  lineHeight: subLineHeight,
                                  color: subColor,
                                  padding: subBox ? "4px 10px" : 0,
                                  borderRadius: subBox ? 6 : 0,
                                  background: subBox ? "rgba(0,0,0,0.65)" : "transparent",
                                  textShadow: subBorderW > 0 ? `0 0 ${subBorderW}px #000, 0 2px 4px rgba(0,0,0,0.9)` : "none",
                                  whiteSpace: "pre-line",
                                  maxWidth: "88%",
                                }}
                              >
                                {subMaxLines === 1 ? "早八提亮不暗沉，3秒吸收不搓泥！" : "早八提亮不暗沉\n3秒吸收完全不搓泥！"}
                              </div>
                            )}
                          </div>

                          <div className="ugc-form-grid">
                            <div className="ugc-field is-full">
                              <label className="ugc-checkbox">
                                <input type="checkbox" checked={subEnabled} onChange={e => setSubEnabled(e.target.checked)} />
                                合片时自动压制字幕
                              </label>
                            </div>

                            <div className="ugc-field">
                              <label>字号预设</label>
                              <select
                                className="ugc-select"
                                value={subSize}
                                onChange={e => {
                                  const v = e.target.value;
                                  setSubSize(v);
                                  if (v === "small") setSubCustomPx(38);
                                  else if (v === "medium") setSubCustomPx(48);
                                  else if (v === "large") setSubCustomPx(54);
                                  else if (v === "xlarge") setSubCustomPx(64);
                                }}
                              >
                                <option value="large">大号 · 54px（带货推荐）</option>
                                <option value="xlarge">特大 · 64px</option>
                                <option value="medium">中号 · 48px</option>
                                <option value="small">小号 · 38px</option>
                                <option value="custom">自定义像素（{subCustomPx}px）</option>
                              </select>
                            </div>

                            <div className="ugc-field">
                              <label>精确字号：{subCustomPx}px</label>
                              <input
                                type="range"
                                min={24}
                                max={96}
                                step={2}
                                value={subCustomPx}
                                onChange={e => { setSubCustomPx(Number(e.target.value)); setSubSize("custom"); }}
                              />
                            </div>

                            <div className="ugc-field">
                              <label>位置预设</label>
                              <select
                                className="ugc-select"
                                value={subPosition}
                                onChange={e => {
                                  const v = e.target.value;
                                  setSubPosition(v);
                                  if (v === "bottom") setSubYPercent(84);
                                  else if (v === "lower_third") setSubYPercent(74);
                                  else if (v === "center") setSubYPercent(50);
                                  else if (v === "top") setSubYPercent(12);
                                }}
                              >
                                <option value="bottom">底部居中（距顶 84%，推荐）</option>
                                <option value="lower_third">中下黄金位（距顶 74%）</option>
                                <option value="center">画面正中（距顶 50%）</option>
                                <option value="top">画面顶部（距顶 12%）</option>
                                <option value="custom">自定义垂直位置（{subYPercent}%）</option>
                              </select>
                            </div>

                            <div className="ugc-field">
                              <label>精确垂直位置：距顶部 {subYPercent}%</label>
                              <input
                                type="range"
                                min={8}
                                max={92}
                                step={1}
                                value={subYPercent}
                                onChange={e => { setSubYPercent(Number(e.target.value)); setSubPosition("custom"); }}
                              />
                            </div>

                            <div className="ugc-field">
                              <label>水平对齐</label>
                              <select className="ugc-select" value={subAlign} onChange={e => setSubAlign(e.target.value as "center" | "left" | "right")}>
                                <option value="center">居中对齐（推荐）</option>
                                <option value="left">左对齐</option>
                                <option value="right">右对齐</option>
                              </select>
                            </div>

                            <div className="ugc-field">
                              <label>最大行数</label>
                              <select className="ugc-select" value={String(subMaxLines)} onChange={e => setSubMaxLines(Number(e.target.value))}>
                                <option value="1">严格单行（1 行）</option>
                                <option value="2">最多 2 行（推荐）</option>
                                <option value="3">最多 3 行</option>
                              </select>
                            </div>

                            <div className="ugc-field">
                              <label>行距倍数：{subLineHeight.toFixed(2)}×（1.06 为紧凑 1.0 视觉）</label>
                              <input
                                type="range"
                                min={0.95}
                                max={1.6}
                                step={0.02}
                                value={subLineHeight}
                                onChange={e => setSubLineHeight(Number(e.target.value))}
                              />
                            </div>

                            <div className="ugc-field">
                              <label>单条自动拆句字数上限：{subMaxChars} 字</label>
                              <input
                                type="range"
                                min={8}
                                max={30}
                                step={1}
                                value={subMaxChars}
                                onChange={e => setSubMaxChars(Number(e.target.value))}
                              />
                            </div>

                            <div className="ugc-field">
                              <label>样式预设</label>
                              <select
                                className="ugc-select"
                                value={subStyle}
                                onChange={e => {
                                  const v = e.target.value;
                                  setSubStyle(v);
                                  if (v === "bold_outline") { setSubColor("#FFFFFF"); setSubBox(false); }
                                  else if (v === "yellow_outline") { setSubColor("#FFE44D"); setSubBox(false); }
                                  else if (v === "box") { setSubColor("#FFFFFF"); setSubBox(true); }
                                }}
                              >
                                <option value="bold_outline">粗体白字黑描边（UGC 推荐）</option>
                                <option value="yellow_outline">粗体黄字黑描边（高对比吸睛）</option>
                                <option value="box">粗体白字半透明黑底条</option>
                                <option value="custom">自定义配色</option>
                              </select>
                            </div>

                            <div className="ugc-field">
                              <label>文字颜色 & 描边（{subBorderW}px）</label>
                              <div className="ugc-actions">
                                <input
                                  type="color"
                                  value={subColor}
                                  onChange={e => { setSubColor(e.target.value); setSubStyle("custom"); }}
                                  style={{ width: 38, height: 32, border: 0, background: "transparent", cursor: "pointer" }}
                                />
                                {["#FFFFFF", "#FFE44D", "#FF6B6B", "#7CFFB2"].map(c => (
                                  <button
                                    key={c}
                                    type="button"
                                    className="ugc-btn ugc-btn-sm"
                                    style={{ background: c, color: "#111", borderColor: subColor === c ? "#8b5cf6" : "transparent", padding: "3px 8px" }}
                                    onClick={() => { setSubColor(c); setSubStyle("custom"); }}
                                  >
                                    {c === "#FFFFFF" ? "白" : c === "#FFE44D" ? "黄" : c === "#FF6B6B" ? "红" : "绿"}
                                  </button>
                                ))}
                                <input
                                  type="range"
                                  min={0}
                                  max={8}
                                  step={1}
                                  value={subBorderW}
                                  title="描边粗细"
                                  style={{ width: 80 }}
                                  onChange={e => setSubBorderW(Number(e.target.value))}
                                />
                                <label className="ugc-checkbox" style={{ fontSize: 12 }}>
                                  <input type="checkbox" checked={subBox} onChange={e => setSubBox(e.target.checked)} />
                                  黑底条
                                </label>
                              </div>
                            </div>
                          </div>

                          <div>
                            <h4 style={{ margin: "0 0 8px" }}>逐镜字幕文案</h4>
                            {!(videoDoc.clipOrder || []).length ? (
                              <div className="ugc-empty">暂无镜头文案。</div>
                            ) : (
                              <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                                {(videoDoc.clipOrder || []).map(cid => (
                                  <div key={cid} className="ugc-sub-row">
                                    <strong>{cid} ({videoDoc.clips?.[cid]?.durationSeconds || 5}s)</strong>
                                    <input
                                      className="ugc-input"
                                      value={clipSubs[cid] ?? ""}
                                      onChange={e => setClipSubs(prev => ({ ...prev, [cid]: e.target.value }))}
                                      placeholder="输入该镜压屏字幕文案…"
                                    />
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>

                          <div className="ugc-actions">
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy}
                              onClick={() => void exec("manage_subtitles", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                auto_subtitles: subEnabled,
                                subtitle_size: subSize === "custom" ? String(subCustomPx) : subSize,
                                subtitle_position: subPosition,
                                subtitle_y_percent: subYPercent,
                                subtitle_align: subAlign,
                                subtitle_line_height: subLineHeight,
                                subtitle_max_lines: subMaxLines,
                                subtitle_max_chars: subMaxChars,
                                subtitle_style: subStyle,
                                subtitle_color: subColor,
                                subtitle_border_w: subBorderW,
                                subtitle_box: subBox,
                                clip_subtitles: clipSubs,
                              }, "保存字幕配置")}
                            >
                              保存字幕配置
                            </button>
                            <button type="button" className="ugc-btn" disabled={isBusy} onClick={downloadSrt}>
                              <Download size={14} /> 下载 .srt 字幕
                            </button>
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-primary"
                              disabled={isBusy}
                              onClick={() => void exec("assemble_video", {
                                product_id: videoDoc.productId,
                                video_no: videoDoc.videoNo,
                                video_resolution: vResolution,
                                postproc_interpolate: postprocInterpolate,
                                postproc_upscale: postprocUpscale,
                              }, "用当前字幕重新合成成片")}
                            >
                              重新合成成片
                            </button>
                          </div>
                        </>
                      )}
                    </div>
                  )}

                  {/* ---------- 子标签 4：历史记录 ---------- */}
                  {productSubTab === "history" && (
                    <div style={{ display: "flex", flexDirection: "column", gap: 12, marginTop: 14 }}>
                      <div className="ugc-actions">
                        {(["all", "running", "completed", "failed"] as const).map(f => (
                          <button
                            key={f}
                            type="button"
                            className={"ugc-btn ugc-btn-sm" + (historyFilter === f ? " ugc-btn-primary" : "")}
                            onClick={() => setHistoryFilter(f)}
                          >
                            {f === "all" ? "全部" : f === "running" ? "进行中" : f === "completed" ? "已完成" : "失败"}
                          </button>
                        ))}
                        <button type="button" className="ugc-btn ugc-btn-sm" onClick={() => void onRefreshRuns()}>
                          <RefreshCw size={13} /> 刷新列表
                        </button>
                      </div>

                      {/* 最近生成输入溯源（模型 / 提示词 / 参考图 / 参数） */}
                      {(() => {
                        const auditItems: Array<{
                          id: string;
                          title: string;
                          createdAt?: string;
                          meta: GenerationInputMeta;
                        }> = [];
                        for (const t of productDoc?.anchorTakes || []) {
                          if (t.generationInput) {
                            auditItems.push({
                              id: t.takeId,
                              title: `商品锚点图 · ${t.angleLabel || "标准"} (${t.takeId})`,
                              createdAt: t.createdAt,
                              meta: t.generationInput,
                            });
                          }
                        }
                        for (const cid of videoDoc?.clipOrder || []) {
                          const clip = videoDoc?.clips?.[cid];
                          if (!clip) continue;
                          for (const kf of clip.keyframeTakes || []) {
                            if (kf.generationInput) {
                              auditItems.push({
                                id: kf.takeId,
                                title: `${videoDoc?.videoNo} ${cid} 首帧 (${kf.takeId})`,
                                createdAt: kf.createdAt,
                                meta: kf.generationInput,
                              });
                            }
                          }
                          for (const tk of clip.takes || []) {
                            if (tk.generationInput) {
                              auditItems.push({
                                id: tk.takeId,
                                title: `${videoDoc?.videoNo} ${cid} 视频出片 (${tk.takeId})`,
                                createdAt: tk.createdAt,
                                meta: tk.generationInput,
                              });
                            }
                          }
                        }
                        auditItems.sort((a, b) => String(b.createdAt || "").localeCompare(String(a.createdAt || "")));
                        if (!auditItems.length) return null;
                        return (
                          <div className="ugc-card" style={{ padding: 12 }}>
                            <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 8 }}>
                              最近生成实际输入溯源（共 {auditItems.length} 条 · 排查商品漂移）
                            </div>
                            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                              {auditItems.slice(0, 12).map(item => (
                                <details key={item.id} style={{ fontSize: 12, padding: 8, borderRadius: 8, background: "rgba(15,23,42,0.45)" }}>
                                  <summary style={{ cursor: "pointer", fontWeight: 600 }}>
                                    {item.title} · 模型：{item.meta.model || "默认"} · {formatTime(item.createdAt)}
                                  </summary>
                                  <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 6 }}>
                                    {item.meta.params && (
                                      <div style={{ color: "#94a3b8", fontSize: 11 }}>参数：{JSON.stringify(item.meta.params)}</div>
                                    )}
                                    {(item.meta.firstFrame || item.meta.lastFrame || (item.meta.refImages && item.meta.refImages.length > 0)) && (
                                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                                        {item.meta.firstFrame && (
                                          <img src={thumbUrl(item.meta.firstFrame, 160)} alt="首帧" title="首帧" loading="lazy" decoding="async" style={{ width: 48, height: 64, objectFit: "cover", borderRadius: 4, border: "1px solid #38bdf8" }} />
                                        )}
                                        {item.meta.lastFrame && (
                                          <img src={thumbUrl(item.meta.lastFrame, 160)} alt="尾帧" title="尾帧" loading="lazy" decoding="async" style={{ width: 48, height: 64, objectFit: "cover", borderRadius: 4, border: "1px solid #f97316" }} />
                                        )}
                                        {(item.meta.refImages || []).map((ru, idx) => (
                                          <img key={`${ru}-${idx}`} src={thumbUrl(ru, 160)} alt={`参考图${idx + 1}`} title={`参考图 #${idx + 1}`} loading="lazy" decoding="async" style={{ width: 48, height: 64, objectFit: "cover", borderRadius: 4 }} />
                                        ))}
                                      </div>
                                    )}
                                    {item.meta.prompt && (
                                      <pre style={{ margin: 0, whiteSpace: "pre-wrap", fontSize: 11, color: "#cbd5e1", maxHeight: 160, overflow: "auto" }}>{item.meta.prompt}</pre>
                                    )}
                                  </div>
                                </details>
                              ))}
                            </div>
                          </div>
                        );
                      })()}


                      {!filteredRuns.length ? (
                        <div className="ugc-empty">暂无符合条件的运行记录。</div>
                      ) : (
                        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                          {filteredRuns.slice(0, historyLimit).map(run => {
                            const expanded = expandedRunId === run.packageRunId;
                            return (
                              <div key={run.packageRunId} className="ugc-card" style={{ padding: 12 }}>
                                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                                  <div>
                                    <div style={{ fontSize: 13, fontWeight: 700 }}>{run.title || run.packageRunId}</div>
                                    <div className="ugc-card-sub" style={{ margin: "2px 0 0" }}>
                                      {formatTime(run.createdAt)} · 状态：{serviceStageLabel(run.stage)}
                                    </div>
                                  </div>
                                  <button
                                    type="button"
                                    className="ugc-btn ugc-btn-sm"
                                    onClick={() => setExpandedRunId(expanded ? "" : run.packageRunId)}
                                  >
                                    {expanded ? "收起结果" : "查看产出 / 下载"}
                                  </button>
                                </div>
                                {expanded && (
                                  <div style={{ marginTop: 12, paddingTop: 10, borderTop: "1px solid rgba(255,255,255,0.07)" }}>
                                    {renderRunGallery(run.packageRunId)}
                                  </div>
                                )}
                              </div>
                            );
                          })}
                          {filteredRuns.length > historyLimit && (
                            <button
                              type="button"
                              className="ugc-btn ugc-btn-sm"
                              style={{ alignSelf: "center", marginTop: 4 }}
                              onClick={() => setHistoryLimit(prev => prev + 20)}
                            >
                              加载更多历史记录（剩余 {filteredRuns.length - historyLimit} 条）
                            </button>
                          )}
                        </div>
                      )}
                    </div>
                  )}
                </section>
              </>
            )}
          </main>
        </div>
      )}
    </div>
  );
}
