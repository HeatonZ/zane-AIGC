/**
 * 场景包自注册「管理端运行记录」的通用契约与辅助逻辑。
 * 本模块严禁硬编码任何具体场景包的 ID、动作名或业务字段。
 */

export interface AdminPackageRunRegistration {
  packageId: string;
  label: string;
  description?: string;
  uiEntry?: string;
}

export interface AdminPackageRunBadge {
  label: string;
  tone: "neutral" | "accent" | "ok" | "warn" | "error";
}

export interface AdminPackageRunField {
  label: string;
  value: string;
}

export interface AdminPackageRunSection {
  title: string;
  kind: "kv" | "text" | "json";
  items: AdminPackageRunField[];
  text?: string | null;
  data?: unknown;
}

export interface AdminPackageRunView {
  title: string;
  subtitle: string;
  badges: AdminPackageRunBadge[];
  summaryFields: AdminPackageRunField[];
  sections: AdminPackageRunSection[];
}

export interface AdminPackageChildRunSummary {
  runId: string;
  sceneId: string;
  status: string;
  runTitle: string;
  workflowName: string;
  stepCount: number;
  outputCount: number;
  durationMs?: number | null;
  startedAt: string;
  error?: string | null;
}

export interface AdminPackageRunSummary {
  packageRunId: string;
  packageId: string;
  ownerUserId?: string | null;
  status: "running" | "completed" | "failed";
  billable: boolean;
  maxReservedCreditsUnits: number;
  settledCreditsUnits: number;
  createdAt: string;
  updatedAt: string;
  view: AdminPackageRunView;
}

export interface AdminPackageRunListResponse {
  packageId: string;
  packageTitle: string;
  adminRuns: Record<string, unknown>;
  projectedByPackage: boolean;
  items: AdminPackageRunSummary[];
  nextCursor?: string | null;
  hasMore: boolean;
}

export interface AdminPackageRunDetailResponse extends AdminPackageRunSummary {
  packageTitle: string;
  projectedByPackage: boolean;
  inputs: Record<string, unknown>;
  result?: unknown;
  error?: { code?: string; message?: string } | null;
  logs: Array<{ level?: string; message?: string; fields?: Record<string, unknown> }>;
  childRuns: AdminPackageChildRunSummary[];
}

export type PackageRunStatusFilter = "all" | "running" | "completed" | "failed";

/** 从 /api/v1/code-packages 响应中提取声明了 adminRuns.enabled 的已启用场景包。 */
export function extractAdminRunPackages(
  packages: Array<{
    packageId: string;
    title?: string;
    enabled?: boolean;
    status?: string;
    adminRuns?: Record<string, unknown>;
    manifest?: { title?: string; adminRuns?: Record<string, unknown> };
  }>,
): AdminPackageRunRegistration[] {
  const result: AdminPackageRunRegistration[] = [];
  for (const pkg of packages) {
    if (!pkg || !pkg.packageId) continue;
    if (pkg.enabled === false || pkg.status === "disabled") continue;
    const reg = pkg.adminRuns ?? pkg.manifest?.adminRuns;
    if (!reg || reg.enabled !== true) continue;
    const label = typeof reg.label === "string" && reg.label.trim()
      ? reg.label.trim()
      : (pkg.title || pkg.manifest?.title || pkg.packageId);
    const description = typeof reg.description === "string" && reg.description.trim()
      ? reg.description.trim()
      : undefined;
    const uiEntry = typeof reg.uiEntry === "string" && reg.uiEntry.trim()
      ? reg.uiEntry.trim().replace(/^\/+/, "")
      : undefined;
    result.push({ packageId: pkg.packageId, label, description, ...(uiEntry ? { uiEntry } : {}) });
  }
  return result;
}

/** 根据场景包声明的 adminRuns.uiEntry 构造受控同源管理端页面 URL。 */
export function buildPackageAdminUiUrl(packageId: string, uiEntry: string): string {
  const clean = uiEntry.replace(/\\/g, "/").replace(/^\/+/, "");
  const parts = clean.split("/").filter(Boolean);
  const fileName = parts.length > 1 ? parts.slice(1).join("/") : (parts[0] || "index.html");
  return `/api/v1/code-packages/${encodeURIComponent(packageId)}/admin-ui/${fileName}?packageId=${encodeURIComponent(packageId)}`;
}

export function countPackageRunsByStatus(
  items: ReadonlyArray<Pick<AdminPackageRunSummary, "status">>,
): Record<PackageRunStatusFilter, number> {
  const counts: Record<PackageRunStatusFilter, number> = {
    all: items.length,
    running: 0,
    completed: 0,
    failed: 0,
  };
  for (const item of items) {
    if (item.status === "running") counts.running += 1;
    else if (item.status === "completed") counts.completed += 1;
    else if (item.status === "failed") counts.failed += 1;
  }
  return counts;
}

export function filterPackageRuns(
  items: ReadonlyArray<AdminPackageRunSummary>,
  status: PackageRunStatusFilter,
  keyword: string,
): AdminPackageRunSummary[] {
  const needle = keyword.trim().toLowerCase();
  return items.filter((item) => {
    if (status !== "all" && item.status !== status) return false;
    if (!needle) return true;
    if (item.packageRunId.toLowerCase().includes(needle)) return true;
    if (item.view.title.toLowerCase().includes(needle)) return true;
    if (item.view.subtitle.toLowerCase().includes(needle)) return true;
    if (item.view.badges.some((b) => b.label.toLowerCase().includes(needle))) return true;
    if (item.view.summaryFields.some((f) => f.label.toLowerCase().includes(needle) || f.value.toLowerCase().includes(needle))) return true;
    return false;
  });
}

/** 解析 URL hash 中的运行记录路由：#/runs 或 #/runs/package/<packageId>。 */
export function parseRunsHash(hash: string): { isRuns: boolean; packageId: string | null } {
  const clean = hash.replace(/^#\/?/, "");
  if (clean === "runs") return { isRuns: true, packageId: null };
  const prefix = "runs/package/";
  if (clean.startsWith(prefix)) {
    const raw = clean.slice(prefix.length).trim();
    if (raw) {
      try {
        return { isRuns: true, packageId: decodeURIComponent(raw) };
      } catch {
        return { isRuns: true, packageId: raw };
      }
    }
  }
  return { isRuns: false, packageId: null };
}
