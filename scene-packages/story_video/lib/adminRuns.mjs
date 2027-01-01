/**
 * 故事视频管理端运行记录视图投影（P2）。
 * 由 story_video 场景包自行维护，管理端宿主按通用协议渲染，零业务耦合。
 */

const ACTION_META = {
  ideate_topics: { label: "爆款选题", stage: "文案与设定" },
  write_story: { label: "内置编剧", stage: "文案与设定" },
  adapt_source: { label: "长文改编", stage: "文案与设定" },
  review_story: { label: "剧情逻辑审稿", stage: "文案与设定" },
  create_series: { label: "建系列", stage: "文案与设定" },
  update_series: { label: "更新系列设定", stage: "文案与设定" },
  delete_series: { label: "删除系列", stage: "文案与设定" },
  create_story: { label: "建故事", stage: "文案与设定" },
  update_story: { label: "更新故事", stage: "文案与设定" },
  delete_story: { label: "删除故事", stage: "文案与设定" },
  generate_assets: { label: "资产定妆", stage: "资产库" },
  manage_assets: { label: "资产库管理", stage: "资产库" },
  upsert_narrator: { label: "保存说书人", stage: "说书人库" },
  list_narrators: { label: "查询说书人", stage: "说书人库" },
  delete_narrator: { label: "删除说书人", stage: "说书人库" },
  synthesize_voice: { label: "旁白配音", stage: "配音与配乐" },
  produce_frame: { label: "分镜出图", stage: "分镜出图" },
  select_frame_take: { label: "分镜选片", stage: "分镜出图" },
  generate_cover: { label: "封面出图", stage: "封面制作" },
  select_cover_take: { label: "封面选片", stage: "封面制作" },
  assemble_story: { label: "成片合成", stage: "成片合成" },
  create_story_video: { label: "一键直出", stage: "成片合成" },
};

function str(val) {
  if (val === null || val === undefined) return "";
  return String(val).trim();
}

function pushField(list, label, value) {
  const text = str(value);
  if (text) list.push({ label, value: text });
}

