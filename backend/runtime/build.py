"""Build one hot-updatable generation's services and ASGI applications."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.app import StaticProxyFn, create_app
from backend.core.config import BackendSettings
from backend.core.db import Database


@dataclass(frozen=True, slots=True)
class GenerationBuildContext:
    """Stable host-owned objects shared by every generation build."""

    settings: BackendSettings
    generation_settings: BackendSettings
    db: Database | None
    run_store: Any
    scheduler: Any
    cancel_registry: Any
    data_dir: Path
    packages_root: Path | None
    assets_root: Path | None
    bun_executable: str | None
    static_proxy: StaticProxyFn | None
    frontend_ready: bool
    secure_cookies: bool
    trusted_origin: str | None
    # Single-tenant local/LAN mode: no accounts/permissions; access is gated by
    # source IP and every request runs as the fixed local owner. Defaults on.
    local_only: bool = True
    admission_gate: Any | None = None
    frontend_release_id: str | None = None
    tela_serve_manager: Any | None = None
    generation_id: str | None = None
    snapshot_root: Path | None = None


def _snapshot_packages_root(snapshot_root: Path | str) -> Path:
    raw = str(snapshot_root).strip()
    if not raw or raw == ".":
        raise ValueError("snapshot_root must not be empty")
    packages_dir = Path(raw).expanduser().resolve() / "scene-packages"
    if not packages_dir.is_dir():
        raise ValueError(f"snapshot scene-packages directory is missing: {packages_dir}")
    return packages_dir


def _resolve_packages_root(context: GenerationBuildContext) -> Path | None:
    """Use the generation snapshot's scene-packages; direct start keeps context.packages_root."""
    snapshot_root = getattr(context, "snapshot_root", None)
    if snapshot_root is not None:
        return _snapshot_packages_root(snapshot_root)
    if __name__.startswith("_zane_gen_"):
        # Loaded via GenerationLoader: __file__ is <code_snapshot>/backend/runtime/build.py.
        # Also covers a boot-time RuntimeHost that predates passing snapshot_root.
        return _snapshot_packages_root(Path(__file__).resolve().parents[2])
    return context.packages_root


