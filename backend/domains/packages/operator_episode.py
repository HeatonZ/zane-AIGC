"""Local operator actions on an existing, explicitly selected owner's drama ledger."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import json
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, ValidationError, model_validator
from pydantic_core import PydanticCustomError

from backend.contracts.registry import OperationRegistry
from backend.core.errors import ApiError
from backend.core.security import Principal, RequestContext
from backend.domains.auth.service import AuthService, card_owner_id
from .episode_credentials import configured_keys
from .models import StartPackageRunRequest
from .creation_fence import CreationFence
from .service import CodePackageService, EpisodeWriteFence

PACKAGE = "drama_studio"
BASE = "/api/v1/admin/drama-episodes"
TOOLS = frozenset({"admin_list_owner_episodes", "admin_get_owner_episode", "admin_act_on_owner_episode",
                   "admin_create_owner_drama", "admin_get_owner_drama_series"})


def resolve_scope(provided: str | None) -> Literal["admin_safe", "admin_ops"] | None:
    """An existing filmmaker/address grants no operator capability. Keys are never logged."""
    if not provided or len(provided) > 512 or not provided.isascii():
        return None
    safe, ops = configured_keys()
    if safe and safe == ops:
        return None
    for candidate, scope in ((ops, "admin_ops"), (safe, "admin_safe")):
        if 32 <= len(candidate) <= 512 and candidate.isascii() and hmac.compare_digest(provided, candidate):
            return scope  # type: ignore[return-value]
    return None


def operator_tools(ctx: RequestContext) -> frozenset[str]:
    if (ctx.public_user_only or ctx.is_public_entry or ctx.principal is None or
        not ctx.principal.enabled or ctx.principal.role != "admin" or not ctx.episode_operator_scope):
        raise ApiError(403, "EPISODE_OPERATOR_REQUIRED", "需要此管理入口的分集操作凭据")
    return TOOLS if ctx.episode_operator_scope == "admin_ops" else TOOLS - {"admin_act_on_owner_episode", "admin_create_owner_drama"}


def missing() -> ApiError:
    return ApiError(404, "OBJECT_NOT_FOUND", "找不到该归属者已获授权的分集")


class OwnerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ownerType: Literal["user", "card"]
    ownerId: str = Field(min_length=1, max_length=90, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")

    def canonical_owner(self) -> str:
        return card_owner_id(self.ownerId) if self.ownerType == "card" else self.ownerId


class EpisodeInput(OwnerInput):
    episodeKey: str = Field(min_length=1, max_length=100)
    episodeRef: str = Field(pattern=r"^[a-f0-9]{64}$")


_AssetId = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]
_ShotBrief = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
_Direction = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class RetakeAsset(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    assetId: _AssetId
    assetVersion: int = Field(gt=0, le=2_147_483_647)

    def identity(self) -> tuple[str, int]:
        return self.assetId, self.assetVersion


class RetakeReferences(BaseModel):
    cast: list[RetakeAsset] = Field(default_factory=list)
    location: list[RetakeAsset] = Field(default_factory=list)
    props: list[RetakeAsset] = Field(default_factory=list)


class SegmentRetake(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    brief: _ShotBrief | None = None
    director_notes: _Direction | None = None
    cast: list[RetakeAsset] | None = Field(default=None, min_length=1, max_length=7)
    location: RetakeAsset | None = None
    props: list[RetakeAsset] | None = Field(default=None, min_length=1, max_length=7)

    def references(self) -> RetakeReferences:
        return RetakeReferences(cast=self.cast or [], location=[self.location] if self.location else [],
                                props=self.props or [])

    @model_validator(mode="after")
    def _bounded_retake(self) -> "SegmentRetake":
        refs = self.references()
        all_refs = refs.cast + refs.location + refs.props
        if not (self.brief or self.director_notes or all_refs):
            raise PydanticCustomError("retake_input_required", "重拍至少需要一项镜头修改")
        if len(all_refs) > 7 or len({ref.identity() for ref in all_refs}) != len(all_refs):
            raise PydanticCustomError("invalid_retake_references", "最多指定七张不重复的参考素材")
        return self

    def native_inputs(self) -> dict[str, Any]:
        return {
            **self.model_dump(include={"brief", "director_notes"}, exclude_none=True),
            "_operator_retake_refs": self.references().model_dump(),
        }


class EpisodeAction(EpisodeInput):
    action: Literal["produce_segment", "select_take", "assemble_episode"]
    segment: str | None = Field(default=None, min_length=1, max_length=40)
    takeId: str | None = Field(default=None, min_length=1, max_length=128)
    expectedRevision: int = Field(gt=0)
    requestId: str = Field(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    retake: SegmentRetake | None = Field(default=None, description="仅重拍此段；新版本不自动选用")
    auto_subtitles: StrictBool = Field(
        default_factory=lambda: True,
        description="仅 assemble_episode 可用；false 不自动添加对白字幕，省略沿用原合片设置",
    )

    @model_validator(mode="after")
    def _exact_action(self) -> "EpisodeAction":
        if (self.action != "assemble_episode") != (self.segment is not None):
            raise PydanticCustomError("invalid_episode_segment", "分段操作需要准确的段号；整集合片不接收段号")
        if (self.action == "select_take") != (self.takeId is not None):
            raise PydanticCustomError("invalid_episode_take", "只有采纳版本操作接收 takeId")
        if self.retake is not None and self.action != "produce_segment":
            raise PydanticCustomError("invalid_retake_action", "重拍参数只允许用于 produce_segment")
        if "auto_subtitles" in self.model_fields_set and self.action != "assemble_episode":
            raise PydanticCustomError("invalid_subtitle_action", "字幕设置只允许用于 assemble_episode")
        return self


class _CreationName(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    series: str = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def _valid_series(self) -> "_CreationName":
        if not _creation_name(self.series):
            raise PydanticCustomError("invalid_drama_name", "剧名格式无效")
        return self


class NewSeries(_CreationName):
    action: Literal["create_series"]
    series_bible: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=12000)]
    format_preset: Literal["3d_manju", "vertical_shuangju", "2d_manju", "dynamic_manga", "cinematic_short"] = "3d_manju"
    style: str | None = Field(default=None, max_length=1000)
    director_treatment: str | None = Field(default=None, max_length=2000)


class NewEpisode(_CreationName):
    action: Literal["create_episode"]
    seriesRef: str = Field(pattern=r"^[a-f0-9]{64}$")
    expectedSeriesRevision: int = Field(gt=0)
    episodeNo: str = Field(min_length=1, max_length=40)
    script: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30000)]
    idea: Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)] = ""

    @model_validator(mode="after")
    def _valid_number(self) -> "NewEpisode":
        if not _creation_name(self.episodeNo):
            raise PydanticCustomError("invalid_drama_name", "集号格式无效")
        return self


class OwnerCreation(OwnerInput):
    requestId: str = Field(min_length=8, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    creation: Annotated[NewSeries | NewEpisode, Field(discriminator="action")]


class OwnerSeriesLookup(OwnerInput):
    series: str = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def _valid_series(self) -> "OwnerSeriesLookup":
        if not _creation_name(self.series):
            raise PydanticCustomError("invalid_drama_name", "剧名格式无效")
        return self


class OwnerSeriesHead(BaseModel):
    series: str
    seriesRef: str
    revision: int


class OwnerCreationReceipt(BaseModel):
    packageRunId: str
    status: str
    targetOwnerId: str
    seriesRef: str
    targetRef: str
    replayed: bool
    errorCode: str | None = None



class EpisodeEntry(BaseModel):
    series: str
    episodeNo: str
    episodeKey: str
    episodeRef: str


class Catalog(BaseModel):
    ownerType: Literal["user", "card"]
    ownerId: str
    items: list[EpisodeEntry]


class SegmentInfo(BaseModel):
    segment: str
    status: str
    activeTakeId: str | None
    completedTakeIds: list[str]


class Detail(EpisodeEntry):
    revision: int
    segments: list[SegmentInfo]
    retakeReferences: RetakeReferences | None = None


class Receipt(BaseModel):
    packageRunId: str
    status: str
    targetOwnerId: str
    episodeRef: str
    replayed: bool


def _digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _store_hash(value: str) -> str:
    # Byte-for-byte compatibility with drama_studio/lib/state.mjs#hashStoreToken.
    h1, h2 = 0x811c9dc5, 0x9e3779b9
    for i, byte in enumerate(value.encode()):
        h1 = ((h1 ^ byte) * 0x01000193) & 0xffffffff
        h2 = ((h2 ^ (byte + i)) * 0x85ebca6b) & 0xffffffff
    return f"{h1:08x}{h2:08x}"


def _valid_name(s: Any) -> bool:
    return (isinstance(s, str) and 0 < len(s) <= 40 and s == s.strip()
            and not any(ord(c) < 32 or c in '\\/:*?"<>|' for c in s)
            and not (s.startswith(".") or s.endswith(".") or ".." in s))


def _entry(owner: str, key: str, data: Any) -> EpisodeEntry | None:
    if not isinstance(data, dict) or data.get("deleted"):
        return None
    series, episode = data.get("series"), data.get("episode_no")
    if not (_valid_name(series) and _valid_name(episode) and key == data.get("key") == f"{series} #{episode}"):
        return None
    return EpisodeEntry(series=series, episodeNo=episode, episodeKey=key, episodeRef=_digest(PACKAGE, owner, key))


def _segments(ep: dict[str, Any]) -> list[SegmentInfo]:
    segments = ep.get("segments")
    if not isinstance(segments, dict):
        return []
    result = []
    for name, value in segments.items():
        if not _valid_name(name) or not isinstance(value, dict):
            continue
        takes = value.get("takes", [])
        completed = [t["takeId"] for t in takes if isinstance(t, dict) and t.get("status") == "completed"
                     and isinstance(t.get("takeId"), str)] if isinstance(takes, list) else []
        result.append(SegmentInfo(segment=name, status=str(value.get("status") or "draft"),
                                  activeTakeId=value.get("activeTakeId") if isinstance(value.get("activeTakeId"), str) else None,
                                  completedTakeIds=completed))
    return result


def _registered_ref_versions(episode: dict[str, Any], series: dict[str, Any], key: str) -> list[RetakeAsset]:
    # Match drama_studio's resolveInheritedContext: an episode list wins over its series.
    local = episode.get(key)
    available = local if isinstance(local, list) and local else series.get(key)
    found: dict[tuple[str, int], RetakeAsset] = {}
    for raw in available if isinstance(available, list) else ():
        if isinstance(raw, dict):
            try:
                ref = RetakeAsset(assetId=raw.get("assetId"), assetVersion=raw.get("assetVersion"))
            except ValidationError:
                continue
            found.setdefault(ref.identity(), ref)
    return list(found.values())
def _creation_name(value: str) -> bool:
    return _valid_name(value) and "#" not in value and value not in {
        "__proto__", "constructor", "prototype", "toString", "valueOf",
    }


def _series_ref(owner: str, series: str) -> str:
    return _digest(PACKAGE, owner, "series", series)


def _new_conflict() -> ApiError:
    return ApiError(409, "DRAMA_ALREADY_EXISTS", "已存在同名档案或未清理历史，禁止覆盖")


def _catalog_maps(value: Any) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    if not isinstance(value, dict):
        raise ApiError(409, "EPISODE_REVISION_CHANGED", "剧集目录无效")
    series, episodes, names = value.get("series", {}), value.get("episodes", {}), value.get("seriesList", [])
    if not isinstance(series, dict) or not isinstance(episodes, dict) or not isinstance(names, list):
        raise ApiError(409, "EPISODE_REVISION_CHANGED", "剧集目录无效")
    return series, episodes, names





@dataclass
class EpisodeOperator:
    packages: CodePackageService
    auth: AuthService

    async def _owner(self, ctx: RequestContext, req: OwnerInput) -> Principal:
        operator_tools(ctx)
        return await self._active_subject(req.canonical_owner())

    async def _active_subject(self, owner_id: str) -> Principal:
        subject = await self.auth.resolve_operator_subject(owner_id)
        if not subject or subject.user_id != owner_id or subject.role != "user" or not subject.enabled or PACKAGE not in subject.package_ids:
            raise missing()
        return subject

    async def _catalog(self, subject: Principal) -> dict[str, EpisodeEntry]:
        try:
            doc = await self.packages.read_self_store(subject, PACKAGE, "episode-state")
        except ApiError as err:
            if err.code == "OBJECT_NOT_FOUND":
                return {}
            raise
        rows = doc.value.get("episodes") if isinstance(doc.value, dict) else None
        return {key: row for key, value in rows.items() if (row := _entry(subject.user_id, key, value))} if isinstance(rows, dict) else {}

    async def list(self, ctx: RequestContext, req: OwnerInput) -> Catalog:
        subject = await self._owner(ctx, req)
        return Catalog(ownerType=req.ownerType, ownerId=req.ownerId, items=list((await self._catalog(subject)).values()))

    async def _read(
        self, subject: Principal, req: EpisodeInput, *, include_refs: bool = False,
    ) -> tuple[Detail, EpisodeWriteFence]:
        entry = (await self._catalog(subject)).get(req.episodeKey)
        if not entry or entry.episodeRef != req.episodeRef:
            raise missing()
        shard = "ep_" + _store_hash(entry.series + "\0" + entry.episodeNo)
        row = await self.packages.read_self_store(subject, PACKAGE, shard)
        if _entry(subject.user_id, entry.episodeKey, row.value) != entry:
            raise missing()
        series_shard = "series_" + _store_hash(entry.series)
        refs = None
        if include_refs:
            series: dict[str, Any] = {}
            try:
                shared = await self.packages.read_self_store(subject, PACKAGE, series_shard)
                if isinstance(shared.value, dict) and shared.value.get("series") == entry.series:
                    series = shared.value
            except ApiError as err:
                if err.code != "OBJECT_NOT_FOUND":
                    raise
            refs = RetakeReferences(
                cast=_registered_ref_versions(row.value, series, "character_assets"),
                location=_registered_ref_versions(row.value, series, "scene_assets"),
                props=_registered_ref_versions(row.value, series, "prop_assets"),
            )
        detail = Detail(**entry.model_dump(), revision=row.revision, segments=_segments(row.value), retakeReferences=refs)
        return detail, EpisodeWriteFence(shard, series_shard, entry.episodeKey, row.revision,
                                         lambda: self._active_subject(subject.user_id))

    async def _owned_row(self, subject: Principal, key: str) -> Any:
        try:
            return await self.packages.read_self_store(subject, PACKAGE, key)
        except ApiError as err:
            if err.code == "OBJECT_NOT_FOUND":
                return None
            raise

    async def get_series(self, ctx: RequestContext, req: OwnerSeriesLookup) -> OwnerSeriesHead:
        subject = await self._owner(ctx, req)
        book = await self._owned_row(subject, "episode-state")
        row = await self._owned_row(subject, "series_" + _store_hash(req.series))
        if not book or not row:
            raise missing()
        series, _, _ = _catalog_maps(book.value)
        if (not isinstance(series.get(req.series), dict) or series[req.series].get("series") != req.series
                or not isinstance(row.value, dict) or
                row.value.get("series") != req.series or row.value.get("deleted")):
            raise missing()
        return OwnerSeriesHead(series=req.series, seriesRef=_series_ref(subject.user_id, req.series), revision=row.revision)

    async def create(self, ctx: RequestContext, req: OwnerCreation) -> OwnerCreationReceipt:
        if "admin_create_owner_drama" not in operator_tools(ctx):
            raise ApiError(403, "EPISODE_WRITE_REQUIRED", "只读凭据不能新建档案")
        subject = await self._owner(ctx, req)
        actor = ctx.principal
        assert actor is not None
        command = req.creation
        series_ref = _series_ref(subject.user_id, command.series)
        episode_no = command.episodeNo if isinstance(command, NewEpisode) else None
        episode_key = f"{command.series} #{episode_no}" if episode_no is not None else None
        target_ref = _digest(PACKAGE, subject.user_id, episode_key) if episode_key else series_ref
        fingerprint = _digest(req.model_dump_json())
        run_id = "op_" + _digest(PACKAGE, actor.user_id, subject.user_id, req.requestId)
        audit = {"actorUserId": actor.user_id, "targetOwnerId": subject.user_id,
                 "episodeRef": target_ref, "action": command.action, "fingerprint": fingerprint}

        async def prior() -> OwnerCreationReceipt | None:
            try:
                run = await self.packages.get_run(PACKAGE, run_id, principal=subject, owner_scope=subject.user_id)
            except ApiError as err:
                if err.code == "OBJECT_NOT_FOUND":
                    return None
                raise
            if run.snapshot.get("operatorAction") != audit:
                raise ApiError(409, "OPERATOR_REQUEST_CONFLICT", "相同请求编号已用于另一项操作")
            error = run.snapshot.get("error")
            code = error.get("code") if isinstance(error, dict) else None
            target_key = "series_" + _store_hash(command.series) if episode_no is None else (
                "ep_" + _store_hash(command.series + "\0" + episode_no))
            # A completed immutable run is only authoritative for new ledgers if the
            # same transaction persisted the accepted target's provenance. Later edits
            # to that ledger do not invalidate the already committed creation receipt.
            status = run.status
            if status == "completed" and run.snapshot.get("creationCommitted") != {
                "targetKey": subject.user_id + "/" + target_key, "runId": run_id,
            }:
                status, code = "failed", "EPISODE_OUTCOME_UNCONFIRMED"
            return OwnerCreationReceipt(packageRunId=run_id, status=status, targetOwnerId=subject.user_id,
                                        seriesRef=series_ref, targetRef=target_ref, replayed=True,
                                        errorCode=code[:100] if isinstance(code, str) else None)

        existing = await prior()
        if existing is not None:
            return existing

        try:
            series_shard = "series_" + _store_hash(command.series)
            summary = await self._owned_row(subject, "episode-state")
            series_row = await self._owned_row(subject, series_shard)
            index_value = summary.value if summary else None
            series_map, episodes, names = _catalog_maps(index_value if summary else {})
            inputs = {"action": command.action, "series": command.series}
            if isinstance(command, NewSeries):
                if (series_row is not None or command.series in series_map or command.series in names or
                        any(isinstance(item, dict) and item.get("series") == command.series for item in episodes.values())):
                    raise _new_conflict()
                shard = series_shard
                inputs.update(command.model_dump(exclude={"action", "series"}, exclude_none=True))
            else:
                assert episode_no is not None and episode_key is not None
                if (command.seriesRef != series_ref or not isinstance(series_map.get(command.series), dict) or
                        series_map[command.series].get("series") != command.series or
                        series_row is None or not isinstance(series_row.value, dict) or
                        series_row.value.get("series") != command.series or series_row.value.get("deleted") or
                        not isinstance(series_row.value.get("series_bible"), str) or not series_row.value["series_bible"].strip()):
                    raise missing()
                if series_row.revision != command.expectedSeriesRevision:
                    raise ApiError(409, "EPISODE_REVISION_CHANGED", "剧集设定已变更，请重新读取")
                shard = "ep_" + _store_hash(command.series + "\0" + episode_no)
                if episode_key in episodes or await self._owned_row(subject, shard) is not None:
                    raise _new_conflict()
                inputs.update({"episode_no": episode_no, "script": command.script, "idea": command.idea})
            fence = CreationFence(
                owner_id=subject.user_id, action=command.action, series=command.series, episode_no=episode_no,
                shard=shard, series_shard=series_shard, index_revision=summary.revision if summary else 0,
                index_value=index_value, series_revision=series_row.revision if series_row else 0,
                series_value=series_row.value if series_row else None,
                reauthorize=lambda: self._active_subject(subject.user_id),
                package_id=PACKAGE,
            )
        except ApiError as err:
            if err.status_code in (404, 409):
                replay = await prior()
                if replay is not None:
                    return replay
            raise
        try:
            run = await self.packages.start_run(PACKAGE, StartPackageRunRequest(
                packageRunId=run_id, inputs=inputs, asyncMode=True), principal=subject,
                enforce_package_acl=True, operator_audit=audit, episode_fence=fence)
        except ApiError as err:
            if err.code == "PACKAGE_RUN_ALREADY_EXISTS":
                replay = await prior()
                if replay is not None:
                    return replay
            raise
        return OwnerCreationReceipt(packageRunId=run.packageRunId, status=run.status, targetOwnerId=subject.user_id,
                                    seriesRef=series_ref, targetRef=target_ref, replayed=False)


    async def detail(self, ctx: RequestContext, req: EpisodeInput) -> Detail:
        subject = await self._owner(ctx, req)
        return (await self._read(subject, req, include_refs=True))[0]

    async def act(self, ctx: RequestContext, req: EpisodeAction) -> Receipt:
        if "admin_act_on_owner_episode" not in operator_tools(ctx):
            raise ApiError(403, "EPISODE_WRITE_REQUIRED", "只读凭据不能执行制作操作")
        subject = await self._owner(ctx, req)
        actor = ctx.principal
        assert actor is not None
        # Unspecified options are never forwarded or included in earlier requests' fingerprints.
        subtitles_specified = "auto_subtitles" in req.model_fields_set
        excluded = {"retake"} if req.retake is None else set()
        if not subtitles_specified:
            excluded.add("auto_subtitles")
        fingerprint = _digest(req.model_dump_json(exclude=excluded))
        run_id = "op_" + _digest(PACKAGE, actor.user_id, subject.user_id, req.requestId)
        audit = {"actorUserId": actor.user_id, "targetOwnerId": subject.user_id,
                 "episodeRef": req.episodeRef, "action": req.action, "fingerprint": fingerprint}

        async def existing() -> Receipt | None:
            try:
                run = await self.packages.get_run(PACKAGE, run_id, principal=subject, owner_scope=subject.user_id)
            except ApiError as err:
                if err.code == "OBJECT_NOT_FOUND":
                    return None
                raise
            if run.snapshot.get("operatorAction") != audit:
                raise ApiError(409, "OPERATOR_REQUEST_CONFLICT", "相同请求编号已用于另一项操作")
            return Receipt(packageRunId=run_id, status=run.status, targetOwnerId=subject.user_id,
                           episodeRef=req.episodeRef, replayed=True)

        prior = await existing()
        if prior is not None:
            return prior
        chosen = req.retake.references() if req.retake is not None else RetakeReferences()
        detail, fence = await self._read(subject, req, include_refs=bool(chosen.cast or chosen.location or chosen.props))
        if detail.revision != req.expectedRevision:
            raise ApiError(409, "EPISODE_REVISION_CHANGED", "分集已更新，请重新选择")
        segment = next((s for s in detail.segments if s.segment == req.segment), None)
        if req.segment and (not segment or (req.takeId and req.takeId not in segment.completedTakeIds)):
            raise missing()
        # The public tool name produce_segment dispatches the native run_segment package action.
        native_action = "run_segment" if req.action == "produce_segment" else req.action
        inputs: dict[str, Any] = {"action": native_action, "series": detail.series, "episode_no": detail.episodeNo}
        if subtitles_specified:
            inputs["auto_subtitles"] = req.auto_subtitles
        if req.segment:
            inputs["segment"] = req.segment
        if req.takeId:
            inputs["take_id"] = req.takeId
        if req.retake is not None:
            # Membership in the original owner's effective reference lists.
            # The child still resolves the actual asset bytes as that owner.
            allowed = detail.retakeReferences or RetakeReferences()
            for requested, registered in (
                (chosen.cast, allowed.cast), (chosen.location, allowed.location), (chosen.props, allowed.props),
            ):
                if not {ref.identity() for ref in requested} <= {ref.identity() for ref in registered}:
                    raise ApiError(404, "OBJECT_NOT_FOUND", "参考素材不属于该分集的对应素材类别")
            fence.retake_segment = req.segment
            inputs.update(req.retake.native_inputs())
        try:
            run = await self.packages.start_run(PACKAGE, StartPackageRunRequest(
                packageRunId=run_id, inputs=inputs, asyncMode=True), principal=subject,
                enforce_package_acl=True, operator_audit=audit, episode_fence=fence)
        except ApiError as err:
            if err.code == "PACKAGE_RUN_ALREADY_EXISTS":
                replay = await existing()
                if replay is not None:
                    return replay
            raise
        return Receipt(packageRunId=run.packageRunId, status=run.status, targetOwnerId=subject.user_id,
                       episodeRef=req.episodeRef, replayed=False)


def register_episode_operator(registry: OperationRegistry, service: EpisodeOperator) -> None:
    register = registry.operation
    register(op_id="admin_list_owner_episodes", method="POST", path=BASE + "/list", access="admin",
             mcp_tool="admin_list_owner_episodes", summary="按一个既有归属者列出短剧分集，不读取卡密",
             request_model=OwnerInput, response_model=Catalog, tags=("packages",))(service.list)
    register(op_id="admin_get_owner_episode", method="POST", path=BASE + "/inspect", access="admin",
             mcp_tool="admin_get_owner_episode", summary="按归属者和分集定位标记查看段落及已完成版本",
             request_model=EpisodeInput, response_model=Detail, tags=("packages",))(service.detail)
    register(op_id="admin_act_on_owner_episode", method="POST", path=BASE + "/actions", access="admin",
             mcp_tool="admin_act_on_owner_episode", idempotency="client_id",
             summary="操作既有用户分集；重拍可带本段提示及已登记素材、不自动选新片；合片可设自动字幕；同请求不重复执行",
             request_model=EpisodeAction, response_model=Receipt, tags=("packages",))(service.act)
    register(op_id="admin_get_owner_drama_series", method="POST", path=BASE + "/series", access="admin",
             mcp_tool="admin_get_owner_drama_series", summary="读取指定既有归属者的单一剧集识别与当前修订",
             request_model=OwnerSeriesLookup, response_model=OwnerSeriesHead, tags=("packages",))(service.get_series)
    register(op_id="admin_create_owner_drama", method="POST", path=BASE + "/create", access="admin",
             mcp_tool="admin_create_owner_drama", idempotency="client_id",
             summary="为指定既有普通用户新建剧或分集，不覆盖历史、不生成素材、同请求不重复执行",
             request_model=OwnerCreation, response_model=OwnerCreationReceipt, tags=("packages",))(service.create)