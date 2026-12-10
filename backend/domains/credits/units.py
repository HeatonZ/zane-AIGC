"""Integer 'li' (1/100 point) arithmetic and Crockford Base32 redeem code helpers."""
from __future__ import annotations

import hashlib
import math
import re
import secrets

CREDIT_UNITS_PER_POINT = 100
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LENGTH = 20
_WS_HYPHEN_RE = re.compile(r"[\s-]+")


def to_units(points: int | float) -> int:
    """Convert points (up to 2 decimal places) to integer 'li' units."""
    if isinstance(points, bool) or not isinstance(points, (int, float)) or not math.isfinite(points):
        raise ValueError("积分金额必须是有限数字")
    return round(points * CREDIT_UNITS_PER_POINT)


def from_units(units: int) -> float:
    """Convert integer 'li' units back to points with at most 2 decimals."""
    if isinstance(units, bool) or not isinstance(units, int):
        raise ValueError("内部厘单位必须是整数")
    return units / CREDIT_UNITS_PER_POINT


def normalize_points(points: int | float) -> float:
    return from_units(to_units(points))


def has_at_most_two_decimals(points: int | float) -> bool:
    if isinstance(points, bool) or not isinstance(points, (int, float)) or not math.isfinite(points):
        return False
    scaled = points * CREDIT_UNITS_PER_POINT
    return abs(scaled - round(scaled)) <= 1e-6


def format_points(points: int | float) -> str:
    rendered = f"{normalize_points(points):.2f}"
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered


def normalize_redeem_code(code: str) -> str:
    return _WS_HYPHEN_RE.sub("", code).upper()


def hash_redeem_code(code: str) -> str:
    return hashlib.sha256(normalize_redeem_code(code).encode("utf-8")).hexdigest()


def generate_redeem_code() -> str:
    raw = "".join(CODE_ALPHABET[b % len(CODE_ALPHABET)] for b in secrets.token_bytes(CODE_LENGTH))
    return "-".join(raw[i : i + 5] for i in range(0, CODE_LENGTH, 5))
