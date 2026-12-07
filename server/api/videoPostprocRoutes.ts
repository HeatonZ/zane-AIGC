import { Router, type Response } from "express";
import { videoPostprocSettingsQuery } from "../domain/videoPostprocContracts.js";
import { HttpError } from "../errors.js";
import type { VideoPostprocService } from "../services/videoPostprocService.js";

function authorize(res: Response) {
  if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
  res.locals.authorizeAdmin();
}

export function createVideoPostprocRouter(service: VideoPostprocService) {
  const router = Router();
  router.get("/api/v1/settings/video-postproc", (req, res) => {
    authorize(res);
    if (!videoPostprocSettingsQuery.safeParse(req.query).success) throw new HttpError(400, "视频后处理设置不接受查询参数", "VIDEO_POSTPROC_INVALID_CONFIG");
    res.set("Cache-Control", "no-store").json(service.read());
  });
  router.patch("/api/v1/settings/video-postproc", (req, res) => {
    authorize(res);
    if (Object.keys(req.query).length) throw new HttpError(400, "视频后处理设置不接受查询参数", "VIDEO_POSTPROC_INVALID_CONFIG");
    res.set("Cache-Control", "no-store").json(service.update(req.body, () => authorize(res)));
  });
  router.post("/api/v1/settings/video-postproc/check", async (req, res) => {
    authorize(res);
    if (Object.keys(req.query).length || !videoPostprocSettingsQuery.safeParse(req.body ?? {}).success) throw new HttpError(400, "视频后处理检查不接受参数", "VIDEO_POSTPROC_INVALID_CONFIG");
    const controller = new AbortController();
    const disconnect = () => controller.abort();
    res.once("close", disconnect);
    try {
      res.set("Cache-Control", "no-store").json(await service.check(controller.signal));
    } finally {
      res.off("close", disconnect);
    }
  });
  return router;
}
