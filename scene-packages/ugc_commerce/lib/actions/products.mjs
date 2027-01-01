/**
 * 商品库动作（upsert_product / delete_product / list_products / inspect_product）。
 *
 * 一个商品建一次档，沉淀多角度实拍参考图与外观硬约束，下面可挂任意多条 30 秒带货视频。
 */
import { buildProductAnchorPrompt, PRODUCT_ANGLE_PRESETS } from "../prompts.mjs";
import {
  makeTakeId,
  mediaUrlOf,
  normalizeMediaList,
  parseJsonArray,
  ratioToDimensions,
  runImageScene,
} from "../sdk.mjs";
import {
  createEmptyProduct,
  loadDoc,
  normalizeId,
  productStoreKey,
  saveDocCas,
  summarizeProduct,
  SUMMARY_KEY,
  updateSummary,
  videoStoreKey,
} from "../state.mjs";

function resolveProductId(inputs) {
  return normalizeId(inputs.product_id || inputs.product || inputs.product_name, "product_id");
}

export async function upsertProduct({ framework, inputs, log }) {
  const productId = resolveProductId(inputs);
  const key = productStoreKey(productId);
  const loaded = await loadDoc(framework, key, () => createEmptyProduct(productId));
  const product = loaded.value;

  if (inputs.product_name) product.name = String(inputs.product_name).trim();
  if (inputs.brand !== undefined) product.brand = String(inputs.brand || "").trim();
  if (inputs.appearance_lock !== undefined) {
    product.appearanceLock = String(inputs.appearance_lock || "").trim();
  }
  if (inputs.negative_constraints !== undefined) {
    product.negativeConstraints = String(inputs.negative_constraints || "").trim();
  }
  if (inputs.feature_checklist !== undefined) {
    product.featureChecklist = parseJsonArray(inputs.feature_checklist, "feature_checklist")
      .map((item) => String(item || "").trim())
      .filter(Boolean);
  }
  if (inputs.selling_points !== undefined) {
    product.sellingPoints = parseJsonArray(inputs.selling_points, "selling_points")
      .map((item) => String(item || "").trim())
      .filter(Boolean);
  }
  const refs = normalizeMediaList(inputs.product_images);
  if (refs.length) {
    product.referenceImages = refs;
  }

  await saveDocCas(framework, key, product, loaded.revision);
  await updateSummary(framework, (summary) => {
    summary.products[key] = summarizeProduct(product);
  });

  log?.("info", "已保存商品档案", {
    productId: product.productId,
    refCount: product.referenceImages.length,
    videoCount: (product.videoNos || []).length,
  });

  return {
    outputs: {
      action: "upsert_product",
      product: summarizeProduct(product),
      productDoc: product,
    },
  };
}

export async function deleteProduct({ framework, inputs, log }) {
  const productId = resolveProductId(inputs);
  const key = productStoreKey(productId);
  const loaded = await loadDoc(framework, key);
  const videoNos = Array.isArray(loaded.value?.videoNos) ? loaded.value.videoNos : [];
  const deleteVideos = inputs.delete_videos === true;

  if (deleteVideos && typeof framework.store.delete === "function") {
    for (const vno of videoNos) {
      await framework.store.delete(videoStoreKey(productId, vno));
    }
  }
  if (loaded.exists && typeof framework.store.delete === "function") {
    await framework.store.delete(key);
  }

  await updateSummary(framework, (summary) => {
    delete summary.products[key];
    if (deleteVideos) {
      for (const vno of videoNos) {
        delete summary.videos[videoStoreKey(productId, vno)];
      }
    }
  });

  log?.("info", "已删除商品档案", { productId, deletedVideos: deleteVideos ? videoNos.length : 0 });
  return {
    outputs: {
      action: "delete_product",
      productId,
      deleted: loaded.exists,
      deletedVideoNos: deleteVideos ? videoNos : [],
    },
  };
}

export async function listProducts({ framework }) {
  const loaded = await loadDoc(framework, SUMMARY_KEY);
  const map = loaded.value?.products || {};
  const products = Object.values(map).sort((a, b) =>
    String(b.updatedAt || "").localeCompare(String(a.updatedAt || "")),
  );
  return {
    outputs: {
      action: "list_products",
      count: products.length,
      products,
    },
  };
}

export async function inspectProduct({ framework, inputs }) {
  const productId = resolveProductId(inputs);
  const key = productStoreKey(productId);
  const loaded = await loadDoc(framework, key);
  if (!loaded.exists || !loaded.value) {
    throw new Error(`未找到商品档案：${productId}`);
  }
  const product = loaded.value;
  const summaryLoaded = await loadDoc(framework, SUMMARY_KEY);
  const allVideos = summaryLoaded.value?.videos || {};
  const videos = (product.videoNos || [])
    .map((vno) => allVideos[videoStoreKey(productId, vno)])
    .filter(Boolean);

  return {
    outputs: {
      action: "inspect_product",
      product: summarizeProduct(product),
      productDoc: product,
      videoCount: videos.length,
      videos,
    },
  };
}
function mediaIdentity(item) {
  if (!item) return "";
  if (typeof item === "string") return item.trim();
  if (item.assetId && item.assetVersion) return `asset:${item.assetId}@${item.assetVersion}`;
  return mediaUrlOf(item);
}

