import type { ServicePresentation } from "../../components/ServicePage";

export type PendingUpload = { id: string; key: string; type: string };

/**
 * 用户面的服务运行视图：只包含「做到哪一步、要不要确认、出了什么结果」。
 * 组件名、步骤名、子运行ID、内部错误原文属于实现细节，服务端不会下发，这里也不预留字段。
 */
export type ServiceRunSummary = {
  packageRunId: string;
  title: string;
  status: string;
  stage?: "running" | "waiting_confirm" | "completed" | "failed" | "cancelled";
  createdAt: string;
  progress?: { total: number; completed: number; current: number };
  /** 列表投影可能不带；详情一定带，用于「再做一次」回到同一服务。 */
  packageId?: string;
};

export type ServiceRunDetail = ServiceRunSummary & {
  packageId?: string;
  confirmation?: { step: number; total: number; itemId: string; actions: string[] };
  retry?: { step: number; total: number; itemId: string; action: "retry" };
  credit?: { total: number; settlement?: { charged: number; refunded: number } };
  /** 已脱敏的失败文案（不含内部堆栈、组件名或原始输入）。 */
  error?: string;
  /** 失败原因码，例如 CODE_EXECUTION_FAILED；与 errorRunId 一起用来定位失败子场景。 */
  errorCode?: string;
  /** 失败子场景的运行 ID（平台结构化下发，便于用户/支持按编号追溯）。 */
  errorRunId?: string;
};

export type ServicePackage = {
  /** 配置型包固定发布版本ID；代码子工程没有版本ID（版本由包自身声明），所以是可选的。 */
  packageId: string;
  versionId?: string;
  version: string;
  title: string;
  summary?: string;
  /** 目录来源：code=磁盘代码子工程，config=历史配置型包。用户面不区分，仅用于诊断与埋点。 */
  source?: "code" | "config";
  itemCount: number;
  headline?: string;
  accent?: string;
  showcase?: Array<{ url: string; caption?: string }>;
};

export type ActivePackageField = {
  key: string;
  label: string;
  type: string;
  required: boolean;
  hidden: boolean;
  options?: string[];
  defaultValue?: unknown;
  minimum?: number;
  maximum?: number;
  inputMode?: "object_array";
  itemFields?: Array<{
    key: string;
    label: string;
    type: "text" | "number" | "boolean" | "select";
    required: boolean;
    minimum?: number;
    maximum?: number;
    placeholder?: string;
    options?: string[];
  }>;
};

export type ActivePackage = ServicePackage & {
  description?: string;
  fields: ActivePackageField[];
  steps: Array<{ itemId: string; name: string; confirmAfter?: boolean }>;
  inputDefaults: Record<string, unknown>;
  presentation?: ServicePresentation;
  pricing?: { base?: number; items?: Record<string, { unit?: string; credits?: number }> };
};

/** 历史侧栏的本地筛选：只改展示，不重新请求接口。 */
export type HistoryFilter = "all" | "active" | "completed" | "failed";
export type Shot = { key: string; label: string; kind: "image" | "video" | "audio"; url: string };
export type LedgerEntry = { entryId: string; delta: number; balanceAfter: number; kind: string; note?: string; createdAt: string };
export type CreditsSummary = { balance: number; reserved: number; available: number; unlimited?: boolean };

/** 用户面状态只说人话：不出现 queued/running 这类内部词。 */
export function serviceStageLabel(stage?: string) {
  if (stage === "waiting_confirm") return "等你确认";
  if (stage === "completed") return "已完成";
  if (stage === "failed") return "没成功";
  if (stage === "cancelled") return "已取消";
  return "进行中";
}

export function ledgerKindLabel(kind: string) {
  if (kind === "cdk_redeem") return "卡密兑换";
  if (kind === "admin_grant") return "管理员赠送";
  if (kind === "admin_adjust") return "积分调整";
  if (kind === "run_reserve") return "任务预扣";
  if (kind === "run_settle") return "任务结算";
  if (kind === "run_refund") return "任务退款";
  if (kind === "cdk_refund") return "卡密退回";
  return "积分变动";
}
