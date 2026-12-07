import { Router, type Response } from "express";
import { qwenTtsSettingsQuery } from "../domain/qwenTtsContracts.js";
import { HttpError } from "../errors.js";
import type { QwenTtsService } from "../services/qwenTtsService.js";

function authorize(res: Response) {
  if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
  res.locals.authorizeAdmin();
}

export function createQwenTtsRouter(service: QwenTtsService) {
  const router = Router();
  router.get("/api/v1/settings/qwen-tts", (req, res) => {
    authorize(res);
    if (!qwenTtsSettingsQuery.safeParse(req.query).success) throw new HttpError(400, "Qwen3-TTS 设置不接受查询参数", "QWEN_TTS_INVALID_SETTINGS");
    res.set("Cache-Control", "no-store").json(service.read());
  });
  router.patch("/api/v1/settings/qwen-tts", (req, res) => {
    authorize(res);
    if (Object.keys(req.query).length) throw new HttpError(400, "Qwen3-TTS 设置不接受查询参数", "QWEN_TTS_INVALID_SETTINGS");
    res.set("Cache-Control", "no-store").json(service.update(req.body, () => authorize(res)));
  });
  router.post("/api/v1/settings/qwen-tts/check", async (req, res) => {
    authorize(res);
    if (Object.keys(req.query).length || !qwenTtsSettingsQuery.safeParse(req.body ?? {}).success) throw new HttpError(400, "Qwen3-TTS 检查不接受参数", "QWEN_TTS_INVALID_SETTINGS");
    const controller = new AbortController();
    const disconnect = () => controller.abort();
    res.once("close", disconnect);
    try { res.set("Cache-Control", "no-store").json(await service.check(controller.signal)); }
    finally { res.off("close", disconnect); }
  });
  return router;
}