export async function generateProductAnchor({ framework, inputs, log }) {
  const productId = resolveProductId(inputs);
  const key = productStoreKey(productId);
  const loaded = await loadDoc(framework, key, () => createEmptyProduct(productId));
  const product = loaded.value;
  if (!Array.isArray(product.anchorTakes)) product.anchorTakes = [];
  if (!Array.isArray(product.referenceImages)) product.referenceImages = [];

  if (inputs.product_name) product.name = String(inputs.product_name).trim();
  if (inputs.brand !== undefined && String(inputs.brand).trim()) product.brand = String(inputs.brand).trim();
  if (inputs.category !== undefined && String(inputs.category).trim()) product.category = String(inputs.category).trim();
  if (inputs.appearance_lock !== undefined && String(inputs.appearance_lock).trim()) {
    product.appearanceLock = String(inputs.appearance_lock).trim();
  }
  if (inputs.negative_constraints !== undefined && String(inputs.negative_constraints).trim()) {
    product.negativeConstraints = String(inputs.negative_constraints).trim();
  }
  if (inputs.feature_checklist !== undefined) {
    product.featureChecklist = parseJsonArray(inputs.feature_checklist, "feature_checklist")
      .map((item) => String(item || "").trim())
      .filter(Boolean);
  }

  const rawAngles = inputs.angles !== undefined
    ? (Array.isArray(inputs.angles)
      ? inputs.angles
      : String(inputs.angles || "").trim().startsWith("[")
        ? parseJsonArray(inputs.angles, "angles")
        : String(inputs.angles || "").split(",").map((s) => s.trim()).filter(Boolean))
    : [];
  const validAngles = rawAngles
    .map((a) => String(a || "").trim().toLowerCase())
    .filter((a) => Boolean(PRODUCT_ANGLE_PRESETS[a]));
  const angleQueue = validAngles.length ? validAngles : [""];

  const dims = ratioToDimensions(inputs.ratio || "3:4");
  const uploadedRefs = normalizeMediaList(inputs.product_images);
  const existingRefs = uploadedRefs.length ? uploadedRefs : product.referenceImages.slice(0, 2);
  const extraPrompt = String(inputs.director_notes || inputs.visual_brief || "").trim();
  const imageMp = String(inputs.image_mp || "1");

  if (inputs.dry_run === true) {
    const previews = angleQueue.map((angle) => {
      const prompt = buildProductAnchorPrompt({ product, angle, extraPrompt });
      return {
        angle: angle || "default",
        angleLabel: PRODUCT_ANGLE_PRESETS[angle]?.label || "标准视角",
        prompt,
        imageInputsPreview: {
          prompt,
          ratio: dims.ratio,
          mp: imageMp,
          ...(existingRefs.length ? { images: existingRefs } : {}),
        },
      };
    });
    return {
      outputs: {
        action: "generate_product_anchor",
        dryRun: true,
        productId: product.productId,
        prompt: previews[0].prompt,
        imageInputsPreview: previews[0].imageInputsPreview,
        previews,
      },
    };
  }

  const createdTakes = [];
  for (const angle of angleQueue) {
    const anglePreset = PRODUCT_ANGLE_PRESETS[angle] || null;
    const prompt = buildProductAnchorPrompt({ product, angle, extraPrompt });
    const imageInputs = {
      prompt,
      ratio: dims.ratio,
      mp: imageMp,
      ...(existingRefs.length ? { images: existingRefs } : {}),
    };
    const imgRes = await runImageScene(framework, {
      inputValues: imageInputs,
      title: `商品锚点${anglePreset ? `(${anglePreset.label})` : ""} · ${product.name || product.productId}`,
      log,
    });
    const generatedImage = imgRes.media[0];
    const takeId = makeTakeId("panc");
    const take = {
      takeId,
      image: generatedImage,
      angle: angle || "default",
      angleLabel: anglePreset?.label || "标准视角",
      generationInput: {
        model: "image_generation",
        prompt,
        refImages: existingRefs.map(mediaUrlOf).filter(Boolean),
        params: {
          ratio: dims.ratio,
          mp: imageMp,
          angle: angle || "default",
          ...(product.negativeConstraints ? { negativeConstraints: product.negativeConstraints } : {}),
        },
      },
    };
    product.anchorTakes.push(take);
    createdTakes.push(take);
    if (inputs.auto_lock === true) {
      const id = mediaIdentity(generatedImage);
      const filtered = product.referenceImages.filter((r) => mediaIdentity(r) !== id);
      if (angle === "front" || !filtered.length) {
        product.referenceImages = [generatedImage, ...filtered];
      } else {
        product.referenceImages = [...filtered, generatedImage];
      }
    }
  }

  await saveDocCas(framework, key, product, loaded.revision);
  await updateSummary(framework, (summary) => {
    summary.products[key] = summarizeProduct(product);
  });

  log?.("info", "已生成商品锚点图", {
    productId: product.productId,
    count: createdTakes.length,
    takeIds: createdTakes.map((t) => t.takeId),
    anchorTakeCount: product.anchorTakes.length,
    refCount: product.referenceImages.length,
  });

  return {
    outputs: {
      action: "generate_product_anchor",
      productId: product.productId,
      takeId: createdTakes[0]?.takeId || null,
      anchorImage: createdTakes[0]?.image || null,
      anchorImages: createdTakes.map((t) => t.image),
      takes: createdTakes,
      product: summarizeProduct(product),
      productDoc: product,
    },
  };
}

