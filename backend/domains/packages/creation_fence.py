"""Staged, create-only store for the existing owner's short-drama package."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass, field
import json
from typing import Any

from backend.core.errors import ApiError
from backend.core.security import Principal
from .creation_authorization import CreationAuthorization
from .repo import PackageRepository, StoredPackageRun

INDEX = "episode-state"
_CREATE_ACTIONS = frozenset({"create_series", "create_episode"})
_LIMIT = 4 * 1024 * 1024
_MEDIA = ("character_assets", "scene_assets", "prop_assets", "voice_reference_audio",
          "character_masters", "generated_assets")
_SERIES_FIELDS = ("series", "series_bible", "format_preset", "format_overrides", "genre", "style",
                  "style_lock", "director_style", "director_treatment", "custom_prompt", "prompt_mode",
                  "payoff_styles", "ratio", "mp", "symbolic_prop_mode", "updatedAt", "createdAt")


def _conflict() -> ApiError:
    return ApiError(409, "EPISODE_REVISION_CHANGED", "新建档案或目录已变更，请核对原请求")


def _checked_obj(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _conflict()
    return value


def _bounded(value: dict[str, Any]) -> None:
    if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > _LIMIT:
        raise ApiError(400, "PACKAGE_STORE_TOO_LARGE", "档案超过存储上限，不修改既有目录")


def _index(raw: dict[str, Any] | None) -> dict[str, Any]:
    result = deepcopy(raw) if raw is not None else {"schemaVersion": 3}
    for key, default in (("series", {}), ("episodes", {}), ("seriesList", [])):
        if key not in result:
            result[key] = default
        elif not isinstance(result[key], type(default)):
            raise _conflict()
    return result


@dataclass(slots=True)
class CreationFence:
    is_creation_fence = True
    owner_id: str
    action: str
    series: str
    episode_no: str | None
    shard: str
    series_shard: str
    index_revision: int
    index_value: dict[str, Any] | None
    series_revision: int
    series_value: dict[str, Any] | None
    reauthorize: Callable[[], Awaitable[Principal]]
    # Run only the two native creation actions. No child, asset, export or existing KV write.
    revision: int = 0
    commit_uncertain: bool = False
    package_id: str = ""
    _staged: dict[str, tuple[int, dict[str, Any]]] = field(default_factory=dict)

    @property
    def episode_key(self) -> str | None:
        return None if self.episode_no is None else f"{self.series} #{self.episode_no}"

    def authorization_descriptor(self) -> CreationAuthorization:
        if self.action not in _CREATE_ACTIONS:
            raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "免费新建操作必须明确限定归属及动作")
        if not self.package_id:
            raise ValueError("CreationFence requires a non-empty package_id")
        prefix = self.owner_id + "/"
        return CreationAuthorization(
            package_id=self.package_id,
            owner_id=self.owner_id,
            action=self.action,
            target_key=prefix + self.shard,
            index_key=prefix + INDEX,
            index_revision=self.index_revision,
            guard_key=prefix + self.series_shard if self.episode_key is not None else None,
            guard_revision=self.series_revision if self.episode_key is not None else None,
            provenance_field="createdByOperatorRun",
            free=True,
        )

    def _base(self, key: str) -> tuple[int, dict[str, Any] | None]:
        if key == self.shard:
            return 0, None  # true absence was checked by the gateway and is fenced again at commit
        if key == self.series_shard and self.episode_key is not None:
            series = _checked_obj(self.series_value)
            # Only inherit descriptive settings; never copy unverified legacy media locators.
            return self.series_revision, {k: deepcopy(series[k]) for k in _SERIES_FIELDS if k in series}
        if key == INDEX:
            if self.index_value is None:
                return self.index_revision, None
            old = _index(self.index_value)
            return self.index_revision, {
                "schemaVersion": old.get("schemaVersion", 3),
                "seriesList": [self.series] if self.episode_key is not None else [],
                "series": {self.series: {"series": self.series}} if self.episode_key is not None else {},
                "episodes": {},
            }
        raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "新建操作不得读取其他档案")

    async def get(self, key: str) -> dict[str, Any] | None:
        await self.reauthorize()
        revision, value = self._staged.get(key) or self._base(key)
        return {"revision": revision, "value": deepcopy(value)} if value is not None else None

    async def set(self, key: str, value: Any, opts: dict[str, Any]) -> dict[str, int]:
        await self.reauthorize()
        previous, old = self._staged.get(key) or self._base(key)
        if type(opts.get("expectedRevision")) is not int or opts["expectedRevision"] != previous:
            raise _conflict()
        value = _checked_obj(value)
        _bounded(value)
        if key == self.series_shard and self.episode_key is not None:
            # createEpisode calls updateDoc on its series even when merely reading defaults.
            # Permit only that in-memory timestamp update; never persist it.
            unchanged = _checked_obj(old)
            if ({k: v for k, v in value.items() if k != "updatedAt"} !=
                    {k: v for k, v in unchanged.items() if k != "updatedAt"}):
                raise ApiError(403, "EPISODE_SCOPE_REQUIRED", "建集不能修改全剧设定")
        self._staged[key] = (previous + 1, deepcopy(value))
        return {"revision": previous + 1}

    async def commit(self, repo: PackageRepository, run_id: str, inputs: dict[str, Any], result: Any,
                     completion: dict[str, Any]) -> StoredPackageRun:
        if not self.package_id:
            raise ValueError("CreationFence requires a non-empty package_id")
        await self.reauthorize()
        descriptor = self.authorization_descriptor()
        if self.shard not in self._staged or INDEX not in self._staged:
            raise ApiError(409, "EPISODE_OUTCOME_UNCONFIRMED", "未确认新建账本和目录")
        output = _checked_obj(result)
        if output.get("action") != self.action and _checked_obj(output.get("outputs")).get("action") != self.action:
            raise _conflict()
        _, candidate = self._staged[self.shard]
        target = deepcopy(candidate)
        if target.get("series") != self.series or target.get("deleted") or any(target.get(k) for k in _MEDIA):
            raise _conflict()
        _, projected = self._staged[INDEX]
        index = _index(self.index_value)
        if self.episode_key is None:
            if target.get("series_bible") != inputs.get("series_bible") or not target.get("series_bible"):
                raise _conflict()
            if self.series in index["series"] or self.series in index["seriesList"]:
                raise _conflict()
            entry = _checked_obj(_checked_obj(projected.get("series")).get(self.series))
            if entry.get("series") != self.series or any(entry.get(k) for k in _MEDIA):
                raise _conflict()
            index["series"][self.series] = deepcopy(entry)
            index["seriesList"].append(self.series)
        else:
            if (target.get("key") != self.episode_key or target.get("episode_no") != self.episode_no
                    or target.get("segments") != {} or target.get("mergedFile")
                    or target.get("script", "") != inputs.get("script", "")
                    or target.get("idea", "") != inputs.get("idea", "")):
                raise _conflict()
            if self.episode_key in index["episodes"] or self.series not in index["series"]:
                raise _conflict()
            entry = _checked_obj(_checked_obj(projected.get("episodes")).get(self.episode_key))
            if (entry.get("key"), entry.get("series"), entry.get("episode_no")) != (
                self.episode_key, self.series, self.episode_no,
            ) or entry.get("segments") or any(entry.get(k) for k in _MEDIA):
                raise _conflict()
            index["episodes"][self.episode_key] = deepcopy(entry)
        target[descriptor.provenance_field] = run_id
        _bounded(target)
        _bounded(index)
        # Recheck initial absence, catalog revision and the authoritative series revision in a
        # single transaction. Existing pointers and sibling projections are never written back.
        await self.reauthorize()
        self.commit_uncertain = True
        try:
            return await repo.create_private_ledger(
                descriptor.package_id, owner_id=descriptor.owner_id, run_id=run_id,
                completion={**completion, "creationCommitted": {"targetKey": descriptor.target_key, "runId": run_id}},
                target_key=descriptor.target_key, target_value=target,
                index_key=descriptor.index_key, index_revision=descriptor.index_revision, index_value=index,
                guard_key=descriptor.guard_key, guard_revision=descriptor.guard_revision,
            )
        except ApiError:
            self.commit_uncertain = False  # only definite repository precondition/transaction rejection
            raise
        except Exception as exc:
            raise ApiError(409, "EPISODE_OUTCOME_UNCONFIRMED",
                           "新建提交回执未知；只核对原请求及目标，禁止重发") from exc
