import { Router } from "express";
import * as z from "zod/v4";
import { bottleneckReportQuery, INVALID_BOTTLENECK_QUERY } from "../domain/bottleneckContracts.js";
import { HttpError } from "../errors.js";
import type { BottleneckService } from "../services/bottleneckService.js";

function parsed<S extends z.ZodType>(schema: S, value: unknown): z.output<S> {
  const result = schema.safeParse(value);
  if (!result.success) throw new HttpError(400, result.error.issues.map(issue => issue.path.join(".") + ": " + issue.message).join("; "), INVALID_BOTTLENECK_QUERY);
  return result.data;
}

/** Mounted under /api/v1/maintenance/*, which is admin-only in the shared identity middleware.
 * The explicit authorizeAdmin call fails closed if that middleware is missing. */
export function createBottleneckRouter(service: BottleneckService) {
  const router = Router();
  router.get("/api/v1/maintenance/bottleneck-report", async (req, res) => {
    if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
    res.locals.authorizeAdmin();
    res.set("Cache-Control", "no-store").json(await service.report(parsed(bottleneckReportQuery, req.query)));
  });
  return router;
}
