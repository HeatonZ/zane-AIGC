import { Router } from "express";
import { Readable } from "node:stream";
import { pipeline } from "node:stream/promises";
import { storeZip } from "../artifacts/zip.js";
import { runMediaExportQuery, runMediaArchiveQuery, runMediaImageQuery, runMediaFileQuery, runMediaLandingRequest } from "../domain/runMediaExportContracts.js";
import { RunMediaExportService } from "../services/runMediaExportService.js";
import { HttpError } from "../errors.js";
export function createRunMediaExportRouter(service: RunMediaExportService) {
  const router = Router();
  for (const prefix of ["/api/v1/runs", "/api/v1/self/runs"]) {
    const self = prefix.includes("/self/");
    router.get(prefix + "/:runId/media-export", async (req, res) => {
      const query = runMediaExportQuery.safeParse(req.query);
      if (!query.success) throw new HttpError(400, "媒体导出参数无效", "INVALID_MEDIA_EXPORT");
      res.set("Cache-Control", "no-store");
      const result = await service.prepare(String(req.params.runId), query.data, res.locals.authorizeRunMedia, self);
      res.json(result.data);
    });
    router.get(prefix + "/:runId/media-image", async (req, res) => {
      const query = runMediaImageQuery.safeParse(req.query);
      if (!query.success) throw new HttpError(400, "图片读取参数无效", "INVALID_RUN_IMAGE");
      res.set({ "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox" });
      const result = await service.prepareImage(String(req.params.runId), query.data, res.locals.authorizeRunMedia, self);
      res.type(result.mimeType).send(result.bytes);
    });
    // Saveable single image/audio file (no ZIP). Uses the same revision pin and ownership checks.
    router.get(prefix + "/:runId/media-file", async (req, res) => {
      const query = runMediaFileQuery.safeParse(req.query);
      if (!query.success) throw new HttpError(400, "媒体文件参数无效", "INVALID_MEDIA_FILE");
      res.set({ "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox" });
      const result = await service.readMediaFile(String(req.params.runId), query.data, res.locals.authorizeRunMedia, self);
      res.set({
        "Content-Type": result.mimeType,
        "Content-Length": String(result.bytes.byteLength),
        "Content-Disposition": 'attachment; filename="' + result.outputKey.replace(/[^a-zA-Z0-9_-]/g, "_") + "-" + result.mediaIndex + result.extension + '"',
        "ETag": '"' + result.sha256 + '"',
        "X-Media-Sha256": result.sha256,
      });
      if (req.method === "HEAD") { res.end(); return; }
      res.send(result.bytes);
    });
    router.get(prefix + "/:runId/media.zip", async (req, res) => {
      const query = runMediaArchiveQuery.safeParse(req.query);
      if (!query.success) throw new HttpError(400, "下载需要媒体输出及当前revision", "INVALID_MEDIA_EXPORT");
      const { revision, ...selection } = query.data;
      const result = await service.prepare(String(req.params.runId), selection, res.locals.authorizeRunMedia, self);
      if (revision !== result.data.revision) throw new HttpError(409, "导出内容已变化，请重新读取导出信息", "MEDIA_EXPORT_CHANGED", { currentRevision: result.data.revision, nextAction: "get_run_media_export" });
      res.set({ "Content-Type": "application/zip", "Content-Disposition": 'attachment; filename="run-media-' + req.params.runId + '.zip"', "Cache-Control": "no-store" });
      if (req.method === "HEAD") { res.end(); return; }
      const controller = new AbortController(); const disconnect = () => { if (!res.writableFinished) controller.abort(); };
      res.once("close", disconnect);
      try { await pipeline(Readable.from(storeZip(result.entries, controller.signal)), res, { signal: controller.signal }); }
      finally { res.off("close", disconnect); }
    });
  }
  // Direct disk landing is administrator-only: the administrator configured the root and owns the machine.
  router.post("/api/v1/runs/:runId/media-landing", async (req, res) => {
    if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
    res.locals.authorizeAdmin();
    const query = runMediaLandingRequest.safeParse(req.body);
    if (!query.success) throw new HttpError(400, "媒体落盘参数无效", "INVALID_LOCAL_MEDIA_TARGET");
    res.set("Cache-Control", "no-store");
    const result = await service.landMedia(String(req.params.runId), query.data, res.locals.authorizeRunMedia);
    res.json(result);
  });
  return router;
}
