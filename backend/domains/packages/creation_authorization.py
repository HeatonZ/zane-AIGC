"""Trusted create-only authorization descriptor fixed on a package run at admission."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

SNAPSHOT_KEY = "creationAuthorization"
_PROVENANCE_FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_FIELDS = frozenset({
    "version", "packageId", "ownerId", "action", "targetKey", "indexKey",
    "indexRevision", "guardKey", "guardRevision", "provenanceField", "free",
})


class CreationAuthorizationError(ValueError):
    """The stored descriptor is missing, malformed, or not scoped to its owner."""


@dataclass(frozen=True, slots=True)
class CreationAuthorization:
    package_id: str
    owner_id: str
    action: str
    target_key: str
    index_key: str
    index_revision: int
    guard_key: str | None
    guard_revision: int | None
    provenance_field: str
    free: bool
    version: int = 1

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != 1:
            raise CreationAuthorizationError("unsupported creation authorization version")
        for name, value in (
            ("package_id", self.package_id), ("owner_id", self.owner_id),
            ("action", self.action), ("target_key", self.target_key),
            ("index_key", self.index_key), ("provenance_field", self.provenance_field),
        ):
            if not isinstance(value, str) or not value:
                raise CreationAuthorizationError(f"invalid {name}")
        prefix = self.owner_id + "/"
        if not self.target_key.startswith(prefix) or not self.index_key.startswith(prefix):
            raise CreationAuthorizationError("unscoped creation keys")
        if self.target_key == self.index_key:
            raise CreationAuthorizationError("duplicate creation keys")
        if type(self.index_revision) is not int or self.index_revision < 0:
            raise CreationAuthorizationError("invalid index revision")
        if (self.guard_key is None) != (self.guard_revision is None):
            raise CreationAuthorizationError("incomplete guard")
        if self.guard_key is not None and (
            not isinstance(self.guard_key, str) or not self.guard_key.startswith(prefix)
            or self.guard_key in (self.target_key, self.index_key)
            or type(self.guard_revision) is not int or self.guard_revision < 1
        ):
            raise CreationAuthorizationError("invalid guard")
        if type(self.free) is not bool:
            raise CreationAuthorizationError("invalid free flag")
        if not _PROVENANCE_FIELD.fullmatch(self.provenance_field):
            raise CreationAuthorizationError("invalid provenance field")

    def to_snapshot(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "packageId": self.package_id,
            "ownerId": self.owner_id,
            "action": self.action,
            "targetKey": self.target_key,
            "indexKey": self.index_key,
            "indexRevision": self.index_revision,
            "guardKey": self.guard_key,
            "guardRevision": self.guard_revision,
            "provenanceField": self.provenance_field,
            "free": self.free,
        }

    @classmethod
    def from_snapshot(cls, value: Any) -> "CreationAuthorization":
        if not isinstance(value, dict) or set(value) != _FIELDS:
            raise CreationAuthorizationError("missing or malformed descriptor")
        return cls(
            package_id=value["packageId"],
            owner_id=value["ownerId"],
            action=value["action"],
            target_key=value["targetKey"],
            index_key=value["indexKey"],
            index_revision=value["indexRevision"],
            guard_key=value["guardKey"],
            guard_revision=value["guardRevision"],
            provenance_field=value["provenanceField"],
            free=value["free"],
            version=value["version"],
        )