export function presentStoryAdminRun({ run, childRuns = [] } = {}) {
  const snap = run && typeof run.snapshot === "object" && run.snapshot ? run.snapshot : {};
  const inputs = snap.inputs && typeof snap.inputs === "object" ? snap.inputs : {};
  const rawResult = snap.result && typeof snap.result === "object" ? snap.result : {};
  const outputs = rawResult.outputs && typeof rawResult.outputs === "object" ? rawResult.outputs : rawResult;
  const receipt = outputs.receipt && typeof outputs.receipt === "object" ? outputs.receipt : {};

  const rawAction = str(inputs.action || outputs.action || "create_story_video");
  const meta = ACTION_META[rawAction] || { label: rawAction || "故事分镜工坊任务", stage: "故事分镜工坊" };

  const series = str(inputs.series || outputs.series);
  const episodeNo = str(inputs.episode_no || outputs.episodeNo || outputs.episode_no);
  const frameId = str(inputs.frame_id || outputs.frameId);

  const head = series ? (episodeNo ? `${series} · 第${episodeNo}篇` : series) : "故事分镜工坊";
  const tail = [frameId, meta.label].filter(Boolean).join(" · ");
  const title = tail ? `${head} · ${tail}` : head;

  const subtitleParts = [meta.stage];
  if (str(inputs.style_preset || outputs.stylePreset)) {
    subtitleParts.push(str(inputs.style_preset || outputs.stylePreset));
  }
  if (str(inputs.ratio)) subtitleParts.push(str(inputs.ratio).split(" ")[0]);
  if (Array.isArray(childRuns) && childRuns.length > 0) {
    subtitleParts.push(`${childRuns.length} 个子场景运行`);
  }
  const subtitle = subtitleParts.join(" · ");

  const badges = [{ label: meta.label, tone: "accent" }];
  if (frameId) badges.push({ label: frameId, tone: "neutral" });
  if (outputs.reusedVoice === true) badges.push({ label: "复用旁白", tone: "ok" });
  if (receipt.exportBackend === "vox" || outputs.exportBackend === "vox") {
    badges.push({ label: "Vox 动效渲染", tone: "accent" });
  }
  if (receipt.visualVerified === true) {
    badges.push({ label: "画面已核验", tone: "ok" });
  } else if (receipt.visualVerified === false) {
    badges.push({ label: "待看片验收", tone: "warn" });
  }
  const narrativeAudit = outputs.narrativeAudit && typeof outputs.narrativeAudit === "object"
    ? outputs.narrativeAudit
    : null;
  if (narrativeAudit && narrativeAudit.score !== undefined) {
    badges.push({
      label: `叙事 ${narrativeAudit.grade || ""} (${narrativeAudit.score}分)`.trim(),
      tone: narrativeAudit.passed ? "ok" : "warn",
    });
  }

  const summaryFields = [];
  pushField(summaryFields, "系列", series);
  pushField(summaryFields, "说书人", outputs.narratorName || outputs.narrator?.name || inputs.narrator_id || outputs.narratorId);
  pushField(summaryFields, "叙事赛道", narrativeAudit?.track?.label || outputs.storyTrackLabel || inputs.story_track);
  pushField(summaryFields, "风格预设", inputs.style_preset || outputs.stylePreset);
  pushField(summaryFields, "画幅", inputs.cover_ratio || outputs.ratio || inputs.ratio);
  if (outputs.duration) pushField(summaryFields, "成片时长", `${outputs.duration} 秒`);
  if (outputs.speechRate?.charsPerSec) {
    pushField(summaryFields, "旁白语速", `${outputs.speechRate.charsPerSec} 字/秒`);
  }

  const sections = [];
  const briefItems = [];
  pushField(briefItems, "前3秒钩子", inputs.hook_line || narrativeAudit?.brief?.hookLine);
  pushField(briefItems, "核心反转/洞察", inputs.twist_or_insight || narrativeAudit?.brief?.twistOrInsight);
  pushField(briefItems, "核心落点", inputs.takeaway || narrativeAudit?.brief?.takeaway);
  if (Array.isArray(narrativeAudit?.clichesFound) && narrativeAudit.clichesFound.length > 0) {
    pushField(briefItems, "AI 味告警", narrativeAudit.clichesFound.join("、"));
  }
  const logicReview = outputs.logicReview && typeof outputs.logicReview === "object"
    ? outputs.logicReview
    : (narrativeAudit?.logicReview && typeof narrativeAudit.logicReview === "object" ? narrativeAudit.logicReview : null);
  if (logicReview && logicReview.skipped !== true) {
    const verdict = logicReview.passed ? "通过" : "未通过";
    pushField(
      briefItems,
      "逻辑审稿",
      `${verdict}（${logicReview.score ?? "-"}/100，blocker ${logicReview.blockerCount ?? 0} / major ${logicReview.majorCount ?? 0}）`,
    );
    pushField(briefItems, "审稿摘要", logicReview.summary);
    if (Array.isArray(logicReview.defects) && logicReview.defects.length > 0) {
      const topDefects = logicReview.defects
        .slice(0, 3)
        .map((d) => `[${d.severity}] ${d.detail || d.category}`)
        .join("；");
      pushField(briefItems, "检出缺陷", topDefects);
    }
  } else if (logicReview?.skipped === true && logicReview.reason) {
    pushField(briefItems, "逻辑审稿", `已跳过（${logicReview.reason}）`);
  }
  if (briefItems.length > 0) {
    sections.push({
      title: "故事卖点与叙事质检",
      kind: "kv",
      items: briefItems,
    });
  }
  const storyText = str(inputs.cover_prompt || inputs.story || inputs.frame_prompt);
  if (storyText) {
    sections.push({
      title: inputs.cover_prompt ? "封面画面描述" : (inputs.frame_prompt ? "分镜画面描述" : "故事文案"),
      kind: "text",
      text: storyText.slice(0, 600),
    });
  }

  const receiptItems = [];
  pushField(receiptItems, "执行模式", receipt.mode);
  pushField(receiptItems, "合成后端", receipt.exportBackend || outputs.exportBackend);
  pushField(receiptItems, "Vox 模板版本", receipt.templateVersion || outputs.templateVersion);
  if (receipt.integratedLufs !== undefined) pushField(receiptItems, "响度 (LUFS)", `${receipt.integratedLufs} LUFS`);
  if (receipt.truePeakDbfs !== undefined) pushField(receiptItems, "真峰值 (dBFS)", `${receipt.truePeakDbfs} dBFS`);
  if (receipt.blackFrameCount !== undefined) pushField(receiptItems, "黑帧数", receipt.blackFrameCount);
  pushField(receiptItems, "回退原因", receipt.exportFallbackReason || outputs.exportFallbackReason);
  if (receipt.imageCount !== undefined) pushField(receiptItems, "分镜数量", receipt.imageCount);
  if (receipt.frameCount !== undefined) pushField(receiptItems, "本次出图数", receipt.frameCount);
  if (receipt.propRefCount !== undefined && receipt.propRefCount > 0) pushField(receiptItems, "绑定道具数", receipt.propRefCount);
  pushField(receiptItems, "景别", receipt.shotType);
  pushField(receiptItems, "机位与构图", receipt.cameraAngle);
  if (receipt.hasCover !== undefined) pushField(receiptItems, "含故事封面", receipt.hasCover ? "是" : "否");
  if (receipt.hasBgm !== undefined) pushField(receiptItems, "含背景音乐", receipt.hasBgm ? "是" : "否");
  pushField(receiptItems, "状态说明", outputs.message);
  if (outputs.cover) pushField(receiptItems, "封面地址", outputs.cover);
  if (outputs.video) pushField(receiptItems, "成片地址", outputs.video);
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
