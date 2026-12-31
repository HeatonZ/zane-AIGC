/**
 * 商品库动作（upsert_product / delete_product / list_products / inspect_product）。
 *
 * 一个商品建一次档，沉淀多角度实拍参考图与外观硬约束，下面可挂任意多条 30 秒带货视频。
 */
import { normalizeMediaList, parseJsonArray } from "../sdk.mjs";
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
  if (inputs.category !== undefined) product.category = String(inputs.category || "").trim();
  if (inputs.appearance_lock !== undefined) {
    product.appearanceLock = String(inputs.appearance_lock || "").trim();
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
