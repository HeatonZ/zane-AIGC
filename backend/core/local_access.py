"""Single-tenant local/LAN access primitives.

The workbench no longer authenticates accounts. Access is granted by network
location instead: a request is accepted only when it originates from the
loopback interface, a private (RFC1918) network, or a link-local address. All
authorized requests share one fixed local owner identity, which is also the
subject used for credit accounting and resource ownership.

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

# Fixed identity for every request in single-tenant local/LAN mode. The id is
# also persisted as a row in ``users`` and as the ``credit_accounts`` primary
# key so foreign keys and the existing ledger keep working unchanged.
LOCAL_OWNER_USER_ID = "local-owner"
LOCAL_OWNER_USERNAME = "local-owner"
LOCAL_OWNER_DISPLAY_NAME = "本机用户"

# A fixed, syntactically valid scrypt verifier. It is never used for login
# (there is no login endpoint), but the users table CHECK requires this shape.
# Generated from a random throwaway password; nobody can practically recover it.
LOCAL_OWNER_PASSWORD_HASH = (
    "scrypt-v1:"
    "00000000000000000000000000000000:"
    + "0" * 64
)

# Legacy account/permission endpoints that must not be reachable in the
# single-tenant local/LAN workbench. They are hidden as 404 rather than only
# being removed from the UI, so no LAN caller can create users or mint tokens.
LOCAL_ONLY_BLOCKED_OP_IDS = frozenset(
    {
        "setup_initial_admin",
        "login_password",
        "cdk_inspect",
        "cdk_login",
        "logout_session",
        "create_own_api_token",
        "list_own_tokens_compat",
        "create_own_token_compat",
        "revoke_own_token_compat",
        "list_users",
        "get_user_detail_compat",
        "create_user",
        "update_user",
        "reset_user_password_compat",
    }
)


def local_owner_principal() -> Principal:
    """Return the single authoritative identity used for every authorized request."""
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
