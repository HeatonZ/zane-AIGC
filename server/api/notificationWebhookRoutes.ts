import { Router, type Response } from "express";
import { notificationWebhookQuery } from "../domain/notificationWebhook.js";
import { HttpError } from "../errors.js";
import type { NotificationWebhookService } from "../services/notificationWebhookService.js";

function authorize(res: Response) {
  // Fail closed if mounted without the shared identity middleware.
  if (typeof res.locals.authorizeAdmin !== "function") throw new HttpError(403, "需要管理员权限", "ADMIN_REQUIRED");
  res.locals.authorizeAdmin();
}

/** 运行事件聚合 Webhook 是系统单例设置：只有管理员能读写，普通用户入口不挂载。
 *  读接口只回掩码地址；测试会真实访问目标，但只发一条固定内容。 */
export function createNotificationWebhookRouter(service: NotificationWebhookService) {
  const router = Router();
  router.get("/api/v1/settings/notification-webhook", (req, res) => {
    authorize(res);
    if (!notificationWebhookQuery.safeParse(req.query).success) throw new HttpError(400, "此配置是系统单例，不接受查询参数", "INVALID_NOTIFICATION_WEBHOOK_REQUEST");
    res.set("Cache-Control", "no-store").json(service.read());
  });
  router.patch("/api/v1/settings/notification-webhook", (req, res) => {
    authorize(res);
    if (!notificationWebhookQuery.safeParse(req.query).success) throw new HttpError(400, "不接受查询参数", "INVALID_NOTIFICATION_WEBHOOK_REQUEST");
    res.set("Cache-Control", "no-store").json(service.update(req.body, () => authorize(res)));
  });
  router.post("/api/v1/settings/notification-webhook/test", async (req, res) => {
    authorize(res);
    if (!notificationWebhookQuery.safeParse(req.query).success) throw new HttpError(400, "不接受查询参数", "INVALID_NOTIFICATION_WEBHOOK_REQUEST");
    res.set("Cache-Control", "no-store").json(await service.test(() => authorize(res)));
  });
  return router;
}
