"""Read one media file under an operator-selected drop directory, never a URL."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import re
import stat

from backend.core.windows_files import open_pinned_windows_file as _windows_file

# The drop directory is for finished media only. Do not turn the tool into a
# general file reader, even if the operator placed unrelated files beside it.
_MEDIA = {
    "image": {"png", "jpg", "jpeg", "webp", "gif", "bmp", "avif"},
    "video": {"mp4", "mov", "webm", "mkv", "m4v"},
    "audio": {"mp3", "wav", "flac", "m4a", "ogg", "opus", "aac"},
}
_DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³]", re.I)


def _check_parts(parts, *, supplied):
    if not parts or len(parts) > 64:
        raise ValueError
    for p in parts:
        if (not p or p != p.strip() or p.endswith(".") or (supplied and p.startswith("."))
                or any(ord(c) < 32 or c in '\\/:*?"<>|' for c in p)
                or _DEVICE.fullmatch(p.split(".")[0].strip())):
            raise ValueError


def drop_root(value: str) -> Path:
    root = Path(value)
    if (not root.is_absolute() or value.startswith(("//", "\\\\")) or root == root.parent
            or (os.name == "nt" and not re.fullmatch(r"[a-zA-Z]:", root.drive))):
        raise ValueError
    _check_parts(root.parts[1:], supplied=False)
    return root


def _relative(root: Path, value: str) -> tuple[str, ...]:
    if (value.startswith(("//", "\\\\")) or "%" in value or value.endswith(("/", "\\"))
            or any(p in (".", "..") for p in re.split(r"[/\\]", value))):
        raise ValueError
    path = Path(value)
    if path.is_absolute():
        path = path.relative_to(root)
    elif path.anchor:
        raise ValueError
    _check_parts(path.parts, supplied=True)
    if len(path.name) > 120 or "~" in value:
        raise ValueError
    return path.parts


def _posix_file(root, parts, stack):
    # Traverse from the volume root; never resolve and then reopen by pathname.
    directory = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    parent = os.open(root.anchor, directory)
    stack.callback(os.close, parent)
    for component in (*root.parts[1:], *parts[:-1]):
        parent = os.open(component, directory, dir_fd=parent)
        stack.callback(os.close, parent)
    fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    return os.fdopen(fd, "rb", buffering=0)


def _media_header(ext, head):
    # A coarse type check, not a decoder. A renamed credential file is not media.
    if ext in ("mp4", "mov", "m4a", "m4v", "avif"):
        return head[4:8] == b"ftyp"
    if ext in ("webp", "wav"):
        return head.startswith(b"RIFF") and head[8:12] == (b"WAVE" if ext == "wav" else b"WEBP")
    if ext in ("mp3", "aac"):
        return head.startswith(b"ID3") or (len(head) > 1 and head[0] == 255 and head[1] & 224 == 224)
    headers = {"png": b"\x89PNG\r\n\x1a\n", "gif": (b"GIF87a", b"GIF89a"), "bmp": b"BM",
               "jpg": b"\xff\xd8\xff", "jpeg": b"\xff\xd8\xff", "ogg": b"OggS", "opus": b"OggS",
               "flac": b"fLaC", "mkv": b"\x1aE\xdf\xa3", "webm": b"\x1aE\xdf\xa3"}
    return head.startswith(headers[ext])


def check_unchanged(file, original, *, recheck_header=None):
    now = os.fstat(file.fileno())
    if (now.st_size != original.st_size or now.st_mtime_ns != original.st_mtime_ns
            or now.st_ctime_ns != original.st_ctime_ns or now.st_nlink != 1):
        raise ValueError
    if recheck_header:
        if not _media_header(Path(recheck_header).suffix[1:].lower(), file.read(16)):
            raise ValueError
        file.seek(0)


@contextmanager
def open_media(root: Path, file_path: str, max_bytes: int):
    parts = _relative(root, file_path)
    ext = Path(parts[-1]).suffix[1:].lower()
    kind = next((key for key, values in _MEDIA.items() if ext in values), None)
    if not kind:
        raise ValueError
    with ExitStack() as stack:
        opener = _windows_file if os.name == "nt" else _posix_file
        file = stack.enter_context(opener(root, parts, stack))
        info = os.fstat(file.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
            raise ValueError
        if info.st_size > max_bytes:
            raise OverflowError
        check_unchanged(file, info, recheck_header=parts[-1])
        yield file, info, parts[-1], kind