def build_services(context: GenerationBuildContext) -> dict[str, Any]:
    """Construct generation-scoped services using host-owned shared infrastructure."""
    from backend.domains.assets.repo import MemoryAssetRepo, PostgresAssetRepo
    from backend.domains.assets.service import AssetService
    from backend.domains.auth.repo import MemoryAuthRepo, PostgresAuthRepo
    from backend.domains.auth.service import AuthService
    from backend.domains.credits.repo import MemoryCreditRepo, PostgresCreditRepo
    from backend.domains.credits.service import CreditService
    from backend.domains.feedback.repo import MemoryFeedbackRepo, PostgresFeedbackRepo
    from backend.domains.feedback.service import FeedbackService
    from backend.domains.packages.extensions import get_default_extension_registry
    from backend.domains.packages.repo import MemoryPackageRepo, PostgresPackageRepo
    from backend.domains.packages.runtime import PackageRuntime
    from backend.domains.packages.service import CodePackageService
    from backend.domains.runs.service import RunService
    from backend.domains.scenes.repo import MemorySceneRepo, PostgresSceneRepo
    from backend.domains.scenes.service import SceneService
    from backend.domains.settings.repo import MemorySettingsRepo, PostgresSettingsRepo
    from backend.domains.settings.service import QwenTtsSettingsService
    from backend.domains.settings.system_service import SystemSettingsService
    from backend.domains.settings.video_postproc_service import VideoPostprocSettingsService
    from backend.engine.executor import WorkflowExecutor
    from backend.engine.http_client import SafeHttpClient
    from backend.engine.providers.core import build_default_provider_registry
    from backend.engine.queue import MemoryRunStore
    from backend.engine.tela_serve import TelaServeManager
    from backend.js_worker.client import BunJsWorkerClient

    admission_gate = getattr(context, "admission_gate", None)
    if context.db is not None:
        auth_repo = PostgresAuthRepo(context.db)
        credit_repo = PostgresCreditRepo(context.db)
        settings_repo = PostgresSettingsRepo(context.db)
        scene_repo = PostgresSceneRepo(context.db)
        asset_repo = PostgresAssetRepo(context.db)
        pkg_repo = PostgresPackageRepo(context.db, admission_gate=admission_gate)
        fb_repo = PostgresFeedbackRepo(context.db)
    else:
        auth_repo = MemoryAuthRepo()
        # The queue outlives its generation-scoped services. Reuse its ledger
        # for both debits/refunds and the credit/package APIs across promotions.
        if isinstance(context.run_store, MemoryRunStore):
            if context.run_store._credit_repo is None:
                context.run_store._credit_repo = MemoryCreditRepo()
            credit_repo = context.run_store._credit_repo
        else:
            credit_repo = MemoryCreditRepo()
        settings_repo = MemorySettingsRepo()
        scene_repo = MemorySceneRepo()
        asset_repo = MemoryAssetRepo()
        pkg_repo = MemoryPackageRepo(credit_repo=credit_repo)
        fb_repo = MemoryFeedbackRepo()

    scheduler = context.scheduler
    auth_svc = AuthService(auth_repo)
    credit_svc = CreditService(credit_repo)
    auth_svc.bind_credits(credit_svc)
    credit_svc.bind_identity(auth_svc)
    settings_svc = QwenTtsSettingsService(settings_repo)
    # Tela owns the executable/model root, so video-postproc readiness reads that document.
    video_postproc_svc = VideoPostprocSettingsService(
        settings_repo, tela_reader=lambda: sys_settings_svc.get_tela()
    )
    sys_settings_svc = SystemSettingsService(
        settings_repo,
        qwen_service=settings_svc,
        video_postproc_service=video_postproc_svc,
        scheduler=scheduler,
        data_dir=context.data_dir,
    )
    scene_svc = SceneService(scene_repo, settings_repo=settings_repo)
    resolved_assets = context.assets_root if context.assets_root is not None else (context.data_dir / "assets")
    asset_svc = AssetService(asset_repo, blob_root=resolved_assets, run_store=context.run_store)
    # Code steps opt in per-step via fileAccess.enabled; confine reads to the source tree.
    js_worker = BunJsWorkerClient(
        bun_executable=context.bun_executable,
        file_access_root=context.settings.source_root,
    )

    async def is_run_active() -> bool:
        # 查整个共享队列，不仅看本 generation 已 claim 的任务；查询失败由 timer 重试。
        for status in ("queued", "running", "cancelling", "waiting"):
            rows = await context.run_store.list_runs(
                project_key=None, owner_user_id=None, status=status, limit=1,
                after_created_at=None, after_run_id=None,
            )
            if rows:
                return True
        return False

    # 优先复用宿主级共享受管实例（跨热更新保持单租约与常驻模型）；无宿主注入时退回本代自建。
    host_tela_manager = getattr(context, "tela_serve_manager", None)
    tela_serve_manager = (
        host_tela_manager if host_tela_manager is not None else TelaServeManager(is_run_active=is_run_active)
    )
    providers = build_default_provider_registry(
        js_worker=js_worker,
        settings_repo=settings_repo,
        artifacts_root=context.data_dir / "runs",
        http_client_factory=SafeHttpClient,
        tela_serve_manager=tela_serve_manager,
        scene_service=scene_svc,
    )
    executor = WorkflowExecutor(
        context.run_store, providers, scheduler, cancel_registry=context.cancel_registry,
        tela_serve_manager=tela_serve_manager,
    )
    run_svc = RunService(
        context.run_store,
        executor=executor,
        settings_repo=settings_repo,
        cancel_registry=context.cancel_registry,
        data_dir=context.data_dir,
        asset_service=asset_svc,
        scene_service=scene_svc,
        admission_gate=admission_gate,
    )
    extensions = get_default_extension_registry()
    package_runtime = PackageRuntime(scene_svc, run_svc, asset_svc, pkg_repo, data_dir=context.data_dir,
                                      video_postproc=video_postproc_svc, admission_gate=admission_gate,
                                      extensions=extensions)
    async def _read_child_runs(package_run_id: str) -> list[dict[str, Any]]:
        listed = await run_svc.list_runs(package_run_id=package_run_id, limit=50)
        return [item.model_dump(mode="json") for item in listed.items]

    pkg_svc = CodePackageService(
        pkg_repo, packages_root=_resolve_packages_root(context),
        js_worker=BunJsWorkerClient(bun_executable=context.bun_executable, file_access_root=_resolve_packages_root(context)),
        scene_runner=package_runtime.run_scene, asset_saver=package_runtime.save_asset,
        export_writer=package_runtime.write_export, export_reader=package_runtime.read_export,
        child_runs_reader=_read_child_runs,
        admission_gate=admission_gate,
        generation_id=context.generation_id,
        extensions=extensions,
    )
    credit_svc.bind_package_validator(pkg_svc.require_bindable_package)
    fb_svc = FeedbackService(fb_repo, auth_service=auth_svc)
    return {
        "auth_service": auth_svc,
        "credit_service": credit_svc,
        "settings_service": settings_svc,
        "system_settings_service": sys_settings_svc,
        "scene_service": scene_svc,
        "asset_service": asset_svc,
        "run_service": run_svc,
        "run_executor": executor,
        "package_service": pkg_svc,
        "feedback_service": fb_svc,
        "tela_serve_manager": tela_serve_manager,
    }


