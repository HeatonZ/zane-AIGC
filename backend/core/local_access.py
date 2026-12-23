"""Open local/LAN access primitives for the private admin workbench.

The admin workbench has no user accounts or login flow. Access is gated solely
by network location: requests are accepted only from loopback, private
(RFC1918), or link-local addresses. All authorized local requests share one
fixed in-memory workbench principal.

This module deliberately does not reuse :func:`backend.core.security.is_public_ip`
— that helper is an outbound SSRF guard with the opposite semantics (it *requires*
a public address). Ingress and egress policy must stay independent.
"""
from __future__ import annotations

from ipaddress import ip_address, ip_network

from backend.core.security import Principal

# Explicit allowlist: loopback, RFC1918 private, IPv4 link-local, IPv6 loopback,
# link-local and unique-local. Deliberately NOT ``addr.is_private`` — Python's
# definition also covers documentation/benchmark/reserved ranges that are not
# "local or LAN" and must not be treated as trusted ingress.
_ALLOWED_INGRESS_NETWORKS = (
    ip_network("127.0.0.0/8"),
    ip_network("10.0.0.0/8"),
    ip_network("172.16.0.0/12"),
    ip_network("192.168.0.0/16"),
    ip_network("169.254.0.0/16"),
    ip_network("::1/128"),
    ip_network("fe80::/10"),
    ip_network("fc00::/7"),
)

# Fixed in-memory identity for every authorized request on the local/LAN admin
# workbench. No database user row is required.
LOCAL_OWNER_USER_ID = "local-owner"
LOCAL_OWNER_USERNAME = "local-owner"
LOCAL_OWNER_DISPLAY_NAME = "本机工作台"

# Public card-session endpoints are not used on the open local/LAN admin entry.
LOCAL_ONLY_BLOCKED_OP_IDS = frozenset(
    {
        "cdk_inspect",
        "cdk_login",
        "logout_session",
    }
)


def local_owner_principal() -> Principal:
    """Return the fixed in-memory principal used for the open local/LAN workbench."""
    return Principal(
        user_id=LOCAL_OWNER_USER_ID,
        username=LOCAL_OWNER_USERNAME,
        role="admin",
        enabled=True,
        auth_version=1,
        scene_ids=(),
        package_ids=(),
    )


def is_allowed_ingress_ip(ip_text: str | None) -> bool:
    """Return True when the request source is loopback or LAN (RFC1918/link-local/ULA).

    Unknown / non-parseable sources fail closed (denied). Zone suffixes such as
    ``fe80::1%eth0`` are stripped before parsing.
    """
    if not ip_text:
        return False
    try:
        addr = ip_address(ip_text.split("%", 1)[0])
    except ValueError:
        return False
    if addr.version == 6 and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in network for network in _ALLOWED_INGRESS_NETWORKS if addr.version == network.version)
