import { Router } from "express";
import { HttpError } from "../errors.js";
import type { CodeScenePackageService, CodeScenePackageRun } from "../services/codeScenePackageService.js";

/** Standalone mount: every code-package response (including auth errors) is non-cacheable. */
export function createCodePackageRouter(codePackages: CodeScenePackageService) {
  const router = Router();
  router.use("/api/v1/code-packages", (_req, res, next) => { res.set("Cache-Control", "no-store"); next(); });

  return registerCodePackageRoutes(router, codePackages);
}

/** Shared registrations; the production mount only sets no-store on run reads. */
export function registerCodePackageRoutes(router: Router, codePackages: CodeScenePackageService) {
  router.get("/api/v1/code-packages", async (_req, res) => {
    res.locals.authorizeAdmin();
    res.json(await codePackages.getAdminList());
  });

  router.patch("/api/v1/code-packages/:packageId", async (req, res) => {
    res.locals.authorizeAdmin();
    res.json(await codePackages.updateConfig(String(req.params.packageId), req.body));
  });

  router.post("/api/v1/code-packages/:packageId/reload", async (req, res) => {
    res.locals.authorizeAdmin();
    const entry = await codePackages.reload(String(req.params.packageId));
    res.json({ package: entry, nextAction: "list_code_packages" as const });
  });

  // ---- 运行入口 ----
  router.post("/api/v1/code-packages/:packageId/runs", async (req, res) => {
    res.locals.authorizeAdmin();
    const accepted = await codePackages.start(String(req.params.packageId), req.body);
    res.status(202).json(accepted);
  });

  // ---- 运行记录（数据源 codeScenePackageRuns）----
  router.get("/api/v1/code-packages/:packageId/runs", async (req, res) => {
    res.locals.authorizeAdmin();
    res.set("Cache-Control", "no-store");
    const status = typeof req.query.status === "string" && req.query.status ? req.query.status as CodeScenePackageRun["status"] : undefined;
    if (status && !["running", "completed", "failed"].includes(status)) throw new HttpError(400, "运行状态筛选无效", "INVALID_PACKAGE_RUN_STATUS");
    res.json(await codePackages.listRuns(String(req.params.packageId), {
      limit: req.query.limit === undefined ? undefined : Number(req.query.limit),
      ...(typeof req.query.cursor === "string" && req.query.cursor ? { cursor: req.query.cursor } : {}),
      ...(status ? { status } : {}),
    }));
  });

  router.get("/api/v1/code-packages/:packageId/runs/:packageRunId", async (req, res) => {
    res.locals.authorizeAdmin();
    res.set("Cache-Control", "no-store");
    res.json(await codePackages.getRunDetail(String(req.params.packageId), String(req.params.packageRunId)));
  });

  return router;
}
