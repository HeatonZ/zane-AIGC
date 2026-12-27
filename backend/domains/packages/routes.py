"""Single-source HTTP + MCP routes for code scene packages, retired config guard (410), and legacy archive."""
from __future__ import annotations

from pydantic import BaseModel

from backend.contracts.registry import OperationRegistry, OperationResult
from backend.core.errors import ApiError
from backend.core.security import RequestContext

from .models import (
    AdminPackageRunDetailResponse,
    AdminPackageRunListResponse,
    CancelPackageRunRequest,
    CodePackageListResponse,
    CodePackageMutationResponse,
    CodePackageRunListResponse,
    CodePackageRunResponse,
    LegacyArchiveItem,
    LegacyArchiveListResponse,
    PackageKvReadResponse,
    RetiredConfigPackageRequest,
    RetiredConfigPackageResponse,
    RunTaskHookRequest,
    RunTaskHookResponse,
    SelfPackageDetailResponse,
    SelfPackagePrepareRequest,
    SelfPackagePrepareResponse,
    SelfPackageRunDetailResponse,
    SelfPackageRunInputsResponse,
    SelfPackageRunListCompatResponse,
    SelfPackageRunOutputsResponse,
    SelfPackageStateResponse,
    StartPackageRunRequest,
    UpdatePackageConfigRequest,
)
from .service import CodePackageService


