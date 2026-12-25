"""External runtime configuration and literal env-file loader for Zane backend v2."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parents[1]

START_CONFIG_KEY_MAP: dict[str, str] = {
    "bindAdminHost": "host",
    "adminPort": "port",
    "publicHost": "public_host",
    "publicPort": "public_port",
    "dataDir": "data_dir",
    "databaseDsn": "database_dsn",
    "packagesRoot": "packages_root",
    "assetsRoot": "assets_root",
    "bunExe": "bun_exe",
    "withFrontend": "with_frontend",
    "allowLanIngress": "allow_lan_ingress",
    "secureCookies": "secure_cookies",
    "autoMigrate": "auto_migrate",
    "envFile": "env_file",
    "hotUpdateEnabled": "hot_update_enabled",
    "admissionPauseOnly": "admission_pause_only",
    "admissionReleaseSwitch": "admission_release_switch",
    "updateRoot": "update_root",
    "controlPort": "control_port",
    "requireMainProvenance": "require_main_provenance",
    "deployMainSha": "deploy_main_sha",
    "autoUpdateEnabled": "auto_update_enabled",
    "autoUpdateIntervalSeconds": "auto_update_interval",
    "autoUpdateAllowRestart": "auto_update_allow_restart",
    "autoUpdateRemote": "auto_update_remote",
    "autoUpdateBranch": "auto_update_branch",
}

_BOOLEAN_KEYS = (
    "withFrontend",
    "allowLanIngress",
    "secureCookies",
    "autoMigrate",
    "hotUpdateEnabled",
    "admissionPauseOnly",
    "admissionReleaseSwitch",
    "requireMainProvenance",
    "autoUpdateEnabled",
    "autoUpdateAllowRestart",
)


def load_config_json(config_file: str, *, source_root: Path = HERE) -> dict[str, Any]:
    """Read an external UTF-8 (BOM-safe) JSON config object strictly outside ``source_root``."""
    cfg_path = Path(config_file).expanduser().resolve()
    src = source_root.resolve()
    if cfg_path == src or cfg_path.is_relative_to(src):
        raise ValueError("config_file must reside outside source root")
    if not cfg_path.is_file():
        raise ValueError("config_file not found")
    loaded = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
    if not isinstance(loaded, dict):
        raise ValueError("config_file must contain a JSON object")
    return loaded


def load_child_environment(
    env_file: str,
    inherited: dict[str, str],
    *,
    source_root: Path = HERE,
) -> dict[str, str]:
    """Read literal KEY=value settings; never execute or interpolate file contents."""
    environment = dict(inherited)
    if not env_file:
        return environment
    path = Path(env_file).expanduser().resolve()
    src = source_root.resolve()
    if path == src or path.is_relative_to(src):
        raise ValueError("env_file must reside outside source root")
    if not path.is_file() or path.stat().st_size > 64 * 1024:
        raise ValueError("env_file missing or too large")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key.isascii() or not key.replace("_", "a").isalnum() or key[0].isdigit():
            raise ValueError("env_file contains an invalid entry")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {chr(34), chr(39)}:
            value = value[1:-1]
        if "\0" in value:
            raise ValueError("env_file contains an invalid value")
        environment.setdefault(key, value)
    return environment


def validate_hotupdate_config_args(args: argparse.Namespace) -> None:
    """Validate hot-update and admission flags after config defaults and CLI overrides merge."""
    pause_only = getattr(args, "admission_pause_only", False)
    release_switch = getattr(args, "admission_release_switch", False)
    if type(pause_only) is not bool:
        raise ValueError("admissionPauseOnly must be a JSON boolean")
    if type(release_switch) is not bool:
        raise ValueError("admissionReleaseSwitch must be a JSON boolean")
    if pause_only and release_switch:
        raise ValueError("admissionPauseOnly and admissionReleaseSwitch are mutually exclusive")
    if (pause_only or release_switch) and not (args.hot_update_enabled and args.require_main_provenance):
        raise ValueError("admission control needs hot update with pinned main provenance")
    if args.hot_update_enabled and not str(getattr(args, "update_root", "") or "").strip():
        raise ValueError("hot update requires update_root")
    auto_enabled = getattr(args, "auto_update_enabled", False)
    auto_allow_restart = getattr(args, "auto_update_allow_restart", False)
    if type(auto_enabled) is not bool:
        raise ValueError("autoUpdateEnabled must be a JSON boolean")
    if type(auto_allow_restart) is not bool:
        raise ValueError("autoUpdateAllowRestart must be a JSON boolean")
    if auto_enabled and not args.hot_update_enabled:
        raise ValueError("autoUpdateEnabled requires hotUpdateEnabled")
    if auto_allow_restart and not auto_enabled:
        raise ValueError("autoUpdateAllowRestart requires autoUpdateEnabled")
    if auto_enabled:
        raw_interval = getattr(args, "auto_update_interval", 60.0)
        if raw_interval is None or type(raw_interval) is bool:
            raise ValueError("autoUpdateIntervalSeconds must be a number between 10 and 3600")
        try:
            interval = float(raw_interval)
        except (TypeError, ValueError) as exc:
            raise ValueError("autoUpdateIntervalSeconds must be a number between 10 and 3600") from exc
        if not 10.0 <= interval <= 3600.0:
            raise ValueError("autoUpdateIntervalSeconds must be between 10 and 3600")
        for label, attr in (("autoUpdateRemote", "auto_update_remote"), ("autoUpdateBranch", "auto_update_branch")):
            val = str(getattr(args, attr, "") or "").strip()
            if not val or val.startswith("-"):
                raise ValueError(f"{label} must be a non-empty git ref without leading '-'")


def apply_start_config_defaults(
    parser: argparse.ArgumentParser,
    argv: list[str] | None,
    *,
    source_root: Path = HERE,
) -> argparse.Namespace:
    """Apply external JSON config defaults before parsing CLI overrides for ``scripts/start.py``."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config-file", default="")
    known, _ = pre.parse_known_args(argv)
    if known.config_file.strip():
        loaded = load_config_json(known.config_file.strip(), source_root=source_root)
        for key in _BOOLEAN_KEYS:
            if key in loaded and loaded[key] is not None and type(loaded[key]) is not bool:
                raise ValueError(f"{key} must be a JSON boolean")
        defaults: dict[str, Any] = {
            dest: loaded[key]
            for key, dest in START_CONFIG_KEY_MAP.items()
            if key in loaded and loaded[key] is not None
        }
        # Providing --config-file implies a managed production start unless overridden.
        defaults.setdefault("backend_v2_preview", True)
        defaults.setdefault("production", True)
        parser.set_defaults(**defaults)
    args = parser.parse_args(argv)
    if getattr(args, "update_root", None) is not None and isinstance(args.update_root, str):
        raw_root = args.update_root.strip()
        args.update_root = Path(raw_root) if raw_root else None
    if not getattr(args, "env_file", ""):
        args.env_file = ""
    return args
