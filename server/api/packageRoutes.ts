import { Router } from "express";
import { registerCodePackageRoutes } from "./codePackageRoutes.js";
import { HttpError } from "../errors.js";
import type { CodeScenePackageService } from "../services/codeScenePackageService.js";
import type { PackageService } from "../services/packageService.js";

/**
 * 管理端场景包：
 * - 代码型（source: "code"）：磁盘代码子工程的加载状态与定制化配置，唯一可写来源。
 * - 配置型（source: "config"）：已下线。只保留只读接口（历史草稿与历史运行可查），
 *   新建/改草稿/发布全部拒绝——避免再产生只存在于库里、永远不会出现在用户面的僵尸包。
 *
 * 两个来源共用目录入口，前端靠 `source` 区分；代码型包不提供代码编辑器，
 * 只做执行场景、输入契约与定价的覆盖配置（规格 §6）。
 */
export function createPackageRouter(packages: Pick<PackageService, "listDrafts" | "getDraft">, codePackages: CodeScenePackageService) {
  const router = Router();
  router.use("/api/v1/packages", (_req, res, next) => { res.set("Cache-Control", "no-store"); next(); });

  router.get("/api/v1/packages", async (_req, res) => {
    res.locals.authorizeAdmin();
    const [config, code] = await Promise.all([packages.listDrafts(), codePackages.getAdminList()]);
    // 同 ID 只留代码包：代码子工程与历史配置型包可能撞同一个 ID（如 ai_image），
    // 代码包是唯一在跑的实现，重复列出会让配置型那份看起来还能编辑、实际不生效。
    const codeIds = new Set(code.packages.map((entry) => entry.packageId));
    res.json({
      packages: [
        ...code.packages.map((entry) => ({ ...entry, source: "code" as const })),
        ...config.packages.filter((draft) => !codeIds.has(draft.id)).map((draft) => ({ ...draft, source: "config" as const })),
      ],
      codePackages: code.packages,
      nextAction: config.nextAction,
    });
  });

  router.get("/api/v1/packages/:packageId", async (req, res) => {
    res.locals.authorizeAdmin();
    res.json(await packages.getDraft(String(req.params.packageId)));
  });

  // 配置型包已下线：写入口一律 410，让调用方明确知道这条路不再产生任何东西。
  // 注意必须走 next(error)：Express 4 不会捕获 async 处理函数里抛出的异常，
  // 直接 throw 会让请求悬挂而不是返回 410。
  const configPackageRetired = (next: (error?: unknown) => void) => {
    next(new HttpError(410, "配置型场景包已下线：请改用磁盘上的代码子工程（scene-packages/<包ID>/）", "CONFIG_PACKAGE_RETIRED"));
  };

  router.post("/api/v1/packages", async (_req, res, next) => {
    res.locals.authorizeAdmin();
    configPackageRetired(next);
  });

  router.patch("/api/v1/packages/:packageId", async (_req, res, next) => {
    res.locals.authorizeAdmin();
    configPackageRetired(next);
  });

  router.post("/api/v1/packages/:packageId/publish", async (_req, res, next) => {
    res.locals.authorizeAdmin();
    configPackageRetired(next);
  });

  return registerCodePackageRoutes(router, codePackages);
}
