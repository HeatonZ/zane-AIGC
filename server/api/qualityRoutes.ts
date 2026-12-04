import { Router, type Response } from "express";
import type { Identity } from "../services/accessService.js";
import type { RunQualityService } from "../services/runQualityService.js";
import { HttpError } from "../errors.js";

/** 任务质检通道（仅管理员）。与 taskConcurrencyRoutes 同一个姿势：挂载点缺少共享身份中间件时
 *  直接失败关闭，不因为「路由顺序被改过」而静默放行。 */
function context(res: Response): Identity {
  if (typeof res.locals.authorizeAdmin !== "function" || !res.locals.identity) throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
  res.locals.authorizeAdmin();
  return res.locals.identity as Identity;
}

export function createQualityRouter(quality: RunQualityService) {
  const router = Router();
  router.get("/api/v1/runs/:runId/audit", async (req, res) => {
    const identity = context(res);
    res.set("Cache-Control", "no-store").json(await quality.audit(identity, { ...req.query, runId: req.params.runId }));
  });
  router.post("/api/v1/runs/:runId/critiques", async (req, res) => {
    const identity = context(res);
    res.status(201).json(await quality.createCritique(identity, { ...req.body, runId: req.params.runId }));
  });
  router.get("/api/v1/runs/:runId/critiques", async (req, res) => {
    const identity = context(res);
    res.set("Cache-Control", "no-store").json(await quality.listCritiques(identity, { ...req.query, runId: req.params.runId }));
  });
  router.get("/api/v1/quality/critiques/:critiqueId", async (req, res) => {
    const identity = context(res);
    res.set("Cache-Control", "no-store").json(await quality.getCritique(identity, { critiqueId: req.params.critiqueId }));
  });
  router.patch("/api/v1/quality/critiques/:critiqueId", async (req, res) => {
    const identity = context(res);
    res.json(await quality.updateCritique(identity, { ...req.body, critiqueId: req.params.critiqueId }));
  });
  return router;
}
