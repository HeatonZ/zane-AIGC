/**
 * 短剧工坊管理端运行记录视图投影。
 * 由短剧工坊自身维护，管理端宿主只负责按通用协议渲染，不耦合短剧业务字段。
 */

const ACTION_META = {
  create_series: { label: "建剧", stage: "剧本与设定" },
  update_series: { label: "更新剧集设定", stage: "剧本与设定" },
  delete_series: { label: "删除剧集", stage: "剧本与设定" },
  ideate_topics: { label: "爆款选题", stage: "剧本与设定" },
  create_story: { label: "故事创作", stage: "剧本与设定" },
  adapt_source: { label: "长文改编", stage: "剧本与设定" },
  adapt_long_text: { label: "长文改编", stage: "剧本与设定" },
  create_episode: { label: "建集", stage: "剧本与设定" },
  update_episode: { label: "更新分集", stage: "剧本与设定" },
  delete_episode: { label: "删除分集", stage: "剧本与设定" },
  design_plan: { label: "节奏润色（可选）", stage: "剧本与设定" },
  design_short_video: { label: "节奏润色（可选）", stage: "剧本与设定" },
  generate_assets: { label: "视觉定妆", stage: "视觉定妆" },
  design_visual_assets: { label: "视觉定妆", stage: "视觉定妆" },
  manage_assets: { label: "资产库管理", stage: "视觉定妆" },
  review_story: { label: "剧情审查", stage: "剧本与设定" },
  audit_story: { label: "剧情审查", stage: "剧本与设定" },
  review_segment: { label: "分段审片", stage: "分段出片" },
  run_segment: { label: "分段出片", stage: "分段出片" },
  produce_segment: { label: "分段出片", stage: "分段出片" },
  select_take: { label: "多版选片", stage: "分段出片" },
  upscale_segment: { label: "超分增强", stage: "分段出片" },
  rebuild_episode: { label: "整集拼片", stage: "整集合片" },
  assemble_episode: { label: "整集拼片", stage: "整集合片" },
  export_editing_plan: { label: "导出剪辑工程", stage: "整集合片" },
};

function str(val) {
  if (val === null || val === undefined) return "";
  return String(val).trim();
}

function pushField(list, label, value) {
  const text = str(value);
  if (text) list.push({ label, value: text });
}

export function presentDramaAdminRun({ run, childRuns = [] } = {}) {
  const snap = run && typeof run.snapshot === "object" && run.snapshot ? run.snapshot : {};
  const inputs = snap.inputs && typeof snap.inputs === "object" ? snap.inputs : {};
  const result = snap.result && typeof snap.result === "object" ? snap.result : {};
  const receipt = result.receipt && typeof result.receipt === "object" ? result.receipt : {};

  const rawAction = str(inputs.action || result.action || "run_segment");
  const meta = ACTION_META[rawAction] || { label: rawAction || "短剧任务", stage: "短剧编排" };

  const series = str(inputs.series || result.series);
  const episodeNo = str(inputs.episode_no || result.episodeNo || result.episode_no);
  const segment = str(inputs.segment || result.segment || receipt.segment);

  const head = series ? (episodeNo ? `${series} · 第${episodeNo}集` : series) : "短剧工坊";
  const tail = [segment, meta.label].filter(Boolean).join(" · ");
  const title = tail ? `${head} · ${tail}` : head;

  const subtitleParts = [meta.stage];
  if (str(inputs.ratio)) subtitleParts.push(str(inputs.ratio).split(" ")[0]);
  if (str(inputs.mp)) subtitleParts.push(`${str(inputs.mp)}MP`);
  if (Array.isArray(childRuns) && childRuns.length > 0) {
    subtitleParts.push(`${childRuns.length} 个子场景运行`);
  }
  const subtitle = subtitleParts.join(" · ");

  const badges = [{ label: meta.label, tone: "accent" }];
  if (segment) badges.push({ label: segment, tone: "neutral" });
  if (str(receipt.mode)) badges.push({ label: str(receipt.mode), tone: "neutral" });
  if (receipt.visualVerified === true) {
    badges.push({ label: "画面已核验", tone: "ok" });
  } else if (receipt.visualVerified === false) {
    badges.push({ label: "待看片验收", tone: "warn" });
  }

  const summaryFields = [];
  pushField(summaryFields, "动作", `${meta.label} (${rawAction})`);
  pushField(summaryFields, "剧名", series);
  if (episodeNo) pushField(summaryFields, "集号", `第 ${episodeNo} 集`);
  pushField(summaryFields, "分段", segment);
  pushField(summaryFields, "画幅", inputs.ratio);
  if (str(inputs.episode_seconds || receipt.episodeSeconds)) {
    pushField(summaryFields, "单集目标时长", `${str(inputs.episode_seconds || receipt.episodeSeconds)} 秒`);
  }
  if (str(inputs.target_beats || receipt.targetBeats)) {
    pushField(summaryFields, "目标节拍数", `${str(inputs.target_beats || receipt.targetBeats)} 拍`);
  }
  if (str(inputs.target_seconds || receipt.targetSeconds)) {
    pushField(summaryFields, "目标时长", `${str(inputs.target_seconds || receipt.targetSeconds)} 秒`);
  }
  pushField(summaryFields, "版本 Take", result.takeId || inputs.take_id);
  pushField(summaryFields, "剧集 ID", result.episodeId);

  const sections = [];

  const briefText = str(inputs.brief || inputs.idea);
  if (briefText) {
    sections.push({
      title: inputs.brief ? "本段拍摄简报" : "创意灵感 / 故事梗概",
      kind: "text",
      text: briefText,
    });
  }

  const receiptItems = [];
  pushField(receiptItems, "执行模式", receipt.mode);
  if (receipt.fileCount !== undefined) pushField(receiptItems, "参考文件数", receipt.fileCount);
  if (receipt.refMapping && typeof receipt.refMapping === "object") {
    pushField(receiptItems, "参考映射", JSON.stringify(receipt.refMapping));
  }
  pushField(receiptItems, "状态说明", result.message || result.summary);
  if (Array.isArray(result.previewFrames) && result.previewFrames.length > 0) {
    pushField(receiptItems, "预览关键帧数", `${result.previewFrames.length} 帧`);
  }
  if (result.videoUrl) pushField(receiptItems, "成片地址", result.videoUrl);
  if (receiptItems.length > 0) {
    sections.push({
      title: "执行回执摘要",
      kind: "kv",
      items: receiptItems,
    });
  }

  return {
    title,
    subtitle,
    badges,
    summaryFields,
    sections,
  };
}