export async function lockProductImage({ framework, inputs, log }) {
  const productId = resolveProductId(inputs);
  const key = productStoreKey(productId);
  const loaded = await loadDoc(framework, key);
  if (!loaded.exists || !loaded.value) {
    throw new Error(`未找到商品档案：${productId}`);
  }
  const product = loaded.value;
  if (!Array.isArray(product.referenceImages)) product.referenceImages = [];
  if (!Array.isArray(product.anchorTakes)) product.anchorTakes = [];

  const mode = String(inputs.lock_mode || "append").trim().toLowerCase();

  if (mode === "remove") {
    const idx = Number(inputs.image_index);
    if (Number.isInteger(idx) && idx >= 0 && idx < product.referenceImages.length) {
      product.referenceImages.splice(idx, 1);
    } else if (inputs.take_id) {
      const hit = product.anchorTakes.find((t) => t.takeId === String(inputs.take_id).trim());
      if (hit) {
        const id = mediaIdentity(hit.image);
        product.referenceImages = product.referenceImages.filter((r) => mediaIdentity(r) !== id);
      }
    } else {
      throw new Error("移除商品图需要提供有效的 image_index 或 take_id");
    }
  } else if (mode === "set_primary") {
    const idx = Number(inputs.image_index);
    if (!Number.isInteger(idx) || idx < 0 || idx >= product.referenceImages.length) {
      throw new Error("设为主图需要提供有效的 image_index");
    }
    const [picked] = product.referenceImages.splice(idx, 1);
    product.referenceImages.unshift(picked);
  } else {
    let targetImages = [];
    const batchTakeIds = inputs.take_ids !== undefined
      ? (Array.isArray(inputs.take_ids) ? inputs.take_ids : parseJsonArray(inputs.take_ids, "take_ids"))
          .map((x) => String(x || "").trim())
          .filter(Boolean)
      : [];
    if (batchTakeIds.length) {
      const ANGLE_PRIORITY = { front: 0, angle45: 1, side: 2, default: 3, handheld: 4 };
      const matchedTakes = [];
      for (const tid of batchTakeIds) {
        const hit = product.anchorTakes.find((t) => t.takeId === tid);
        if (hit?.image) matchedTakes.push(hit);
      }
      if (!matchedTakes.length) {
        throw new Error("未找到任何匹配的商品锚点图 take_ids");
      }
      matchedTakes.sort((a, b) => {
        const pa = ANGLE_PRIORITY[String(a.angle || "default").toLowerCase()] ?? 3;
        const pb = ANGLE_PRIORITY[String(b.angle || "default").toLowerCase()] ?? 3;
        return pa - pb;
      });
      targetImages = matchedTakes.map((t) => t.image);
    } else if (inputs.take_id) {
      const takeId = String(inputs.take_id).trim();
      const hit = product.anchorTakes.find((t) => t.takeId === takeId);
      if (!hit || !hit.image) {
        throw new Error(`未找到商品锚点图：${takeId}`);
      }
      targetImages = [hit.image];
    } else {
      targetImages = normalizeMediaList(inputs.product_images);
    }
    if (!targetImages.length) {
      throw new Error("锁定商品图需要提供 take_id / take_ids 或 product_images");
    }

    if (mode === "replace") {
      product.referenceImages = targetImages;
    } else {
      const incomingIds = new Set(targetImages.map((img) => mediaIdentity(img)).filter(Boolean));
      const rest = product.referenceImages.filter((r) => !incomingIds.has(mediaIdentity(r)));
      product.referenceImages = [...targetImages, ...rest];
    }
  }

  await saveDocCas(framework, key, product, loaded.revision);
  await updateSummary(framework, (summary) => {
    summary.products[key] = summarizeProduct(product);
  });

  log?.("info", "已更新锁定商品图", {
    productId: product.productId,
    lockMode: mode,
    refCount: product.referenceImages.length,
  });

  return {
    outputs: {
      action: "lock_product_image",
      productId: product.productId,
      lockMode: mode,
      refCount: product.referenceImages.length,
      primaryImage: product.referenceImages[0] || null,
      product: summarizeProduct(product),
      productDoc: product,
    },
  };
}

