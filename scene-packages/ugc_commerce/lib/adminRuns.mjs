/**
 * AI 真人 UGC 带货（ugc_commerce）管理端运行记录视图投影。
 */

const ACTION_META = {
  upsert_creator: { label: "保存达人档案", stage: "全局人物库" },
  generate_creator_anchor: { label: "生成达人锚点", stage: "全局人物库" },
  select_creator_anchor: { label: "切换达人锚点", stage: "全局人物库" },
  delete_creator: { label: "删除达人", stage: "全局人物库" },
  list_creators: { label: "达人库列表", stage: "全局人物库" },
  upsert_product: { label: "保存商品档案", stage: "商品资产" },
  delete_product: { label: "删除商品", stage: "商品资产" },
  list_products: { label: "商品库列表", stage: "商品资产" },
  inspect_product: { label: "查看商品矩阵", stage: "商品资产" },
  create_video: { label: "新建带货视频", stage: "视频编排" },
  update_video: { label: "更新带货视频", stage: "视频编排" },
  delete_video: { label: "删除带货视频", stage: "视频编排" },
  inspect_video: { label: "查看视频进度", stage: "视频编排" },
  generate_keyframe: { label: "生成首帧", stage: "首帧锚定" },
  generate_keyframes: { label: "批量生成首帧", stage: "首帧锚定" },
  select_keyframe_take: { label: "首帧选版", stage: "首帧锚定" },
  produce_clip: { label: "单镜出片", stage: "首帧+参考 I2V" },
  render_video: { label: "整条出片", stage: "首帧+参考 I2V" },
  select_take: { label: "视频选版", stage: "首帧+参考 I2V" },
  upscale_clip: { label: "单镜超分补帧", stage: "独立后处理" },
  upscale_video: { label: "整条超分补帧", stage: "独立后处理" },
  synthesize_voice: { label: "生成音色/配音", stage: "音频与成片" },
  generate_bgm: { label: "生成配乐", stage: "音频与成片" },
  manage_bgm: { label: "管理配乐 BGM", stage: "音频与成片" },
  manage_subtitles: { label: "管理压屏字幕", stage: "音频与成片" },
  assemble_video: { label: "合成成片", stage: "音频与成片" },
  export_editing_plan: { label: "导出剪辑工程", stage: "音频与成片" },
};

function str(val) {
  if (val === null || val === undefined) return "";
  return String(val).trim();
}

function pushField(list, label, value) {
  const text = str(value);
  if (text) list.push({ label, value: text });
}

export function presentUgcAdminRun({ run, childRuns = [] } = {}) {
  const snap = run && typeof run.snapshot === "object" && run.snapshot ? run.snapshot : {};
  const inputs = snap.inputs && typeof snap.inputs === "object" ? snap.inputs : {};
  const rawResult = snap.result && typeof snap.result === "object" ? snap.result : {};
  const outputs = rawResult.outputs && typeof rawResult.outputs === "object" ? rawResult.outputs : rawResult;
  const receipt = outputs.receipt && typeof outputs.receipt === "object" ? outputs.receipt : {};

  const rawAction = str(inputs.action || outputs.action || "produce_clip");
  const meta = ACTION_META[rawAction] || { label: rawAction || "UGC 带货任务", stage: "UGC 带货" };

  const productId = str(inputs.product_id || inputs.product || outputs.productId);
  const videoNo = str(inputs.video_no || outputs.videoNo);
  const clipId = str(inputs.clip_id || outputs.clipId);
  const creatorId = str(inputs.creator_id || inputs.creator || outputs.creator?.creatorId);

  let head = "AI 真人 UGC 带货";
  if (productId) {
    head = videoNo ? `${productId} · ${videoNo}` : productId;
  } else if (creatorId) {
    head = `人物 · ${creatorId}`;
  }
  const tail = [clipId, meta.label].filter(Boolean).join(" · ");
  const title = tail ? `${head} · ${tail}` : head;

  const subtitleParts = [meta.stage];
  if (creatorId && productId) subtitleParts.push(`达人 ${creatorId}`);
  if (str(inputs.ratio)) subtitleParts.push(str(inputs.ratio));
  if (Array.isArray(childRuns) && childRuns.length > 0) {
    subtitleParts.push(`${childRuns.length} 个子场景运行`);
  }

  const badges = [{ label: meta.label, tone: "accent" }];
  if (clipId) badges.push({ label: clipId, tone: "neutral" });
  if (receipt.productionRoute === "first_frame_refs") {
    badges.push({ label: "首帧+参考 I2V", tone: "ok" });
  }
  if (receipt.voiceSource === "creator_voice_ref") {
    badges.push({ label: "跟随人物音色", tone: "ok" });
  } else if (receipt.voiceSource === "h3_default") {
    badges.push({ label: "H3 默认原生音色", tone: "neutral" });
  }

  const summaryFields = [];
  pushField(summaryFields, "动作", `${meta.label} (${rawAction})`);
  pushField(summaryFields, "商品", productId);
  pushField(summaryFields, "视频编号", videoNo);
  pushField(summaryFields, "镜头", clipId);
  pushField(summaryFields, "人物", creatorId);
  pushField(summaryFields, "声音模式", receipt.audioModeUsed || inputs.audio_mode);
  pushField(summaryFields, "音色来源", receipt.voiceSource);

  return {
    title,
    subtitle: subtitleParts.join(" · "),
    stage: meta.stage,
    badges,
    summaryFields,
    sections: [],
  };
}
