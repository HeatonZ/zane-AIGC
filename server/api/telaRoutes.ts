import { Router, type Response } from "express";
import { telaInventoryQuery, telaSettingsQuery } from "../domain/telaContracts.js";
import { HttpError } from "../errors.js";
import type { TelaService } from "../services/telaService.js";

function authorize(res: Response) {
  if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
  res.locals.authorizeAdmin();
}

export function createTelaRouter(service: TelaService) {
  const router = Router();
  router.get("/api/v1/settings/tela", (req, res) => {
    authorize(res);
    if (!telaSettingsQuery.safeParse(req.query).success) throw new HttpError(400, "Tela 设置不接受查询参数", "TELA_INVALID_SETTINGS");
    res.set("Cache-Control", "no-store").json(service.read());
  });
  router.patch("/api/v1/settings/tela", (req, res) => {
    authorize(res);
    if (Object.keys(req.query).length) throw new HttpError(400, "Tela 设置不接受查询参数", "TELA_INVALID_SETTINGS");
    res.set("Cache-Control", "no-store").json(service.update(req.body, () => authorize(res)));
  });
  router.post("/api/v1/settings/tela/check", async (req, res) => {
    authorize(res);
    if (Object.keys(req.query).length || !telaSettingsQuery.safeParse(req.body ?? {}).success) throw new HttpError(400, "Tela 检查不接受参数", "TELA_INVALID_SETTINGS");
    const controller = new AbortController();
    const disconnect = () => controller.abort();
    res.once("close", disconnect);
    try { res.set("Cache-Control", "no-store").json(await service.check(controller.signal)); }
    finally { res.off("close", disconnect); }
  });
  router.get("/api/v1/settings/tela/models", async (req, res) => {
    authorize(res);
    const parsed = telaInventoryQuery.safeParse(req.query);
    if (!parsed.success) throw new HttpError(400, "Tela 模型目录或分页参数无效", "TELA_INVALID_SETTINGS");
    res.set("Cache-Control", "no-store").json(await service.inventory(parsed.data));
  });
  return router;
}
