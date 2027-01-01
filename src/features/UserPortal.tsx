import { useEffect, useMemo, useRef, useState } from "react";
import { useConfirmDialog } from "../components/ConfirmDialog";
import { usePackageReceipts } from "../hooks/usePackageReceipts";
import { operationLabels, packageReceiptStore, receiptStatus } from "../lib/packageSubmission";
import { LogOut, Settings2 } from "lucide-react";
import { AccessApiError, accessApi, jsonBody, type Account } from "../lib/accessApi";
import { mediaKindByType, mediaKindLabel, type ServiceDirectoryPage, uploadedBatchNotice, uploadedInput, uploadFailureMessage } from "../lib/userPortal";
import type { ReusableInputs } from "../lib/packageRunInputs";
import { reusableInputs } from "../lib/packageRunInputs";
import { stateSummaryNode } from "../components/ServiceStateSummary";
import PackageReviewWorkbench from "../components/PackageReviewWorkbench";
import { MultiTurnWorkspace, segmentScopeValues } from "../components/MultiTurnWorkspace";
import { episodeActionIdentity, groupCreateFields, groupEpisodesBySeries, groupSeriesFields, inheritedItems, latestPackageState, nextEpisodeNumber, withEpisodeIdentity, type PackageStateSnapshot } from "../lib/multiTurnLayout";
import { ServicePage, ServiceQuickStarts, ServiceActionBar, serviceThemeStyle, useBlockAnchor, type ServicePageAction } from "../components/ServicePage";
import { ServiceWorkspace } from "../components/ServiceWorkspace";
import { UgcCommerceWorkspace } from "../components/UgcCommerceWorkspace";
import { formatPoints } from "../lib/contracts/creditUnits";
import type { MultiTurnStageAction } from "../lib/contracts/domainTypes";
import { AccountModal } from "./user-portal/AccountModal";
import { PackageFieldControl } from "./user-portal/PackageFieldControl";
import { ServiceResultGallery } from "./user-portal/ServiceResultGallery";
import {
  serviceStageLabel,
  type ActivePackage,
  type CreditsSummary,
  type HistoryFilter,
  type LedgerEntry,
  type PendingUpload,
  type ServicePackage,
  type ServiceRunDetail,
  type ServiceRunSummary,
} from "./user-portal/types";
import { WorkspaceHistoryRail, WorkspaceHistoryStrip } from "./user-portal/WorkspaceHistory";
import "../styles/client.css";
import "../styles/service-page.css";
/**
 * 场景包独立运行核心：不提供全局导航栏，也不提供「全部服务」目录或返回入口。
 * 每张卡密对应唯一一个服务，登录后直接以完整独立项目的形态进入该场景包。
 */