def _parse_int(q: dict[str, str], name: str, *, default: int) -> int:
    raw = q.get(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ApiError(400, "INVALID_REQUEST", f"{name} 必须为整数") from exc


class _PackageExportResponse(BaseModel):
    """Binary ZIP response, not JSON."""


def register_package_routes(registry: OperationRegistry, service: CodePackageService) -> None:
    """Register admin + user-portal code-package routes and retired 410 config-package guards."""

    @registry.operation(
        op_id="download_own_code_package_export", method="GET",
        path="/api/v1/self/packages/{package_id}/runs/{package_run_id}/export",
        access="authenticated", allow_head=True, summary="下载本人场景包运行的受控剪辑包",
        response_model=_PackageExportResponse, tags=("packages",),
    )
    async def download_own_export(ctx: RequestContext) -> OperationResult:
        assert ctx.principal is not None
        return await service.read_export(
            ctx.principal,
            ctx.path_params["package_id"],
            ctx.path_params["package_run_id"],
            range_header=ctx.range_header,
            if_none_match=ctx.if_none_match,
            cache_control=ctx.cache_control,
            method=ctx.method,
            file=dict(ctx.query_params).get("file"),
        )

    # ---- Admin code-package routes ----
    @registry.operation(
        op_id="list_code_packages",
        method="GET",
        path="/api/v1/code-packages",
        access="admin",
        mcp_tool="list_code_packages",
        summary="列出已加载的磁盘代码场景包与配置覆盖",
        response_model=CodePackageListResponse,
        tags=("packages",),
    )
    async def list_code_packages(_ctx: RequestContext) -> CodePackageListResponse:
        return await service.list_admin_packages()

    @registry.operation(
        op_id="list_admin_packages_compat",
        method="GET",
        path="/api/v1/packages",
        access="admin",
        summary="前端管理面读取已加载代码场景包列表（兼容 /api/v1/packages 读入口）",
        response_model=CodePackageListResponse,
        tags=("packages",),
    )
    async def list_admin_packages_compat(_ctx: RequestContext) -> CodePackageListResponse:
        return await service.list_admin_packages()

    @registry.operation(
        op_id="update_code_package_config",
        method="PATCH",
        path="/api/v1/code-packages/{package_id}",
        access="admin",
        mcp_tool="update_code_package_config",
        idempotency="revision_cas",
        summary="按 revision 乐观锁更新代码场景包配置覆盖",
        request_model=UpdatePackageConfigRequest,
        response_model=CodePackageMutationResponse,
        tags=("packages",),
    )
    async def update_code_package_config(
        ctx: RequestContext, body: UpdatePackageConfigRequest
    ) -> CodePackageMutationResponse:
        return await service.update_config(ctx.path_params["package_id"], body)

    @registry.operation(
        op_id="reload_code_package",
        method="POST",
        path="/api/v1/code-packages/{package_id}/reload",
        access="admin",
        mcp_tool="reload_code_package",
        summary="重新扫描并校验磁盘代码场景包入口",
        response_model=CodePackageMutationResponse,
        tags=("packages",),
    )
    async def reload_code_package(ctx: RequestContext) -> CodePackageMutationResponse:
        return await service.reload_package(ctx.path_params["package_id"])

    @registry.operation(
        op_id="start_code_package_run",
        method="POST",
        path="/api/v1/code-packages/{package_id}/runs",
        access="admin",
        mcp_tool="start_code_package_run",
        idempotency="client_id",
        summary="管理端启动代码场景包运行（受限 Bun Worker 隔离执行，不扣积分）",
        request_model=StartPackageRunRequest,
        response_model=CodePackageRunResponse,
        tags=("packages",),
    )
    async def start_code_package_run(ctx: RequestContext, body: StartPackageRunRequest) -> CodePackageRunResponse:
        return await service.start_run(
            ctx.path_params["package_id"],
            body,
            principal=ctx.principal,
            enforce_package_acl=False,
            enforce_input_contract=True,
        )

    @registry.operation(
        op_id="list_code_package_runs",
        method="GET",
        path="/api/v1/code-packages/{package_id}/runs",
        access="admin",
        mcp_tool="list_code_package_runs",
        summary="分页列出管理端代码场景包运行记录",
        response_model=CodePackageRunListResponse,
        tags=("packages",),
    )
    async def list_code_package_runs(ctx: RequestContext) -> CodePackageRunListResponse:
        q = dict(ctx.query_params)
        return await service.list_runs(
            ctx.path_params["package_id"],
            principal=ctx.principal,
            owner_scope=None,
            status=q.get("status"),
            limit=_parse_int(q, "limit", default=20),
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_code_package_run",
        method="GET",
        path="/api/v1/code-packages/{package_id}/runs/{package_run_id}",
        access="admin",
        mcp_tool="get_code_package_run",
        summary="读取管理端代码场景包运行详情",
        response_model=CodePackageRunResponse,
        tags=("packages",),
    )
    async def get_code_package_run(ctx: RequestContext) -> CodePackageRunResponse:
        return await service.get_run(
            ctx.path_params["package_id"],
            ctx.path_params["package_run_id"],
            principal=ctx.principal,
            owner_scope=None,
        )

    @registry.operation(
        op_id="list_code_package_admin_runs",
        method="GET",
        path="/api/v1/code-packages/{package_id}/admin-runs",
        access="admin",
        summary="分页列出管理端场景包自注册运行视图（由场景包投影钩子或宿主通用兜底生成）",
        response_model=AdminPackageRunListResponse,
        tags=("packages",),
    )
    async def list_code_package_admin_runs(ctx: RequestContext) -> AdminPackageRunListResponse:
        q = dict(ctx.query_params)
        return await service.list_admin_runs(
            ctx.path_params["package_id"],
            status=q.get("status"),
            limit=_parse_int(q, "limit", default=30),
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_code_package_admin_run",
        method="GET",
        path="/api/v1/code-packages/{package_id}/admin-runs/{package_run_id}",
        access="admin",
        summary="读取管理端场景包自注册运行详情与关联底层子场景运行",
        response_model=AdminPackageRunDetailResponse,
        tags=("packages",),
    )
    async def get_code_package_admin_run(ctx: RequestContext) -> AdminPackageRunDetailResponse:
        return await service.get_admin_run(
            ctx.path_params["package_id"],
            ctx.path_params["package_run_id"],
        )

    @registry.operation(
        op_id="get_code_package_admin_ui_asset",
        method="GET",
        path="/api/v1/code-packages/{package_id}/admin-ui/{asset_path:path}",
        access="admin",
        allow_head=True,
        summary="读取场景包自注册的独立管理端 UI 静态资源",
        response_model=_PackageExportResponse,
        tags=("packages",),
    )
    async def get_code_package_admin_ui_asset(ctx: RequestContext) -> OperationResult:
        return await service.read_admin_ui_asset(
            ctx.path_params["package_id"],
            ctx.path_params.get("asset_path", ""),
            method=ctx.method,
        )
    @registry.operation(
        op_id="cancel_code_package_run",
        method="POST",
        path="/api/v1/code-packages/{package_id}/runs/{package_run_id}/cancel",
        access="admin",
        mcp_tool="cancel_code_package_run",
        summary="取消运行中的代码场景包任务并退回未结算预扣积分",
        request_model=CancelPackageRunRequest,
        response_model=CodePackageRunResponse,
        tags=("packages",),
    )
    async def cancel_code_package_run(ctx: RequestContext, body: CancelPackageRunRequest) -> CodePackageRunResponse:
        return await service.cancel_run(
            ctx.path_params["package_id"],
            ctx.path_params["package_run_id"],
            principal=ctx.principal,
            owner_scope=None,
            reason=body.reason,
        )


    @registry.operation(
        op_id="run_code_package_task_hook",
        method="POST",
        path="/api/v1/code-packages/{package_id}/tasks/{hook}",
        access="admin",
        mcp_tool="run_code_package_task_hook",
        summary="触发代码场景包周期/审阅任务钩子（start/pause/tick/dispose）",
        request_model=RunTaskHookRequest,
        response_model=RunTaskHookResponse,
        tags=("packages",),
    )
    async def run_code_package_task_hook(ctx: RequestContext, body: RunTaskHookRequest) -> RunTaskHookResponse:
        return await service.run_task_hook(ctx.path_params["package_id"], ctx.path_params["hook"], body)
    # ---- Retired config-package write rejection (410 CONFIG_PACKAGE_RETIRED) ----
    def _retired() -> None:
        raise ApiError(410, "CONFIG_PACKAGE_RETIRED", "配置型场景包已下线：请改用磁盘上的代码子工程（scene-packages/<包ID>/）")

    @registry.operation(
        op_id="retired_create_config_package",
        method="POST",
        path="/api/v1/packages",
        access="admin",
        summary="已下线配置型包写入入口（固定返回 410 CONFIG_PACKAGE_RETIRED）",
        request_model=RetiredConfigPackageRequest,
        response_model=RetiredConfigPackageResponse,
        tags=("packages",),
    )
    async def retired_create_config_package(_ctx: RequestContext, _body: RetiredConfigPackageRequest) -> RetiredConfigPackageResponse:
        _retired()
        return RetiredConfigPackageResponse()

    @registry.operation(
        op_id="retired_patch_config_package",
        method="PATCH",
        path="/api/v1/packages/{package_id}",
        access="admin",
        summary="已下线配置型包编辑入口（固定返回 410 CONFIG_PACKAGE_RETIRED）",
        request_model=RetiredConfigPackageRequest,
        response_model=RetiredConfigPackageResponse,
        tags=("packages",),
    )
    async def retired_patch_config_package(_ctx: RequestContext, _body: RetiredConfigPackageRequest) -> RetiredConfigPackageResponse:
        _retired()
        return RetiredConfigPackageResponse()

    @registry.operation(
        op_id="retired_publish_config_package",
        method="POST",
        path="/api/v1/packages/{package_id}/publish",
        access="admin",
        summary="已下线配置型包发布入口（固定返回 410 CONFIG_PACKAGE_RETIRED）",
        request_model=RetiredConfigPackageRequest,
        response_model=RetiredConfigPackageResponse,
        tags=("packages",),
    )
    async def retired_publish_config_package(_ctx: RequestContext, _body: RetiredConfigPackageRequest) -> RetiredConfigPackageResponse:
        _retired()
        return RetiredConfigPackageResponse()

    # ---- Legacy read-only archive (admin) ----
    @registry.operation(
        op_id="list_legacy_archive",
        method="GET",
        path="/api/v1/legacy-archive",
        access="admin",
        mcp_tool="list_legacy_archive",
        summary="只读分页查询历史退役配置包与兼容运行归档",
        response_model=LegacyArchiveListResponse,
        tags=("packages",),
    )
    async def list_legacy_archive(ctx: RequestContext) -> LegacyArchiveListResponse:
        q = dict(ctx.query_params)
        return await service.list_archive(
            kind=q.get("kind"),
            owner_scope=None,
            limit=_parse_int(q, "limit", default=20),
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_legacy_archive_item",
        method="GET",
        path="/api/v1/legacy-archive/{kind}/{archive_id}",
        access="admin",
        mcp_tool="get_legacy_archive_item",
        summary="只读读取单条历史归档快照",
        response_model=LegacyArchiveItem,
        tags=("packages",),
    )
    async def get_legacy_archive_item(ctx: RequestContext) -> LegacyArchiveItem:
        return await service.get_archive(ctx.path_params["kind"], ctx.path_params["archive_id"], owner_scope=None)

    # ---- Authenticated user-portal package & archive routes ----
    @registry.operation(
        op_id="list_own_packages",
        method="GET",
        path="/api/v1/self/packages",
        access="authenticated",
        mcp_tool="list_own_packages",
        summary="列出当前用户已获授权且启用的代码场景包",
        response_model=CodePackageListResponse,
        tags=("packages",),
    )
    async def list_own_packages(ctx: RequestContext) -> CodePackageListResponse:
        assert ctx.principal is not None
        return await service.list_self_packages(ctx.principal)

    @registry.operation(
        op_id="start_own_package_run",
        method="POST",
        path="/api/v1/self/packages/{package_id}/runs",
        access="authenticated",
        mcp_tool="start_own_package_run",
        idempotency="client_id",
        summary="用户门户启动授权代码场景包运行（单事务积分预扣与只退不补结算）",
        request_model=StartPackageRunRequest,
        response_model=CodePackageRunResponse,
        tags=("packages",),
    )
    async def start_own_package_run(ctx: RequestContext, body: StartPackageRunRequest) -> CodePackageRunResponse:
        assert ctx.principal is not None
        return await service.start_run(
            ctx.path_params["package_id"],
            body,
            principal=ctx.principal,
            enforce_package_acl=True,
            enforce_input_contract=True,
        )

    @registry.operation(
        op_id="list_own_package_runs",
        method="GET",
        path="/api/v1/self/packages/{package_id}/runs",
        access="authenticated",
        mcp_tool="list_own_package_runs",
        summary="分页列出当前用户在指定代码场景包的运行记录",
        response_model=CodePackageRunListResponse,
        tags=("packages",),
    )
    async def list_own_package_runs(ctx: RequestContext) -> CodePackageRunListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        return await service.list_runs(
            ctx.path_params["package_id"],
            principal=ctx.principal,
            owner_scope=ctx.principal.user_id,
            status=q.get("status"),
            limit=_parse_int(q, "limit", default=20),
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_own_package_run",
        method="GET",
        path="/api/v1/self/packages/{package_id}/runs/{package_run_id}",
        access="authenticated",
        mcp_tool="get_own_package_run",
        summary="读取当前用户自己的代码场景包运行详情",
        response_model=CodePackageRunResponse,
        tags=("packages",),
    )
    async def get_own_package_run(ctx: RequestContext) -> CodePackageRunResponse:
        assert ctx.principal is not None
        return await service.get_run(
            ctx.path_params["package_id"],
            ctx.path_params["package_run_id"],
            principal=ctx.principal,
            owner_scope=ctx.principal.user_id,
        )
    @registry.operation(
        op_id="cancel_own_package_run",
        method="POST",
        path="/api/v1/self/packages/{package_id}/runs/{package_run_id}/cancel",
        access="authenticated",
        mcp_tool="cancel_own_package_run",
        summary="取消当前用户运行中的代码场景包任务并退回未结算预扣积分",
        request_model=CancelPackageRunRequest,
        response_model=CodePackageRunResponse,
        tags=("packages",),
    )
    async def cancel_own_package_run(ctx: RequestContext, body: CancelPackageRunRequest) -> CodePackageRunResponse:
        assert ctx.principal is not None
        return await service.cancel_run(
            ctx.path_params["package_id"],
            ctx.path_params["package_run_id"],
            principal=ctx.principal,
            owner_scope=ctx.principal.user_id,
            reason=body.reason,
        )


    @registry.operation(
        op_id="read_own_package_store",
        method="GET",
        path="/api/v1/self/packages/{package_id}/store/{kv_key}",
        access="authenticated",
        mcp_tool="read_own_package_store",
        summary="只读读取授权代码场景包写入的工程状态键",
        response_model=PackageKvReadResponse,
        tags=("packages",),
    )
    async def read_own_package_store(ctx: RequestContext) -> PackageKvReadResponse:
        assert ctx.principal is not None
        return await service.read_self_store(ctx.principal, ctx.path_params["package_id"], ctx.path_params["kv_key"])

    @registry.operation(
        op_id="list_own_legacy_archive",
        method="GET",
        path="/api/v1/self/legacy-archive",
        access="authenticated",
        mcp_tool="list_own_legacy_archive",
        summary="只读分页查询属于当前用户自己的历史归档记录",
        response_model=LegacyArchiveListResponse,
        tags=("packages",),
    )
    async def list_own_legacy_archive(ctx: RequestContext) -> LegacyArchiveListResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        return await service.list_archive(
            kind=q.get("kind"),
            owner_scope=ctx.principal.user_id,
            limit=_parse_int(q, "limit", default=20),
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_own_legacy_archive_item",
        method="GET",
        path="/api/v1/self/legacy-archive/{kind}/{archive_id}",
        access="authenticated",
        mcp_tool="get_own_legacy_archive_item",
        summary="只读读取属于当前用户自己的历史归档详情",
        response_model=LegacyArchiveItem,
        tags=("packages",),
    )
    async def get_own_legacy_archive_item(ctx: RequestContext) -> LegacyArchiveItem:
        assert ctx.principal is not None
        return await service.get_archive(
            ctx.path_params["kind"], ctx.path_params["archive_id"], owner_scope=ctx.principal.user_id
        )

    @registry.operation(
        op_id="list_own_package_runs_all",
        method="GET",
        path="/api/v1/self/package-runs",
        access="authenticated",
        summary="用户门户列出当前账号跨服务运行记录",
        response_model=SelfPackageRunListCompatResponse,
        tags=("packages",),
    )
    async def list_own_package_runs_all(ctx: RequestContext) -> SelfPackageRunListCompatResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        return await service.list_self_runs_all(
            ctx.principal,
            package_id=q.get("packageId"),
            status=q.get("status"),
            limit=_parse_int(q, "limit", default=20),
            cursor=q.get("cursor"),
        )

    @registry.operation(
        op_id="get_own_package_run_compat",
        method="GET",
        path="/api/v1/self/package-runs/{package_run_id}",
        access="authenticated",
        summary="用户门户按运行 ID 读取运行详情",
        response_model=SelfPackageRunDetailResponse,
        tags=("packages",),
    )
    async def get_own_package_run_compat(ctx: RequestContext) -> SelfPackageRunDetailResponse:
        assert ctx.principal is not None
        return await service.get_self_run_by_id(ctx.principal, ctx.path_params["package_run_id"])

    @registry.operation(
        op_id="get_own_package_run_inputs_compat",
        method="GET",
        path="/api/v1/self/package-runs/{package_run_id}/inputs",
        access="authenticated",
        summary="用户门户读取场景包运行的原始输入快照",
        response_model=SelfPackageRunInputsResponse,
        tags=("packages",),
    )
    async def get_own_package_run_inputs_compat(ctx: RequestContext) -> SelfPackageRunInputsResponse:
        assert ctx.principal is not None
        return await service.get_self_run_inputs(ctx.principal, ctx.path_params["package_run_id"])
    @registry.operation(
        op_id="get_own_package_run_outputs_compat",
        method="GET",
        path="/api/v1/self/package-runs/{package_run_id}/outputs",
        access="authenticated",
        summary="用户门户读取场景包运行的产出媒体列表",
        response_model=SelfPackageRunOutputsResponse,
        tags=("packages",),
    )
    async def get_own_package_run_outputs_compat(ctx: RequestContext) -> SelfPackageRunOutputsResponse:
        assert ctx.principal is not None
        return await service.get_self_run_outputs(ctx.principal, ctx.path_params["package_run_id"])

    @registry.operation(
        op_id="get_own_package_detail_compat",
        method="GET",
        path="/api/v1/self/packages/{package_id}",
        access="authenticated",
        summary="用户门户读取单个已授权代码场景包表单详情",
        response_model=SelfPackageDetailResponse,
        tags=("packages",),
    )
    async def get_own_package_detail_compat(ctx: RequestContext) -> SelfPackageDetailResponse:
        assert ctx.principal is not None
        return await service.get_self_package_detail(ctx.principal, ctx.path_params["package_id"])

    @registry.operation(
        op_id="read_own_package_state_compat",
        method="GET",
        path="/api/v1/self/packages/{package_id}/state",
        access="authenticated",
        summary="用户门户读取场景包工程状态（可选 key）",
        response_model=SelfPackageStateResponse,
        tags=("packages",),
    )
    async def read_own_package_state_compat(ctx: RequestContext) -> SelfPackageStateResponse:
        assert ctx.principal is not None
        q = dict(ctx.query_params)
        return await service.read_self_state(ctx.principal, ctx.path_params["package_id"], q.get("key"))

    @registry.operation(
        op_id="prepare_own_package_compat",
        method="POST",
        path="/api/v1/self/packages/{package_id}/prepare",
        access="authenticated",
        summary="用户门户只读预检场景包积分上限",
        request_model=SelfPackagePrepareRequest,
        response_model=SelfPackagePrepareResponse,
        tags=("packages",),
    )
    async def prepare_own_package_compat(
        ctx: RequestContext, body: SelfPackagePrepareRequest
    ) -> SelfPackagePrepareResponse:
        assert ctx.principal is not None
        return await service.prepare_self_package(ctx.principal, ctx.path_params["package_id"], body)