def build_apps(
    context: GenerationBuildContext,
    services: dict[str, Any],
    *,
    manage_worker_lifecycle: bool = False,
    public_enabled: bool = True,
) -> tuple[Any, Any | None]:
    """Assemble listener apps from one shared service set."""
    common = {
        "db": context.db,
        "manage_db_lifecycle": False,
        "secure_cookies": context.secure_cookies,
        "frontend_ready": context.frontend_ready,
        "static_proxy": context.static_proxy,
        "trusted_origin": context.trusted_origin,
        "manage_worker_lifecycle": manage_worker_lifecycle,
        "admission_gate": context.admission_gate,
        "local_only": context.local_only,
        # Report the served frontend release (which matches the active ManagedFrontend
        # when frontend hot-update is enabled, or the host's boot release otherwise).
        "frontend_release_id": context.frontend_release_id or context.settings.release_id,
    }
    admin_services = (
        {**services, "tela_serve_manager": None}
        if getattr(context, "tela_serve_manager", None) is not None
        else services
    )
    admin_app = create_app(
        context.generation_settings,
        **common,
        public_user_only=False,
        **admin_services,
    )
    public_app = None
    if public_enabled:
        # 公共用户入口面向外网反代/穿透：固定关闭 local_only 并开启 public_user_only（仅卡密登录），
        # 封禁全部管理 API；只在 admin app 的 lifespan 关闭常驻 serve，public app 不重复停同一个实例。
        public_services = {**services, "run_executor": None, "tela_serve_manager": None}
        public_common = {**common, "local_only": False}
        public_app = create_app(
            context.generation_settings,
            **public_common,
            public_user_only=True,
            is_public_entry=True,
            **public_services,
        )
    return admin_app, public_app


def build_generation(context: GenerationBuildContext) -> dict[str, Any]:
    """Build the admin and public applications for one generation."""
    services = build_services(context)
    admin_app, public_app = build_apps(context, services)
    executor = services["run_executor"]

    manager = services["tela_serve_manager"]
    host_owned_tela = getattr(context, "tela_serve_manager", None) is not None
    try:
        build_loop = asyncio.get_running_loop()
    except RuntimeError:
        # 热更新 host 在 executor 线程里构建，关闭时再取宿主事件循环。
        build_loop = None
    closed = False
    stop_task: asyncio.Task[None] | None = None

    def close() -> None:
        """Stop generation-owned serve without closing host-owned infrastructure."""
        nonlocal closed, stop_task
        if closed:
            return
        closed = True
        if host_owned_tela or manager is None:
            return
        closed = True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = build_loop
        if loop is not None and loop.is_running():
            def schedule_stop() -> None:
                nonlocal stop_task
                # 保留任务引用至 generation 回收；manager.stop 本身也幂等。
                stop_task = loop.create_task(manager.stop(), name="tela-generation-stop")

            loop.call_soon_threadsafe(schedule_stop)
        else:
            # 同步构建/关闭且尚无运行中的 loop（serve 未启动）的兜底路径。
            asyncio.run(manager.stop())

    return {
        "admin_app": admin_app,
        "public_app": public_app,
        "services": services,
        "executor": executor,
        "close": close,
    }