export default function UserPortal({ user, entryPackageId, onLogout, onAdmin }: {
  user: Account; /** 卡密绑定的唯一服务 ID。 */ entryPackageId?: string; onLogout: () => void; onAdmin?: () => void;
}) {
  const api = <T,>(path: string, options?: RequestInit) => accessApi<T>(path, options, user.id);
  const { confirm, dialog: confirmDialog } = useConfirmDialog();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loadingPackage, setLoadingPackage] = useState(true);
  const [packageError, setPackageError] = useState("");
  const [accountOpen, setAccountOpen] = useState(false);
  const [activePackage, setActivePackage] = useState<ActivePackage>();
  /** 包的只读工程账（「这一集已出了哪几段」这类）——包自己写的，宿主原样投影。 */
  const [packageState, setPackageState] = useState<PackageStateSnapshot | null>(null);
  const [selectedSeries, setSelectedSeries] = useState("");
  const [seriesFormMode, setSeriesFormMode] = useState<"none" | "create" | "edit">("none");
  const directorTreatmentAtEditOpen = useRef<unknown>(undefined);
  const [selectedEpisode, setSelectedEpisode] = useState("");
  /** 多轮（短剧）工作区里正在处理的分段：段级输入、提交与结果都以它为准。 */
  const [selectedSegment, setSelectedSegment] = useState("");
  const [selectedSegmentRunId, setSelectedSegmentRunId] = useState("");
  const [segmentReadAttempt, setSegmentReadAttempt] = useState(0);
  const [selectedTakeId, setSelectedTakeId] = useState("");
  /** 剧集工作区当前显示「新建剧集」表单，还是显示选中剧集的设定与分段。 */
  const [episodeFormOpen, setEpisodeFormOpen] = useState(false);
  const [packageValues, setPackageValues] = useState<Record<string, unknown>>({});
  const [runningStage, setRunningStage] = useState("");
  const [estimatedCost, setEstimatedCost] = useState<number | null>(null);
  const [packageRuns, setPackageRuns] = useState<ServiceRunSummary[]>([]);
  const [packageRun, setPackageRun] = useState<ServiceRunDetail>();
  const [credits, setCredits] = useState<CreditsSummary | null>(null);
  const [uploadUnknown, setUploadUnknown] = useState<PendingUpload[]>([]);
  const [uploadingKey, setUploadingKey] = useState("");
  const [uploadProgress, setUploadProgress] = useState<{ completed: number; total: number }>();
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [pageAction, setPageAction] = useState<ServicePageAction>();
  /** 历史侧栏当前筛选；只影响本地列表，不触发额外请求。 */
  const [historyFilter, setHistoryFilter] = useState<HistoryFilter>("all");
  /** 正在读取哪一次运行的参数（按钮显示 loading，避免连点重复读取）。 */
  const [reuseBusy, setReuseBusy] = useState("");
  /** 「再做一次」带过来的参数：打开服务页时覆盖默认值，并在页面上说明带了什么。 */
  const [prefill, setPrefill] = useState<{ packageId: string; values: Record<string, unknown>; notice: ReusableInputs }>();
  /**
   * 「打开服务」里异步回填的时序判据：每次打开服务递增一次，回填时只有仍是最新那次才落地。
   */
  const openSequence = useRef(0);
  const { formRef, resultsRef } = useBlockAnchor(pageAction);
  /** 当前服务是否还有进行中的任务：侧栏历史要跟着刷新，哪怕当前选中的已经完成。 */
  const hasActiveRailRuns = packageRuns.some(item => item.packageId === activePackage?.packageId && ["queued", "running", "waiting_confirm"].includes(item.status));

  const receiptStore = useMemo(() => packageReceiptStore(user.id, () => window.localStorage), [user.id]);
  const receipts = usePackageReceipts<ServiceRunDetail>(receiptStore);
  // A late prepare/state response belongs to the account that opened or submitted this service.
  // Only these read-only package-context calls share the receipt session's cancellation.
  async function readPackageContext<T>(path: string, options?: RequestInit) {
    return api<T>(path, { ...options, signal: receipts.accountSignal() });
  }
  function adoptPackageState(state: PackageStateSnapshot) {
    setPackageState(previous => latestPackageState(previous, state));
  }
  const packageActionLock = useRef(false);
  /** 仅串行化 UGC 工作区并行出片时的 POST /runs 受理阶段，提交返回释放 localStorage 槽位后立即放行下一镜，轮询仍并行。 */
  const ugcSubmitQueueRef = useRef<Promise<unknown>>(Promise.resolve());
  const packageView = useRef({ id: activePackage?.packageId, selectedEpisode, selectedSegment });
  packageView.current = { id: activePackage?.packageId, selectedEpisode, selectedSegment };
  function beginPackageAction() {
    if (busy || packageActionLock.current || !activePackage) return;
    packageActionLock.current = true;
    setBusy(true); setError(""); setNotice("");
    const opened = openSequence.current;
    const start = packageView.current;
    const sameService = () => receipts.isActive() && openSequence.current === opened &&
      packageView.current.id === start.id;
    return {
      sameService,
      current: () => sameService() && packageView.current.selectedEpisode === start.selectedEpisode && packageView.current.selectedSegment === start.selectedSegment,
      end: () => { packageActionLock.current = false; if (receipts.isActive()) setBusy(false); },
    };
  }

  async function openPackage(packageId: string, options: { silentMissing?: boolean; carried?: typeof prefill; signal?: AbortSignal } = {}) {
    const detail = await api<ActivePackage>("/api/v1/self/packages/" + encodeURIComponent(packageId), { signal: options.signal })
      .catch(error => { if (options.silentMissing) return undefined; throw error; });
    if (!detail || options.signal?.aborted) return;
    // 预填值显式传入，不读 state：调用方刚 setPrefill 就打开服务时，闭包里还是上一次的渲染值。
    const carried = options.carried?.packageId === packageId ? options.carried : undefined;
    const values = { ...detail.inputDefaults, ...carried?.values };
    setActivePackage(detail);
    setPackageValues(values);
    setEstimatedCost(null);
    setPackageRun(undefined);
    setHistoryFilter("all");
    setPageAction(undefined);
    // 工程账：读不到就当没有（新包/没出过片），不阻断打开服务。
    setPackageState(null);
    const stateKey = detail.presentation?.workspace?.multiTurn?.stateKey
      ?? detail.presentation?.workspace?.stateSummary?.stateKey
      ?? detail.presentation?.workspace?.ugcStudio?.stateKey;
    const openToken = ++openSequence.current;
    setSelectedSeries("");
    setSeriesFormMode("none");
    setSelectedEpisode("");
    setSelectedSegment("");
    setSelectedTakeId("");
    setSelectedSegmentRunId("");
    setEpisodeFormOpen(false);
    void readPackageContext<PackageStateSnapshot>("/api/v1/self/packages/" + encodeURIComponent(packageId) + "/state" + (stateKey ? "?key=" + encodeURIComponent(stateKey) : ""))
      .then(state => { if (openToken === openSequence.current && receipts.isActive()) adoptPackageState(state); })
      .catch(() => { /* The new service starts without state; do not clear a newer read. */ });
    if (carried) setNotice(carried.notice.notice);
    else setPrefill(undefined);
    // 预检只读、不计费：打开服务就先算一次上限价，用户填表时能看到「这次要花多少」。
    try {
      const prepared = await readPackageContext<{ costPlan: { total: number }; credits?: typeof credits }>("/api/v1/self/packages/" + encodeURIComponent(packageId) + "/prepare", jsonBody({ versionId: detail.versionId, inputValues: values }));
      setEstimatedCost(prepared.costPlan?.total ?? 0);
      if (prepared.credits) setCredits(prepared.credits);
    } catch { /* 预检失败不阻断打开服务；提交时仍会再算一次 */ }
    return detail;
  }
  /** 输入变化后重新预估（防抖），让价格跟着参数走。 */
  async function refreshEstimate(nextValues: Record<string, unknown>) {
    if (!activePackage) return;
    try {
      const prepared = await readPackageContext<{ costPlan: { total: number } }>("/api/v1/self/packages/" + encodeURIComponent(activePackage.packageId) + "/prepare", jsonBody({ versionId: activePackage.versionId, inputValues: nextValues }));
      setEstimatedCost(prepared.costPlan?.total ?? 0);
    } catch { /* 输入还不完整时预检会失败，保持上一次的估算 */ }
  }
  function updatePackageValue(key: string, value: unknown) {
    const next = { ...packageValues, [key]: value };
    setPackageValues(next);
    void refreshEstimate(next);
  }

  /**
   * 工作台内「用这组参数」：把那次运行的原始输入填回左侧表单，就地改或直接再生成。
   * 不跳页、不重开服务——客户在结果旁边就能接着调。
   * 只填当前发布版仍然声明且合法的字段（媒体复用固定素材引用），丢弃的字段会说明原因。
   */
  async function applyRunInputs(packageRunId: string) {
    if (!activePackage) return;
    setReuseBusy(packageRunId); setError(""); setNotice("");
    try {
      const page = await api<{ inputs: Array<{ key: string; present: boolean; value?: unknown; valueOmitted?: boolean }> }>(
        "/api/v1/self/package-runs/" + encodeURIComponent(packageRunId) + "/inputs?limit=50&valueLimit=8000",
      );
      const reusable = reusableInputs(page.inputs as never, activePackage.fields as never);
      if (!Object.keys(reusable.values).length) { setNotice(reusable.notice); return; }
      // 与默认值合并：这次没填的可选字段保持默认，不会被历史空值覆盖。
      const next = { ...activePackage.inputDefaults, ...reusable.values };
      setPackageValues(next);
      void refreshEstimate(next);
      setNotice(reusable.notice);
    } catch (e) { setError((e as Error).message); } finally { setReuseBusy(""); }
  }
  function multiTurnSeriesMode() {
    return Boolean(activePackage?.presentation?.workspace?.multiTurn?.seriesFields?.length);
  }
  function multiTurnSeriesMap(): Record<string, Record<string, unknown>> {
    const value = packageState?.value;
    if (!value || typeof value !== "object") return {};
    const raw = (value as { series?: Record<string, Record<string, unknown>> }).series;
    return raw && typeof raw === "object" ? raw : {};
  }
  async function saveMultiTurnSeries() {
    if (!activePackage) return;
    const multiTurn = activePackage.presentation?.workspace?.multiTurn;
    if (!multiTurn?.seriesFields?.length) return;
    const isEdit = seriesFormMode === "edit";
    const actionName = isEdit ? (multiTurn.seriesUpdateAction ?? "update_series") : (multiTurn.seriesAction ?? "create_series");
    const work = beginPackageAction();
    if (!work) return;
    try {
      const seriesName = String(isEdit ? (selectedSeries || packageValues.series || "") : (packageValues.series || "")).trim();
      if (!seriesName) throw new Error("请先填写剧名。");
      const inputs: Record<string, unknown> = {
        ...Object.fromEntries(multiTurn.seriesFields
          .map(key => [key, packageValues[key]])
          .filter(([key, value]) => isEdit && key === "director_treatment"
            ? typeof value === "string" && value !== directorTreatmentAtEditOpen.current
            : value !== undefined && value !== "")),
        series: seriesName,
      };
      const accepted = await receipts.submit(activePackage.packageId, "run_stage", { action: actionName, inputValues: inputs });
      if (!accepted || !work.current()) return;
      setNotice(isEdit ? "正在保存本剧全局设定…" : "建剧任务已受理，正在写入工程账…");
      let latestState: PackageStateSnapshot | undefined;
      for (let attempt = 0; attempt < 40; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        if (!work.current()) return;
        const detail = await receipts.readKnown(activePackage.packageId, accepted.packageRunId).catch(() => undefined);
        if (detail?.packageId === activePackage.packageId && detail.packageRunId === accepted.packageRunId) {
          if (["failed", "cancelled"].includes(detail.status)) {
            throw new Error((isEdit ? "保存全局设定" : "建剧") + "任务已受理，但" + receiptStatus(detail) + "。请按原编号查看：" + accepted.packageRunId);
          }
          if (detail.status === "completed") {
            latestState = await readPackageContext<PackageStateSnapshot>(
              `/api/v1/self/packages/${encodeURIComponent(activePackage.packageId)}/state?key=${encodeURIComponent(multiTurn.stateKey)}`,
            ).catch(() => undefined);
            if (latestState) break;
          }
        }
        try {
          const state = await readPackageContext<PackageStateSnapshot>(
            `/api/v1/self/packages/${encodeURIComponent(activePackage.packageId)}/state?key=${encodeURIComponent(multiTurn.stateKey)}`,
          );
          const map = state.value && typeof state.value === "object" ? (state.value as { series?: Record<string, unknown> }).series : undefined;
          if (!isEdit && map?.[seriesName]) { latestState = state; break; }
        } catch { /* wait for ledger sync */ }
      }
      if (!work.current()) return;
      if (!latestState) throw new Error(`任务 ${accepted.packageRunId} 已受理但档案尚未回账；请按此编号查询，不要重复提交。`);
      adoptPackageState(latestState);
      setSelectedSeries(seriesName);
      setSeriesFormMode("none");
      if (isEdit) {
        setEpisodeFormOpen(false);
        setNotice(`「${seriesName}」全局设定已更新。`);
      } else {
        const eps = latestState.value && typeof latestState.value === "object"
          ? ((latestState.value as { episodes?: Record<string, Record<string, unknown>> }).episodes ?? {})
          : {};
        const seriesMap = latestState.value && typeof latestState.value === "object"
          ? ((latestState.value as { series?: Record<string, Record<string, unknown>> }).series ?? {})
          : {};
        const group = groupEpisodesBySeries(seriesMap, eps).find(g => g.series === seriesName);
        const nextNo = nextEpisodeNumber(group?.episodes ?? []);
        setSelectedEpisode("");
        setSelectedSegment("");
        setSelectedSegmentRunId("");
        setEpisodeFormOpen(true);
        setPackageValues({ ...activePackage.inputDefaults, series: seriesName, episode_no: nextNo });
        setNotice(`「${seriesName}」已创建，全局设定已保存。现在可以直接新建第 ${nextNo} 集。`);
      }
    } catch (e) { if (work.current()) setError((e as Error).message); }
    finally { work.end(); }
  }
  async function createMultiTurnEpisode() {
    if (!activePackage) return;
    const multiTurn = activePackage.presentation?.workspace?.multiTurn;
    if (!multiTurn) return;
    const work = beginPackageAction();
    if (!work) return;
    try {
      const seriesMode = Boolean(multiTurn.seriesFields?.length);
      const inputs = seriesMode
        ? {
            series: String(selectedSeries || packageValues.series || "").trim(),
            ...Object.fromEntries((multiTurn.episodeCreateFields?.length ? multiTurn.episodeCreateFields : ["episode_no"])
              .map(key => [key, packageValues[key]]).filter(([, value]) => value !== undefined && value !== "")),
          }
        : Object.fromEntries([...new Set([...multiTurn.identityFields, ...multiTurn.createFields])]
            .map(key => [key, packageValues[key]]).filter(([, value]) => value !== undefined && value !== ""));
      const accepted = await receipts.submit(activePackage.packageId, "create_episode", { action: "create_episode", inputValues: inputs });
      if (!accepted || !work.current()) return;
      const seriesName = String(inputs.series ?? "").trim();
      const episodeKey = `${seriesName} #${String(inputs.episode_no ?? "").trim()}`;
      setNotice("建集任务已受理；正在等待档案写入工程账。");
      let createdState: PackageStateSnapshot | undefined;
      for (let attempt = 0; attempt < 40; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1500));
        if (!work.current()) return;
        try {
          const state = await readPackageContext<PackageStateSnapshot>(`/api/v1/self/packages/${encodeURIComponent(activePackage.packageId)}/state?key=${encodeURIComponent(multiTurn.stateKey)}`);
          const episodes = state.value && typeof state.value === "object" ? (state.value as { episodes?: Record<string, unknown> }).episodes : undefined;
          if (episodes?.[episodeKey]) { createdState = state; break; }
        } catch { /* The project state may not have caught up yet. */ }
        if (!work.current()) return;
        const detail = await receipts.readKnown(activePackage.packageId, accepted.packageRunId).catch(() => undefined);
        if (detail?.packageId === activePackage.packageId && detail.packageRunId === accepted.packageRunId && ["failed", "cancelled"].includes(detail.status)) {
          throw new Error("建集任务已受理，但" + receiptStatus(detail) + "。请按原编号查看：" + accepted.packageRunId);
        }
      }
      if (!work.current()) return;
      if (!createdState) throw new Error(`剧集创建运行 ${accepted.packageRunId} 已受理但档案尚未回账；请按此 runId 查询，不要重复提交。`);
      adoptPackageState(createdState);
      if (seriesName) setSelectedSeries(seriesName);
      setSeriesFormMode("none");
      setSelectedEpisode(episodeKey);
      setSelectedSegment("");
      setSelectedSegmentRunId("");
      setEpisodeFormOpen(false);
      setPackageValues({ ...activePackage.inputDefaults });
      setNotice("本集档案已保存并自动继承全剧设定。现在可以开始策划、分镜或逐段出片。");
    } catch (e) { if (work.current()) setError((e as Error).message); }
    finally { work.end(); }
  }
  function multiTurnEpisodes() {
    const value = packageState?.value;
    const episodes = value && typeof value === "object" ? ((value as { episodes?: Record<string, Record<string, unknown>> }).episodes ?? {}) : {};
    return Object.fromEntries(Object.entries(episodes).map(([key, episode]) => [key, withEpisodeIdentity(key, episode)]));
  }
  /** 建集向导何时出现：剧集分层模式下只在明确打开建集时出现；旧模式无剧集时恒为 true。 */
  function multiTurnCreating() {
    if (multiTurnSeriesMode()) return episodeFormOpen;
    return episodeFormOpen || Object.keys(multiTurnEpisodes()).length === 0;
  }
  /** 进入建剧向导：清空选剧/选集/分段，回到默认值。 */
  function openNewSeries() {
    if (!activePackage) return;
    setSeriesFormMode("create");
    setEpisodeFormOpen(false);
    setSelectedEpisode("");
    setSelectedSegment("");
    setSelectedSegmentRunId("");
    setPackageRun(undefined);
    setPackageValues({ ...activePackage.inputDefaults });
  }
  /** 编辑某部剧的全局设定：用该剧已存档案回填剧级字段。 */
  function openEditSeries(seriesName: string) {
    if (!activePackage) return;
    const record = multiTurnSeriesMap()[seriesName]
      ?? Object.values(multiTurnEpisodes()).find(ep => (ep as Record<string, unknown>)?.series === seriesName) as Record<string, unknown> | undefined;
    const multiTurn = activePackage.presentation?.workspace?.multiTurn;
    const seriesFields = multiTurn?.seriesFields ?? [];
    const filled = Object.fromEntries(
      seriesFields
        .filter(key => record?.[key] !== undefined && record?.[key] !== null)
        .map(key => [key, record![key]]),
    );
    setSelectedSeries(seriesName);
    setSeriesFormMode("edit");
    setEpisodeFormOpen(false);
    setSelectedEpisode("");
    setSelectedSegment("");
    setSelectedSegmentRunId("");
    setPackageRun(undefined);
    const values: Record<string, unknown> = { ...activePackage.inputDefaults, ...filled, series: seriesName };
    // The overview has at most 600 characters. Saving other fields must not overwrite the full note.
    directorTreatmentAtEditOpen.current = values.director_treatment;
    setPackageValues(values);
  }
  /** 选中某部剧（查看总览与分集）。 */
  function selectMultiTurnSeries(seriesName: string) {
    setSelectedSeries(seriesName);
    setSeriesFormMode("none");
    setEpisodeFormOpen(false);
    setSelectedEpisode("");
    setSelectedSegment("");
    setSelectedSegmentRunId("");
    setPackageRun(undefined);
  }
  /** 在指定剧下新建一集：只填集号（自动递增）与可选梗概，不重填全局设定。 */
  function openNewEpisodeForSeries(seriesName: string) {
    if (!activePackage) return;
    const group = groupEpisodesBySeries(multiTurnSeriesMap(), multiTurnEpisodes() as Record<string, Record<string, unknown>>)
      .find(g => g.series === seriesName);
    const nextNo = nextEpisodeNumber(group?.episodes ?? []);
    setSelectedSeries(seriesName);
    setSeriesFormMode("none");
    setEpisodeFormOpen(true);
    setSelectedEpisode("");
    setSelectedSegment("");
    setSelectedSegmentRunId("");
    setPackageRun(undefined);
    setPackageValues({ ...activePackage.inputDefaults, series: seriesName, episode_no: nextNo });
  }
  /** 进入建集向导（旧模式）：清空选集与段级输入，值回到包默认值，绝不沿用上一集。 */
  function openNewEpisode() {
    if (!activePackage) return;
    setEpisodeFormOpen(true);
    setSelectedEpisode("");
    setSelectedSegment("");
    setSelectedSegmentRunId("");
    setPackageRun(undefined);
    setPackageValues({ ...activePackage.inputDefaults });
  }
  /** 建剧/编辑剧的字段分组。 */
  function multiTurnSeriesGroups() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !multiTurn?.seriesFields?.length) return [];
    const declared = new Set(multiTurn.seriesFields);
    const fields = activePackage.fields.filter(field => declared.has(field.key) && !field.hidden);
    const isEdit = seriesFormMode === "edit";
    return groupSeriesFields(fields).map(group => ({
      id: group.id, title: group.title, hint: group.hint,
      fields: <>{group.fields.map(field => renderMultiTurnField(field, { readOnly: isEdit && field.key === "series" }))}</>,
    }));
  }
  function multiTurnWizardFields() {
    const mt = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !mt) return null;
    // A wizard draft (e.g. idea) must not be persisted as series settings.
    const keys = new Set((mt.stageActions ?? []).filter(s => s.scope === "wizard").flatMap(s => s.inputFields ?? []));
    return activePackage.fields.filter(f => !f.hidden && keys.has(f.key) && !mt.seriesFields?.includes(f.key))
      .map(f => renderMultiTurnField(f));
  }
  /** 在已有剧下新建集时的轻量字段（仅集号 + 可选本集梗概）。 */
  function multiTurnEpisodeCreateFields() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !multiTurn?.episodeCreateFields?.length) return null;
    const declared = new Set(multiTurn.episodeCreateFields);
    return <>{activePackage.fields.filter(field => declared.has(field.key) && !field.hidden).map(field => renderMultiTurnField(field))}</>;
  }
  /** 剧级全局设定/资产的只读投影。 */
  function multiTurnSeriesInherited() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !multiTurn?.seriesFields?.length || !selectedSeries) return [];
    const declared = new Set(multiTurn.seriesFields.filter(key => key !== "series"));
    const fields = activePackage.fields.filter(field => declared.has(field.key) && !field.hidden);
    const record = multiTurnSeriesMap()[selectedSeries]
      ?? (Object.values(multiTurnEpisodes()).find(ep => (ep as Record<string, unknown>)?.series === selectedSeries) as Record<string, unknown> | undefined);
    return inheritedItems(fields, record);
  }
  /** 建集字段：只取包声明的 createFields，按语义分块（资产独立成块）。 */
  function multiTurnCreateGroups() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !multiTurn) return [];
    const declared = new Set(multiTurn.createFields);
    const fields = activePackage.fields.filter(field => declared.has(field.key) && !field.hidden);
    return groupCreateFields(fields).map(group => ({
      id: group.id, title: group.title, hint: group.hint,
      fields: <>{group.fields.map(field => renderMultiTurnField(field))}</>,
    }));
  }
  /** 段级字段：只有选中某段时才挂载，集级字段不在这里重复出现。 */
  function multiTurnSegmentFields() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !multiTurn) return null;
    const segmentSet = new Set(multiTurn.segmentFields);
    return <>{activePackage.fields.filter(field => segmentSet.has(field.key) && !field.hidden).map(field => renderMultiTurnField(field))}</>;
  }
  /** 所选段的工程账记录（状态/运行ID都从这里读）。 */
  function multiTurnSegmentRecord() {
    const episode = multiTurnEpisodes()[selectedEpisode] as Record<string, unknown> | undefined;
    const segments = episode?.segments as Record<string, Record<string, unknown>> | undefined;
    return selectedSegment && selectedSegment !== "__new__" ? segments?.[selectedSegment] : undefined;
  }
  /** 集级设定/资产/画幅的只读投影：段工作区只展示，不重复渲染上传控件。 */
  function multiTurnInherited() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!activePackage || !multiTurn) return [];
    const declared = new Set(multiTurn.createFields);
    const fields = activePackage.fields.filter(field => declared.has(field.key) && !field.hidden);
    return inheritedItems(fields, multiTurnEpisodes()[selectedEpisode] as Record<string, unknown> | undefined);
  }
  function primaryPackageAction() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!multiTurn) { void submitPackage(); return; }
    if (multiTurnCreating()) { void createMultiTurnEpisode(); return; }
    if (!selectedEpisode || !multiTurnEpisodes()[selectedEpisode]) { setError("请先在左边选择一集，再逐段出片。"); return; }
    if (!selectedSegment) { setError("请先在中间栏选择一段，或点「新建分段」。"); return; }
    void submitPackage();
  }
  /** 提交按钮的文案必须与它真正执行的动作一致：建集写「创建剧集」，出段写「出这一段」。 */
  function primaryPackageLabel() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    if (!multiTurn) return undefined;
    if (multiTurnCreating()) return "创建剧集";
    return "出这一段";
  }
  async function loadPackageRuns(packageIdOverride?: string) {
    const targetId = packageIdOverride ?? activePackage?.packageId ?? entryPackageId ?? user.packageIds?.[0];
    const query = targetId ? "?packageId=" + encodeURIComponent(targetId) : "";
    const data = await api<{ items: ServiceRunSummary[] }>("/api/v1/self/package-runs" + query);
    setPackageRuns(data.items);
    return data.items;
  }
  /** 分段键来自包的 results.keyField 声明（短剧包是 segment），缺省时回落 segment。 */
  function multiTurnSegmentKey() {
    return activePackage?.presentation?.workspace?.multiTurn?.results?.keyField ?? "segment";
  }
  /** 段级输入的默认值：只取本包声明的段级字段，避免把集级设定带进分段。 */
  /** 只重算段级字段：集级设定留在原处，段级值不会跨集沿用。 */
  function applySegmentScope(record?: Record<string, unknown>) {
    if (!activePackage) return;
    setPackageValues(current => ({ ...current, ...segmentScopeValues({
      defaults: activePackage!.inputDefaults,
      segmentFields: activePackage!.presentation?.workspace?.multiTurn?.segmentFields ?? [],
      keyField: multiTurnSegmentKey(),
      record,
    }) }));
  }
  /**
   * 切换剧集只换集：段级输入回到本包默认值，不沿用上一集的段号/画面/简述。
   * 集级设定来自所选剧集档案，不从输入框继承。
   */
  function selectMultiTurnEpisode(key: string) {
    const ep = multiTurnEpisodes()[key] as Record<string, unknown> | undefined;
    if (typeof ep?.series === "string" && ep.series.trim()) setSelectedSeries(ep.series.trim());
    setSeriesFormMode("none");
    setSelectedEpisode(key);
    setSelectedSegment("");
    setSelectedSegmentRunId("");
    setSelectedTakeId("");
    setPackageRun(undefined);
    setEpisodeFormOpen(false);
    applySegmentScope();
  }
  function selectMultiTurnSegment(key: string) {
    setSelectedSegment(key);
    setSelectedTakeId("");
    setPackageRun(undefined);
    const episode = multiTurnEpisodes()[selectedEpisode] as Record<string, unknown> | undefined;
    const record = (episode?.segments as Record<string, Record<string, unknown>> | undefined)?.[key];
    // 有版本账时只认确切 take；顶层运行号仅用于没有版本账的旧记录。
    const legacy = !record?.activeTakeId && (record?.takes == null || (Array.isArray(record.takes) && !record.takes.length));
    setSelectedSegmentRunId(legacy && typeof record?.packageRunId === "string" ? record.packageRunId : "");
    applySegmentScope({ ...(record ?? {}), [multiTurnSegmentKey()]: key });
  }
  /** 新建分段：清空段级输入并等待用户填段号，不覆盖上一段。 */
  function newMultiTurnSegment() {
    setSelectedSegment("__new__");
    setSelectedTakeId("");
    setSelectedSegmentRunId("");
    setPackageRun(undefined);
    applySegmentScope();
    setNotice("已新建一段：填好段号与这一段要拍什么，再点「出这一段」。");
  }
  async function selectTake(takeId: string, setCurrent: boolean) {
    if (!activePackage || !selectedEpisode || !selectedSegment) return;
    const multiTurn = activePackage.presentation?.workspace?.multiTurn;
    const episode = multiTurnEpisodes()[selectedEpisode] as Record<string, unknown> | undefined;
    if (!setCurrent) { setSelectedTakeId(takeId); setPackageRun(undefined); return; }
    const work = beginPackageAction();
    if (!work) return;
    try {
      const inputs = { ...episodeActionIdentity(selectedEpisode, episode, multiTurn?.identityFields ?? []), action: "select_take", segment: selectedSegment, take_id: takeId };
      const submitted = await receipts.submit(activePackage.packageId, "select_take", { versionId: activePackage.versionId, inputValues: inputs });
      if (!submitted || !work.current()) return;
      setPackageRun(submitted);
      let settled = submitted;
      for (let attempt = 0; attempt < 120 && ["queued", "running"].includes(settled.status); attempt++) {
        await new Promise(resolve => setTimeout(resolve, 250));
        if (!work.current()) return;
        settled = await receipts.readKnown(activePackage.packageId, submitted.packageRunId);
      }
      if (!work.current()) return;
      if (settled.status !== "completed") throw new Error("切换版本任务已受理，当前状态：" + receiptStatus(settled) + "。请按原编号核对：" + submitted.packageRunId);
      setPackageRun(settled);
      const state = await readPackageContext<PackageStateSnapshot>("/api/v1/self/packages/" + encodeURIComponent(activePackage.packageId) + "/state?key=" + encodeURIComponent(multiTurn!.stateKey));
      if (!work.current()) return;
      adoptPackageState(state); setSelectedSegmentRunId(""); setSelectedTakeId(takeId);
    } catch (cause) { if (work.current()) setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { work.end(); }
  }
  async function runMultiTurnStage(stage: MultiTurnStageAction) {
    if (!activePackage) return;
    const multiTurn = activePackage.presentation?.workspace?.multiTurn;
    if (!multiTurn) return;
    const work = beginPackageAction();
    if (!work) return;
    setRunningStage(stage.action);
    try {
      receipts.check(activePackage.packageId, "run_stage");
      const episode = multiTurnEpisodes()[selectedEpisode] as Record<string, unknown> | undefined;
      let inputValues: Record<string, unknown> = { action: stage.action };
      if (stage.scope === "wizard") {
        const keys = stage.inputFields?.length ? stage.inputFields : [...new Set([...multiTurn.identityFields, ...multiTurn.createFields])];
        inputValues = {
          action: stage.action,
          ...Object.fromEntries(keys.map(key => [key, packageValues[key]]).filter(([, value]) => value !== undefined && value !== "")),
        };
      } else {
        const identity = episodeActionIdentity(selectedEpisode, episode, multiTurn.identityFields);
        // A storyboard card without overrides must use the stored episode/series direction, not the form defaults.
        const extraKeys = (stage.inputFields ?? []).filter(key =>
          stage.action !== "generate_storyboard" || stage.showInputFields
          || !["style", "director_style", "director_treatment", "ratio"].includes(key));
        const extras = Object.fromEntries(extraKeys.map(key => [key, packageValues[key]]).filter(([, value]) => value !== undefined && value !== ""));
        inputValues = {
          ...extras,
          ...identity,
          ...(stage.scope === "segment" && selectedSegment && selectedSegment !== "__new__" ? { [multiTurnSegmentKey()]: selectedSegment } : {}),
          action: stage.action,
        };
      }
      const runPlan = { versionId: activePackage.versionId, inputValues };
      const submitted = await receipts.submit(activePackage.packageId, "run_stage", runPlan);
      if (!submitted || !work.current()) return;
      setSelectedTakeId("");
      setSelectedSegmentRunId("");
      setPackageRun(submitted);
      setNotice(`「${stage.label}」已提交，正在等待结果并同步工程账。`);
      let settled = submitted;
      for (let attempt = 0; attempt < 240 && ["queued", "running"].includes(settled.status); attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1500));
        if (!work.current()) return;
        settled = await receipts.readKnown(activePackage.packageId, submitted.packageRunId);
      }
      if (!work.current()) return;
      setPackageRun(settled);
      if (settled.status !== "completed") {
        throw new Error(`「${stage.label}」未完成，当前状态：${receiptStatus(settled)}。请按编号核对：${submitted.packageRunId}`);
      }
      const state = await readPackageContext<PackageStateSnapshot>(
        `/api/v1/self/packages/${encodeURIComponent(activePackage.packageId)}/state?key=${encodeURIComponent(multiTurn.stateKey)}`,
      );
      if (!work.sameService()) return;
      adoptPackageState(state);
      if (!work.current()) return;
      if (stage.scope === "wizard" && inputValues.series && inputValues.episode_no) {
        const seriesName = String(inputValues.series).trim();
        const episodeKey = `${seriesName} #${String(inputValues.episode_no).trim()}`;
        const episodes = state.value && typeof state.value === "object" ? (state.value as { episodes?: Record<string, unknown> }).episodes : undefined;
        if (episodes?.[episodeKey]) {
          setSelectedSeries(seriesName);
          setSeriesFormMode("none");
          setSelectedEpisode(episodeKey);
          setSelectedSegment("");
          setSelectedSegmentRunId("");
          setEpisodeFormOpen(false);
        }
      }
      setNotice(`「${stage.label}」已完成，工程账已更新。`);
      try { await loadPackageRuns(); if (receipts.isActive()) await loadCredits(); } catch { /* best effort */ }
    } catch (cause) {
      if (work.current()) setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setRunningStage("");
      work.end();
    }
  }
  async function submitPackage() {
    if (!activePackage) return;
    const multiTurn = activePackage.presentation?.workspace?.multiTurn;
    const inWorkspace = activePackage.presentation?.layout === "workspace";
    const work = beginPackageAction();
    if (!work) return;
    const operation = multiTurn ? "run_segment" : "submit";
    try {
      receipts.check(activePackage.packageId, operation);
      const episode = multiTurn ? multiTurnEpisodes()[selectedEpisode] : undefined;
      // 段提交只带「身份 + 段级字段」：集级设定/资产/画幅由包从本集档案里继承，
      // 不从表单再送一遍——否则取消掉的建集草稿会覆盖这一集已存的设定。
      const segmentOnly = multiTurn
        ? Object.fromEntries(multiTurn.segmentFields
          .filter(key => packageValues[key] !== undefined)
          .map(key => [key, packageValues[key]]))
        : packageValues;
      const runInputs = multiTurn ? { ...segmentOnly, ...episodeActionIdentity(selectedEpisode, episode, multiTurn.identityFields), action: "run_segment" } : packageValues;
      const runPlan = { versionId: activePackage.versionId, inputValues: runInputs };
      const prepared = await readPackageContext<{ costPlan: { total: number }; credits?: typeof credits }>("/api/v1/self/packages/" + encodeURIComponent(activePackage.packageId) + "/prepare", jsonBody(runPlan));
      if (!work.current()) return;
      if (prepared.credits) setCredits(prepared.credits);
      const total = prepared.costPlan?.total ?? 0;
      if (!(await confirm({ message: total > 0 ? "本次最多消耗 " + formatPoints(total) + " 积分，跑完按成功项结算并退还差额。确认提交？" : "确认提交这个服务？", confirmLabel: "确认提交" }))) return;
      if (!work.current()) return;
      const result = await receipts.submit(activePackage.packageId, operation, runPlan);
      if (!result || !work.current()) return;
      setPackageRun(result);
      if (multiTurn) {
        const keyField = multiTurn.results?.keyField ?? "segment";
        const segmentKey = String(runInputs[keyField] ?? "").trim();
        if (!segmentKey) throw new Error("运行已提交，但缺少段号；请到作品记录核对本次运行。");
        setSelectedSegment(segmentKey);
        setSelectedTakeId("");
        setSelectedSegmentRunId(result.packageRunId);
        setNotice(`第 ${segmentKey} 段已提交；状态与产物正在同步回工程账。`);
        let packageStateUnavailable = false;
        const stateRefreshStartedAt = Date.now();
        const refresh = async () => {
          if (!work.sameService() || packageStateUnavailable) return;
          try {
            const state = await readPackageContext<PackageStateSnapshot>("/api/v1/self/packages/" + encodeURIComponent(activePackage.packageId) + "/state?key=" + encodeURIComponent(multiTurn.stateKey));
            if (!work.sameService()) return;
            adoptPackageState(state);
          } catch { packageStateUnavailable = true; }
          if (Date.now() - stateRefreshStartedAt > 20 * 60 * 1000) return;
          if (!packageStateUnavailable && work.sameService()) setTimeout(() => void refresh(), 2000);
        };
        void refresh();
      }
      if (!inWorkspace) {
        setPageAction("results");
      }
      // List/credit refresh is best effort, never a rejection of an accepted run.
      try { await loadPackageRuns(); if (receipts.isActive()) await loadCredits(); }
      catch { if (receipts.isActive()) setNotice("已提交成功，列表刷新失败，可稍后手动刷新查看进度。"); }
    } catch (e) { if (work.current()) setError((e as Error).message); }
    finally { work.end(); }
  }
  async function confirmPackageItem(itemId: string, action: "approve" | "redo" | "retry") {
    if (!packageRun) return;
    setBusy(true); setError("");
    try {
      const result = await api<{ packageRun: ServiceRunDetail }>("/api/v1/self/package-runs/" + encodeURIComponent(packageRun.packageRunId) + "/items/" + encodeURIComponent(itemId) + "/confirm", jsonBody({ packageRunId: packageRun.packageRunId, itemId, action }));
      setPackageRun(result.packageRun);
      await loadPackageRuns();
      await loadCredits();
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }
  async function loadCredits() {
    const data = await api<{ balance: number; reserved: number; available: number; unlimited?: boolean }>("/api/v1/self/credits");
    setCredits(data);
    return data;
  }
  async function loadLedger() {
    const data = await api<{ items: typeof ledger }>("/api/v1/self/credits/entries?limit=20");
    setLedger(data.items);
  }
  /**
   * 媒体上传：一次选择多个文件时逐个上传，每个文件一个 assetId；
   * 网络中断的批次保留待核验清单，绝不合并或丢弃回执。
   */
  async function upload(key: string, type: string, files: File[]) {
    if (files.length === 0) return;
    const kind = mediaKindByType(type), label = mediaKindLabel(kind);
    setBusy(true); setUploadingKey(key); setError(""); setUploadProgress({ completed: 0, total: files.length });
    const pending: PendingUpload[] = [], failures: string[] = [];
    let uploaded = 0, settled = 0;
    for (const file of files) {
      const id = crypto.randomUUID();
      try {
        const data = await api<{ reference: unknown }>("/api/v1/self/assets/upload?" + new URLSearchParams({ assetId: id, name: file.name, kind }), {
          method: "POST", body: file, headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) },
        });
        setPackageValues(current => ({ ...current, [key]: uploadedInput(current[key], type, data.reference) }));
        uploaded += 1;
      } catch (e) {
        if (e instanceof AccessApiError && e.status === 0) pending.push({ id, key, type });
        failures.push((e as Error).message + " 素材ID：" + id);
      } finally { settled += 1; setUploadProgress({ completed: settled, total: files.length }); }
    }
    if (pending.length) setUploadUnknown(current => [...current, ...pending]);
    if (uploaded) setNotice(uploadedBatchNotice(uploaded, label));
    if (failures.length) setError(uploadFailureMessage(failures, label));
    setBusy(false); setUploadingKey(""); setUploadProgress(undefined);
  }
  async function reconcileUploads() {
    if (!uploadUnknown.length) return;
    const remaining: PendingUpload[] = []; let reconciled = 0;
    for (const item of uploadUnknown) {
      try {
        const data = await api<{ reference: unknown }>("/api/v1/self/assets/" + encodeURIComponent(item.id));
        setPackageValues(current => ({ ...current, [item.key]: uploadedInput(current[item.key], item.type, data.reference) }));
        reconciled += 1;
      } catch { remaining.push(item); }
    }
    setUploadUnknown(remaining);
    setNotice(remaining.length ? `已核验 ${reconciled} 个原素材ID，未重复上传；${remaining.length} 个回执仍待核验` : "已核验原素材ID，未重复上传");
  }

  // 返回值会被忽略，但允许调用方传回数据的加载函数（如 loadPackages 返回目录）。
  async function attempt(action: () => Promise<unknown>) {
    setError("");
    try { await action(); } catch (e) { setError((e as Error).message); }
  }

  // 独立场景包入口：每张卡密对应唯一一个服务，进入即直达该服务，不展示目录页。
  const boundPackageKey = entryPackageId ?? user.packageIds?.[0] ?? "";
  useEffect(() => {
    const controller = new AbortController();
    const hashMatch = /(?:^#|&)service=([^&]+)/.exec(window.location.hash);
    const hashPackage = hashMatch ? decodeURIComponent(hashMatch[1]) : undefined;
    const directId = entryPackageId ?? hashPackage ?? user.packageIds?.[0];
    setLoadingPackage(true);
    setPackageError("");
    void (async () => {
      try {
        let targetId = directId;
        if (!targetId) {
          const data = await api<ServiceDirectoryPage<ServicePackage>>("/api/v1/self/packages", { signal: controller.signal });
          if (controller.signal.aborted) return;
          targetId = data.packages[0]?.packageId;
        }
        if (!targetId) {
          if (!controller.signal.aborted) {
            setActivePackage(undefined);
            setPackageError("当前卡密未绑定可用服务，请联系管理员核对卡密或重新发放。");
          }
          return;
        }
        const detail = await openPackage(targetId, { signal: controller.signal });
        if (controller.signal.aborted) return;
        if (!detail) {
          setActivePackage(undefined);
          setPackageError("绑定的服务当前不可用或已停用，请联系管理员。");
          return;
        }
        await Promise.all([loadPackageRuns(targetId), loadCredits()]);
      } catch (e) {
        if (!controller.signal.aborted) {
          setActivePackage(undefined);
          setPackageError((e as Error).message || "无法加载绑定的服务，请稍后重试。");
        }
      } finally {
        if (!controller.signal.aborted) setLoadingPackage(false);
      }
    })();
    return () => controller.abort();
  }, [boundPackageKey, user.id]);
  useEffect(() => {
    if (!accountOpen) return;
    void attempt(async () => { await Promise.all([loadCredits(), loadLedger()]); });
  }, [accountOpen]);
  /**
   * 选中一段就把该段自己的那次运行读进来：产出属于具体分段，用户不该为了看见本段
   * 已经出过的片再点一次「查看本段结果」。只在确实有运行ID、且当前持有的不是它时才发。
   */
  useEffect(() => {
    if (!selectedSegmentRunId) return;
    if (packageRun?.packageRunId === selectedSegmentRunId) return;
    let stopped = false;
    void api<ServiceRunDetail>("/api/v1/self/package-runs/" + encodeURIComponent(selectedSegmentRunId))
      .then(value => {
        if (!stopped && value.packageId === activePackage?.packageId && value.packageRunId === selectedSegmentRunId) setPackageRun(value);
      })
      .catch(() => { /* 读不到就保留引导态，不假装有产出 */ });
    return () => { stopped = true; };
  }, [selectedSegmentRunId, packageRun?.packageRunId, activePackage?.packageId, segmentReadAttempt]);
  // 工作台：提交后原地轮询那一次服务运行，结果一到就替换右侧画布，不跳页。
  // 从历史侧栏选中活动任务也走这里，因此不能再用「刚刚提交」的 startedAt 当门槛。
  useEffect(() => {
    if (!packageRun) return;
    if (!["queued", "running", "waiting_confirm"].includes(packageRun.status)) return;
    let stopped = false;
    let timer: number | undefined;
    let delayMs = 2000;
    const id = packageRun.packageRunId;
    const tick = () => {
      if (stopped) return;
      if (document.hidden) { timer = window.setTimeout(tick, delayMs); return; }
      void api<ServiceRunDetail>("/api/v1/self/package-runs/" + encodeURIComponent(id))
        .then(value => {
          if (stopped) return;
          const changed = value.stage !== packageRun.stage || value.progress?.completed !== packageRun.progress?.completed;
          delayMs = changed ? 2000 : Math.min(delayMs * 1.5, 8000);
          setPackageRun(value);
          if (!["queued", "running", "waiting_confirm"].includes(value.status)) void loadPackageRuns();
        })
        .catch(() => { delayMs = Math.min(delayMs * 1.5, 8000); })
        .finally(() => { if (!stopped) timer = window.setTimeout(tick, delayMs); });
    };
    timer = window.setTimeout(tick, delayMs);
    return () => { stopped = true; if (timer !== undefined) window.clearTimeout(timer); };
  }, [packageRun?.packageRunId, packageRun?.status, packageRun?.stage, packageRun?.progress?.completed]);
  /**
   * 历史侧栏里可能有别的进行中任务：当前选中的已完成时，选中轮询会停，
   * 但列表本身仍要更新。只在 rail 布局、当前服务有活动任务时每 3 秒刷新一次；
   * 页面隐藏时跳过，避免后台标签页持续请求。
   */
  useEffect(() => {
    if (activePackage?.presentation?.workspace?.historyPlacement !== "rail") return;
    if (!hasActiveRailRuns) return;
    const timer = window.setInterval(() => {
      if (document.hidden) return;
      void loadPackageRuns().catch(() => { /* 列表刷新失败不打断当前操作 */ });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [activePackage?.packageId, activePackage?.presentation?.workspace?.historyPlacement, hasActiveRailRuns]);
  function logout() { onLogout(); }
  function returnToAdmin() { onAdmin?.(); }

  // 服务页主题：优先用详情配色。
  const themeStyle = serviceThemeStyle(activePackage?.presentation);
  const isDarkSurface = activePackage?.presentation?.theme?.surface === "dark";

  /** 结果画廊：在当前场景包内直接展示产出。 */
  function resultGallery(packageRunId: string, emptyHint?: string, live?: boolean) {
    return <ServiceResultGallery key={packageRunId} packageRunId={packageRunId} emptyHint={emptyHint} live={live}
      videoControls />;
  }

  /** 嵌入各场景包自身头部的轻量积分/账号胶囊：不占独立导航栏。 */
  const accountBar = (
    <button
      type="button"
      className="zclient-account-pill"
      aria-label="账户与积分"
      title={credits?.unlimited ? "管理员无限额度 · 点击查看账户" : "点击查看积分明细与退出登录"}
      onClick={() => setAccountOpen(true)}
    >
      <span>{credits?.unlimited ? <>无限 <small>额度</small></> : <>{credits ? formatPoints(credits.available) : "—"} <small>积分</small></>}</span>
      <Settings2 size={14} aria-hidden="true" />
    </button>
  );

  return <div className="zclient" data-surface={isDarkSurface ? "dark" : "light"}>
    <main className="zclient-main">
      {receipts.pending.length > 0 && <section className="zclient-card zclient-receipt-bar" aria-label="待核验提交">
        {receipts.pending.map(item => (
          <div key={`${item.packageId}:${item.operation}:${item.runId}`} className="zclient-row">
            <span>上一次「{operationLabels[item.operation]}」状态未确认（编号 {item.runId.slice(0, 8)}）。</span>
            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                className="zclient-btn zclient-btn-ghost"
                disabled={receipts.checking.includes(item.runId)}
                onClick={() => void receipts.reconcile(item, { releaseIfMissing: true })}
              >
                {receipts.checking.includes(item.runId) ? "核对中…" : "核对状态"}
              </button>
              <button
                type="button"
                className="zclient-btn zclient-btn-ghost"
                onClick={() => void receipts.release(item)}
              >
                解除锁定
              </button>
            </div>
          </div>
        ))}
      </section>}
      {uploadUnknown.length > 0 && <section className="zclient-card zclient-receipt-bar" aria-label="待核验上传">
        <div className="zclient-row">
          <span>有 {uploadUnknown.length} 个上传待核验。</span>
          <button type="button" className="zclient-btn zclient-btn-ghost" onClick={() => void attempt(reconcileUploads)}>核对上传</button>
        </div>
      </section>}
      {activePackage && activePackage.presentation?.layout === "workspace" && activePackage.presentation?.workspace?.ugcStudio
        ? <div style={themeStyle}>
            <UgcCommerceWorkspace
              key={activePackage.packageId}
              title={activePackage.presentation.workspace?.title ?? activePackage.title}
              badge={activePackage.presentation.workspace?.badge}
              accountBar={accountBar}
              packageRuns={packageRuns.filter(item => item.packageId === activePackage.packageId)}
              busy={busy}
              packagePricing={activePackage.pricing}
              pendingReceipts={receipts.pending.filter(item => item.packageId === activePackage.packageId)}
              checkingReceiptIds={receipts.checking}
              onReconcileReceipt={(item) => receipts.reconcile(item, { releaseIfMissing: true })}
              onReleaseReceipt={(item) => receipts.release(item)}
              readState={async <T,>(key: string) =>
                api<{ key: string; value: T | null; revision: number }>(
                  "/api/v1/self/packages/" + encodeURIComponent(activePackage.packageId) + "/state?key=" + encodeURIComponent(key),
                  { cache: "no-store" },
                )
              }
              runAction={async (action, inputValues, label) => {
                // 轻量状态保存走同步模式（~100ms 直接返回 completed），重型生成任务走 asyncMode: true（<50ms 建单返回并释放槽位），
                // 彻底避免 30s 同步超时和并行批量时的「执行阶段未确认」自阻塞。
                const fastSyncActions = new Set([
                  "upsert_creator", "select_creator_anchor", "delete_creator", "list_creators",
                  "upsert_product", "lock_product_image", "delete_product", "inspect_product",
                  "create_video", "update_video", "delete_video", "inspect_video",
                  "select_keyframe_take", "select_take",
                  "manage_bgm", "manage_subtitles",
                ]);
                const isFastSync = fastSyncActions.has(action);
                // 执行锁改队列：并发提交自动排队串行受理，建单返回并释放槽位后立即放行下一条，不报错拦截。
                const prev = ugcSubmitQueueRef.current;
                let releaseGate!: () => void;
                ugcSubmitQueueRef.current = new Promise<void>(resolve => { releaseGate = resolve; });
                await prev.catch(() => undefined);
                let accepted: ServiceRunDetail | undefined;
                try {
                  const stalePending = receipts.pending.filter(
                    item => item.packageId === activePackage.packageId && item.operation === "run_stage",
                  );
                  for (const stale of stalePending) {
                    await receipts.reconcile(stale, { releaseIfMissing: true }).catch(() => undefined);
                  }
                  accepted = await receipts.submit(activePackage.packageId, "run_stage", {
                    action,
                    inputValues,
                    asyncMode: !isFastSync,
                  });
                } finally {
                  releaseGate();
                }
                if (!accepted) {
                  throw new Error((label || action) + "提交状态未确认，请点击上方「核对原编号状态」或「解除锁定」后重试。");
                }
                if (accepted.status === "completed") {
                  void loadPackageRuns().catch(() => undefined);
                  return true;
                }
                if (["failed", "cancelled"].includes(accepted.status)) {
                  await Promise.all([loadPackageRuns().catch(() => undefined), loadCredits().catch(() => undefined)]);
                  const errDetail = accepted.error ? `：${accepted.error}` : `：${receiptStatus(accepted)}`;
                  throw new Error((label || action) + "失败" + errDetail);
                }
                void loadPackageRuns();
                // 单镜视频生成通常需要 4-8 分钟，最长轮询 25 分钟；前 5 次快速轮询（600ms），之后每 2 秒轮询。
                for (let attempt = 0; attempt < 750; attempt += 1) {
                  await new Promise(resolve => setTimeout(resolve, attempt < 5 ? 600 : 2000));
                  const detail = await receipts.readKnown(activePackage.packageId, accepted.packageRunId).catch(() => undefined);
                  if (detail?.packageRunId === accepted.packageRunId) {
                    if (detail.status === "completed") {
                      await Promise.all([loadPackageRuns().catch(() => undefined), loadCredits().catch(() => undefined)]);
                      return true;
                    }
                    if (["failed", "cancelled"].includes(detail.status)) {
                      await Promise.all([loadPackageRuns().catch(() => undefined), loadCredits().catch(() => undefined)]);
                      const errDetail = detail.error ? `：${detail.error}` : `：${receiptStatus(detail)}`;
                      throw new Error((label || action) + "失败" + errDetail);
                    }
                  }
                }
                await loadPackageRuns().catch(() => undefined);
                throw new Error((label || action) + "等待超时（后台可能仍在运行），请稍后点击「刷新」核对结果。");
              }}
              uploadFiles={async (kind, files) => {
                const refs: unknown[] = [];
                for (const file of files) {
                  const id = crypto.randomUUID();
                  const data = await api<{ reference: unknown }>(
                    "/api/v1/self/assets/upload?" + new URLSearchParams({ assetId: id, name: file.name, kind }),
                    {
                      method: "POST",
                      body: file,
                      headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) },
                    },
                  );
                  refs.push(data.reference);
                }
                return refs;
              }}
              onRefreshRuns={async () => { await Promise.all([loadPackageRuns(), loadCredits()]); }}
              renderRunGallery={runId => resultGallery(runId, "这次运行没有媒体产出。")}
            />
          </div>
        : activePackage && activePackage.presentation?.layout === "workspace" && activePackage.presentation?.workspace?.reviewWorkbench
        ? <div style={themeStyle}>
            {notice && <p className="zclient-notice" data-tone="good" role="status">{notice}</p>}
            {error && <p className="zclient-notice" data-tone="bad" role="alert">{error}</p>}
            <PackageReviewWorkbench
              key={activePackage.packageId}
              packageId={activePackage.packageId}
              contract={activePackage.presentation.workspace.reviewWorkbench}
              api={api}
              accountBar={accountBar}
            />
          </div>
        : activePackage && activePackage.presentation?.layout === "workspace" && activePackage.presentation?.workspace?.multiTurn
        ? <div style={themeStyle}>
            {notice && <p className="zclient-notice" data-tone="good" role="status">{notice}</p>}
            {error && <p className="zclient-notice" data-tone="bad" role="alert">{error}</p>}
            <MultiTurnWorkspace
              title={activePackage.presentation.workspace?.title ?? activePackage.title}
              subtitle={activePackage.presentation.workspace?.subtitle ?? activePackage.summary}
              accountBar={accountBar}
              episodes={multiTurnEpisodes() as Record<string, { segments?: Record<string, { status?: string }>; [key: string]: unknown }>}
              selectedEpisode={selectedEpisode}
              selectedSegment={selectedSegment}
              creating={multiTurnCreating()}
              createGroups={multiTurnCreateGroups()}
              onCreate={() => void createMultiTurnEpisode()}
              onCancelCreate={() => setEpisodeFormOpen(false)}
              onNewEpisode={openNewEpisode}
              onSelectEpisode={selectMultiTurnEpisode}
              onSelectSegment={selectMultiTurnSegment}
              onNewSegment={newMultiTurnSegment}
              segmentFields={selectedSegment ? multiTurnSegmentFields() : undefined}
              inherited={multiTurnInherited()}
              segmentStatus={typeof multiTurnSegmentRecord()?.status === "string" ? multiTurnSegmentRecord()!.status as string : undefined}
              result={selectedSegment ? workspaceResult() : undefined}
              stageResult={!selectedSegment && packageRun ? workspaceResult() : undefined}
              stateSummary={workspaceStateSummary()}
              cost={estimatedCost}
              available={credits?.available}
              unlimited={credits?.unlimited}
              busy={busy}
              onSubmit={primaryPackageAction}
              onSelectTake={(takeId, setCurrent) => void selectTake(takeId, setCurrent)}
              stageActions={activePackage.presentation.workspace?.multiTurn?.stageActions}
              renderStageFields={stage => activePackage.fields
                .filter(field => !field.hidden && stage.inputFields?.includes(field.key))
                .map(field => renderMultiTurnField(field))}
              runningStage={runningStage}
              onRunStage={stage => void runMultiTurnStage(stage)}
              seriesMode={multiTurnSeriesMode()}
              seriesList={multiTurnSeriesMap()}
              selectedSeries={selectedSeries}
              seriesFormMode={seriesFormMode}
              seriesGroups={multiTurnSeriesGroups()}
              wizardFields={multiTurnWizardFields()}
              episodeCreateFields={multiTurnEpisodeCreateFields()}
              seriesInherited={multiTurnSeriesInherited()}
              onNewSeries={openNewSeries}
              onSelectSeries={selectMultiTurnSeries}
              onEditSeries={openEditSeries}
              onSaveSeries={() => void saveMultiTurnSeries()}
              onCancelSeriesForm={() => setSeriesFormMode("none")}
              onNewEpisodeForSeries={openNewEpisodeForSeries}
            />
          </div>
        : activePackage && activePackage.presentation?.layout === "workspace"
        ? <div style={themeStyle}>
            {notice && <p className="zclient-notice" data-tone="good" role="status">{notice}</p>}
            {error && <p className="zclient-notice" data-tone="bad" role="alert">{error}</p>}
            <ServiceWorkspace
              presentation={activePackage.presentation}
              title={activePackage.title}
              summary={activePackage.summary}
              cost={estimatedCost}
              busy={busy}
              submitLabel={activeWorkspaceActionItem()?.cta}
              onSubmit={primaryPackageAction}
              accountBar={accountBar}
              form={serviceFields()}
              result={workspaceResult()}
              stateSummary={workspaceStateSummary()}
              history={activePackage.presentation.workspace?.historyPlacement === "rail" ? workspaceHistoryRail() : workspaceHistory()}
              resultActions={workspaceResultActions()}
            />
          </div>
        : activePackage
        ? <div className="zclient-shell is-wide" style={themeStyle}>
            {notice && <p className="zclient-notice" data-tone="good" role="status">{notice}</p>}
            {error && <p className="zclient-notice" data-tone="bad" role="alert">{error}</p>}
            <ServicePage
              presentation={activePackage.presentation}
              title={activePackage.title}
              summary={activePackage.summary}
              activeAction={pageAction}
              onAction={setPageAction}
              accountBar={accountBar}
              formRef={formRef}
              resultsRef={resultsRef}
              results={latestResult()}
              form={<form noValidate className="zclient-form" onSubmit={event => { event.preventDefault(); void submitPackage(); }}>
                {serviceFields()}
                {activePackage.steps.length > 1 && <details className="zclient-steps">
                  <summary>执行过程（{activePackage.steps.length} 步）</summary>
                  <ol>{activePackage.steps.map(step => <li key={step.itemId}>{step.name}{step.confirmAfter ? "（完成后等你确认）" : ""}</li>)}</ol>
                </details>}
                <ServiceActionBar
                  cost={estimatedCost}
                  available={credits?.available}
                  unlimited={credits?.unlimited}
                  busy={busy}
                  cta={primaryPackageLabel() ?? activePackage.presentation?.resultLabels?.cta}
                  onSubmit={primaryPackageAction}
                />
              </form>}
            />
          </div>
        : <div className="zclient-standalone-state">
            <section className="zclient-card">
              {loadingPackage
                ? <p role="status" className="zclient-muted">正在加载项目…</p>
                : <>
                    <h2>{packageError ? "无法进入项目" : "暂无可用项目"}</h2>
                    <p className="zclient-muted">{packageError || "当前卡密未绑定可用服务，请联系管理员核对卡密或重新发放。"}</p>
                    <div className="zclient-row">
                      <button type="button" className="zclient-btn" onClick={() => void attempt(async () => logout())}><LogOut size={15} />退出登录</button>
                      {onAdmin && <button type="button" className="zclient-btn zclient-btn-ghost" onClick={() => void attempt(async () => returnToAdmin())}>返回管理后台</button>}
                    </div>
                  </>}
            </section>
          </div>}
    </main>

    {accountOpen && <AccountModal
      user={user}
      credits={credits}
      ledger={ledger}
      onClose={() => setAccountOpen(false)}
      onLogout={() => logout()}
      onAdmin={onAdmin ? () => returnToAdmin() : undefined}
    />}

    {confirmDialog}
  </div>;

  /** 服务页里的结果区块：最近一次已完成任务的产出；没有就显示空提示。 */
  function latestResult() {
    // packageRuns 是整个账号的运行列表：必须按当前服务过滤，否则切服务会显示别的包的产出。
    const latest = packageRuns.find(item => item.packageId === activePackage?.packageId && item.stage === "completed");
    if (!latest) return <div className="zclient-empty"><div>还没有产出</div><div>填好输入点「生成」，结果会出现在这里。</div></div>;
    // 已完成但没读到媒体：说清楚是「这次没有图片」，不要写成「还在生成」——那是另一个状态。
    return resultGallery(latest.packageRunId, "这次已完成，但没有产出图片。换一组输入再试一次。");
  }

  /**
   * 结果区上方的工程账摘要：把包写在 framework.store 里的东西按 presentation 的
   * stateSummary 配置渲染出来。短剧包用它在页面上回答「这一集已经出了哪几段」。
   *
   * 读不到、或包里根本没这条账时**整块不渲染**——不留一个空标题，也不假装有进度。
   */
  function workspaceStateSummary() {
    return stateSummaryNode(activePackage?.presentation?.workspace?.stateSummary, packageState?.value);
  }

  /** 工作台右侧：当前这次运行的实时状态与产出；没有在跑就显示最近一次完成的结果。 */
  function workspaceResult() {
    const multiTurn = activePackage?.presentation?.workspace?.multiTurn;
    const record = multiTurnSegmentRecord();
    const takes = Array.isArray(record?.takes) ? record.takes : [];
    // Explicit previews are local to this segment. Otherwise recover its adopted take
    // from the compact summary, without displacing a newly submitted live run.
    const restoreTake = !packageRun && !selectedSegmentRunId && (record?.activeTakeId || takes.length);
    if (selectedTakeId || restoreTake) {
      const takeId = selectedTakeId || record?.activeTakeId;
      const matches = typeof takeId === "string" && takeId ? takes.filter(t => t?.takeId === takeId) : [];
      if (matches.length === 1 && typeof matches[0].packageRunId === "string" && matches[0].packageRunId) {
        return resultGallery(matches[0].packageRunId, "这一版没有可预览的产出。");
      }
      return <div className="zclient-empty">此版本没有可读取的运行记录。</div>;
    }
    if (selectedSegmentRunId && (!packageRun || packageRun.packageRunId !== selectedSegmentRunId)) {
      return <div className="zclient-empty">
        <div>当前分段已有提交</div>
        <div>正在读取第 {selectedSegment} 段的结果。</div>
        <button type="button" className="zclient-btn zclient-btn-ghost" disabled={busy}
          onClick={() => setSegmentReadAttempt(value => value + 1)}>查看本段结果</button>
      </div>;
    }
    if (packageRun && packageRun.stage !== "completed") {
      const partial = packageRun.progress && packageRun.progress.completed > 0;
      return <div className="zclient-empty">
        <div>{serviceStageLabel(packageRun.stage)}</div>
        <div>{packageRun.stage === "running" && packageRun.progress ? `已完成 ${packageRun.progress.completed} / ${packageRun.progress.total} 步` : "结果生成后会自动出现在这里。"}</div>
        {packageRun.stage === "failed" && packageRun.retry && <button type="button" className="zclient-btn zclient-btn-primary" disabled={busy} onClick={() => void confirmPackageItem(packageRun.retry!.itemId, "retry")}>重试</button>}
        {packageRun.confirmation && <div className="zclient-row">
          <button type="button" className="zclient-btn zclient-btn-primary" disabled={busy} onClick={() => void confirmPackageItem(packageRun.confirmation!.itemId, "approve")}>满意，继续</button>
          <button type="button" className="zclient-btn" disabled={busy} onClick={() => void confirmPackageItem(packageRun.confirmation!.itemId, "redo")}>重做这一步</button>
        </div>}
        {/* 运行中也要读结果：多步服务前面几步可能已经出图，等全部完成才显示等于让用户干等。 */}
        {partial && <div className="zclient-gallery-wrap">{resultGallery(packageRun.packageRunId, undefined, true)}</div>}
      </div>;
    }
    // 已完成但没有产出（例如本次输入没带参考图）不能说「还在生成」——那是假的状态。
    if (packageRun?.stage === "completed") return resultGallery(packageRun.packageRunId, "这次已完成，但没有产出图片。换一组输入再试一次。");
    // 多轮工作台的产出归属于具体分段：没选段、或这一段还没出过，就明说「这一段没有产出」，
    // 不能回落到「本服务最近一次产出」——那会把上一段的成片挂在这一段的标题下。
    if (multiTurn) return <div className="zclient-empty">
      <div>这一段还没有产出</div>
      <div>{selectedSegment && selectedSegment !== "__new__" ? `第 ${selectedSegment} 段还没有出过片；填好参数后点「出这一段」。` : "填好这一段要拍什么，再点「出这一段」。"}</div>
    </div>;
    return latestResult();
  }

  function workspaceHistory() {
    return (
      <WorkspaceHistoryStrip
        packageRuns={packageRuns}
        activePackageId={activePackage?.packageId}
        selectedRunId={packageRun?.packageRunId}
        reuseBusy={reuseBusy}
        onSelectRun={item => setPackageRun(item)}
        onApplyRunInputs={packageRunId => void applyRunInputs(packageRunId)}
      />
    );
  }

  function workspaceHistoryRail() {
    if (!activePackage) return null;
    return (
      <WorkspaceHistoryRail
        packageRuns={packageRuns}
        activePackageId={activePackage.packageId}
        selectedRunId={packageRun?.packageRunId}
        historyFilter={historyFilter}
        reuseBusy={reuseBusy}
        onFilterChange={setHistoryFilter}
        onSelectRun={item => { setPackageRun(item); setSelectedTakeId(""); }}
        onApplyRunInputs={packageRunId => void applyRunInputs(packageRunId)}
      />
    );
  }

  /** 结果区右上角：就地套用这次（或当前查看的这次）运行的参数，不用跳页重开服务。 */
  function workspaceResultActions() {
    const currentRuns = activePackage ? packageRuns.filter(item => item.packageId === activePackage.packageId) : packageRuns;
    const target = packageRun ?? currentRuns.find(item => item.stage === "completed");
    if (!target) return undefined;
    const busyThis = reuseBusy === target.packageRunId;
    return <button type="button" className="sws-reuse" disabled={Boolean(reuseBusy)} onClick={() => void applyRunInputs(target.packageRunId)}
      title="把这次生成用的参数填回左侧表单，改一改就能再生成">
      {busyThis ? "读取参数中…" : "套用这次输入"}
    </button>;
  }

  function activeWorkspaceActionItem() {
    const stages = activePackage?.presentation?.workspace?.actionStages;
    if (!stages?.length) return undefined;
    const current = String(packageValues.action ?? activePackage?.inputDefaults?.action ?? "");
    for (const stage of stages) {
      const hit = stage.actions.find(item => item.action === current);
      if (hit) return hit;
    }
    return stages[0]?.actions[0];
  }

  /** 表单字段：两种布局共用同一份渲染，避免工作台与营销页各写一套。 */
  function serviceFields() {
    if (!activePackage) return null;
    const stages = activePackage.presentation?.workspace?.actionStages;
    if (stages?.length) {
      const currentAction = String(packageValues.action ?? activePackage.inputDefaults?.action ?? stages[0]?.actions[0]?.action ?? "");
      const activeStage = stages.find(stage => stage.actions.some(item => item.action === currentAction)) ?? stages[0];
      const activeItem = activeStage.actions.find(item => item.action === currentAction) ?? activeStage.actions[0];
      const fieldMap = new Map(activePackage.fields.filter(f => !f.hidden).map(f => [f.key, f]));
      const primaryFields = activeItem.fields.map(key => fieldMap.get(key)).filter((f): f is ActivePackage["fields"][number] => Boolean(f));
      const advancedFields = (activeItem.advancedFields ?? []).map(key => fieldMap.get(key)).filter((f): f is ActivePackage["fields"][number] => Boolean(f));
      return <>
        <div className="sws-action-nav" aria-label="创作流程步骤">
          <div className="sws-stage-tabs" role="tablist">
            {stages.map(stage => {
              const selected = stage.id === activeStage.id;
              return <button
                key={stage.id}
                type="button"
                role="tab"
                aria-selected={selected}
                className={"sws-stage-tab" + (selected ? " is-active" : "")}
                onClick={() => {
                  const nextAction = stage.actions[0]?.action;
                  if (nextAction) updatePackageValue("action", nextAction);
                }}
              >{stage.label}</button>;
            })}
          </div>
          <div className="sws-action-pills" role="group" aria-label="当前步骤操作">
            {activeStage.actions.map(item => {
              const selected = item.action === activeItem.action;
              return <button
                key={item.action}
                type="button"
                aria-pressed={selected}
                className={"sws-action-pill" + (selected ? " is-active" : "")}
                onClick={() => updatePackageValue("action", item.action)}
              >{item.label}</button>;
            })}
          </div>
          {(activeItem.hint || activeItem.costHint) && (
            <div className="sws-action-guide">
              {activeItem.hint && <p>{activeItem.hint}</p>}
              {activeItem.costHint && <span className="sws-action-cost">{activeItem.costHint}</span>}
            </div>
          )}
        </div>
        {primaryFields.length > 0
          ? primaryFields.map(field => renderMultiTurnField(field))
          : <p className="sws-action-empty">此操作无需填写额外参数，直接点击下方按钮执行即可。</p>}
        {advancedFields.length > 0 && (
          <details className="sws-advanced">
            <summary>高级选项（{advancedFields.length} 项）</summary>
            <div className="sws-advanced-body">
              {advancedFields.map(field => renderMultiTurnField(field))}
            </div>
          </details>
        )}
      </>;
    }
    return <>
      {activePackage.presentation?.workspace?.showQuickStarts !== false && <ServiceQuickStarts
        presentation={activePackage.presentation}
        onApplyPrompt={(value, inputKey) => {
          const target = inputKey ?? activePackage.fields.find(field => field.type === "textarea" || field.type === "text")?.key;
          if (target) updatePackageValue(target, value);
        }}
        onApplyPreset={values => {
          const next = { ...packageValues, ...values };
          setPackageValues(next);
          void refreshEstimate(next);
        }}
      />}
      {activePackage.fields.filter(field => !field.hidden).map(field => renderMultiTurnField(field))}
    </>;
  }

  function renderMultiTurnField(field: ActivePackage["fields"][number], options?: { readOnly?: boolean }) {
    return (
      <PackageFieldControl
        key={field.key}
        field={field}
        value={packageValues[field.key]}
        userId={user.id}
        busy={busy}
        readOnly={options?.readOnly}
        uploadingKey={uploadingKey}
        uploadProgress={uploadProgress}
        onChange={value => updatePackageValue(field.key, value)}
        onUpload={files => void upload(field.key, field.type, files)}
      />
    );
  }
}
