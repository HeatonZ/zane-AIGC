"""Provision and verify an external Python virtual environment for Zane AIGC Backend v2."""
from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parents[1]
REQUIRED_IMPORTS: tuple[str, ...] = (
    "fastapi",
    "uvicorn",
    "pydantic",
    "httpx",
    "psycopg",
    "psycopg_pool",
)


def validate_external_venv_dir(venv_dir: Path, source_root: Path = HERE) -> Path:
    """Resolve venv_dir and enforce that it resides strictly outside the source tree."""
    resolved = venv_dir.expanduser().resolve()
    src = source_root.resolve()
    if resolved == src or resolved.is_relative_to(src):
        raise ValueError(f"venv_dir must reside outside source root ({src}): {resolved}")
    return resolved


def venv_python_path(venv_dir: Path) -> Path:
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def verify_venv_imports(python_exe: Path) -> tuple[bool, str]:
    if not python_exe.is_file():
        return False, f"python executable not found: {python_exe}"
    code = f"import {', '.join(REQUIRED_IMPORTS)}; print('OK')"
    proc = subprocess.run(
        [str(python_exe), "-B", "-c", code],
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        return False, detail or f"import check exited with {proc.returncode}"
    return True, "OK"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create or verify an external Python venv for Zane backend v2.")
    parser.add_argument("--venv-dir", required=True, help="Target virtualenv path outside the repository")
    parser.add_argument("--python", default=sys.executable, help="Base Python interpreter for venv creation")
    parser.add_argument(
        "--requirements",
        default=str(HERE / "backend" / "requirements.txt"),
        help="Path to backend requirements.txt",
    )
    parser.add_argument("--verify-only", action="store_true", help="Only verify imports without creating/installing")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        venv_dir = validate_external_venv_dir(Path(args.venv_dir))
    except ValueError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2

    py_exe = venv_python_path(venv_dir)
    if not args.verify_only:
        req_path = Path(args.requirements).resolve()
        if not req_path.is_file():
            print(json.dumps({"ok": False, "error": f"requirements not found: {req_path}"}), file=sys.stderr)
            return 2
        if not py_exe.is_file():
            venv_dir.parent.mkdir(parents=True, exist_ok=True)
            create = subprocess.run(
                [args.python, "-B", "-m", "venv", str(venv_dir)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if create.returncode != 0:
                print(
                    json.dumps({"ok": False, "error": (create.stderr or create.stdout).strip()}),
                    file=sys.stderr,
                )
                return 1
        install = subprocess.run(
            [str(py_exe), "-B", "-m", "pip", "install", "--disable-pip-version-check", "-r", str(req_path)],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if install.returncode != 0:
            print(
                json.dumps({"ok": False, "error": (install.stderr or install.stdout).strip()}),
                file=sys.stderr,
            )
            return 1

    ok, detail = verify_venv_imports(py_exe)
    payload = {
        "ok": ok,
        "venvDir": str(venv_dir),
        "python": str(py_exe),
        "verifiedPackages": list(REQUIRED_IMPORTS) if ok else [],
        **({} if ok else {"error": detail}),
    }
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
