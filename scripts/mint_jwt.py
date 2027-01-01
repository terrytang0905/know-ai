#!/usr/bin/env python3
"""Local CLI HS256 JWT minter for Know AI staging/ops verification (pure Python stdlib).

Reads JWT_SECRET from environment (never hardcodes secrets) and prints a signed Bearer JWT
suitable for pasting into the Know AI Console or passing via Authorization headers when
ENABLE_DEV_AUTH_TOKEN=false.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
from typing import Any

PERSONA_PRESETS: dict[str, dict[str, Any]] = {
    "admin": {
        "sub": "admin@acme-corp",
        "tenant_id": "acme-corp",
        "acl_scopes": [
            "engineering",
            "exec-confidential",
            "hr-compensation",
            "legal-restricted",
            "public",
            "security",
            "support",
        ],
        "roles": ["admin", "sync", "reader"],
    },
    "executive": {
        "sub": "executive@acme-corp",
        "tenant_id": "acme-corp",
        "acl_scopes": [
            "engineering",
            "exec-confidential",
            "legal-restricted",
            "public",
            "security",
            "support",
        ],
        "roles": ["reader"],
    },
    "security": {
        "sub": "security@acme-corp",
        "tenant_id": "acme-corp",
        "acl_scopes": ["engineering", "public", "security"],
        "roles": ["reader"],
    },
    "engineering": {
        "sub": "engineering@acme-corp",
        "tenant_id": "acme-corp",
        "acl_scopes": ["engineering", "public"],
        "roles": ["reader"],
    },
    "support": {
        "sub": "support@acme-corp",
        "tenant_id": "acme-corp",
        "acl_scopes": ["public", "support"],
        "roles": ["reader"],
    },
    "other-tenant": {
        "sub": "user@other-tenant",
        "tenant_id": "globex-inc",
        "acl_scopes": ["engineering", "public"],
        "roles": ["reader"],
    },
}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def sign_hs256(claims: dict[str, Any], secret: str) -> str:
    header_seg = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload_seg = _b64url(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{header_seg}.{payload_seg}".encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_seg}.{payload_seg}.{_b64url(sig)}"


def _split_csv(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [item.strip() for item in raw.split(",") if item.strip() and item.strip() != "*"]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Mint an HS256 JWT for Know AI using JWT_SECRET from the environment."
    )
    parser.add_argument(
        "--persona",
        choices=sorted(PERSONA_PRESETS.keys()),
        default="admin",
        help="Predefined persona preset (default: admin)",
    )
    parser.add_argument("--sub", help="Override subject claim (sub)")
    parser.add_argument("--tenant", dest="tenant_id", help="Override tenant_id claim")
    parser.add_argument("--roles", help="Comma-separated roles override (e.g. admin,sync,reader)")
    parser.add_argument("--scopes", help="Comma-separated acl_scopes override (wildcard '*' is stripped)")
    parser.add_argument("--issuer", default=os.environ.get("JWT_ISSUER", "know-ai"), help="JWT issuer (iss)")
    parser.add_argument("--ttl", type=int, default=3600, help="Token lifetime in seconds (default: 3600)")
    parser.add_argument(
        "--nbf-offset",
        type=int,
        default=None,
        help="Optional nbf offset in seconds relative to now (omitted by default to avoid host/VM clock skew)",
    )
    parser.add_argument(
        "--secret-env",
        default="JWT_SECRET",
        help="Environment variable holding the HS256 signing secret (default: JWT_SECRET)",
    )
    parser.add_argument("--json", action="store_true", help="Output JSON containing token and claims")
    args = parser.parse_args()

    secret = os.environ.get(args.secret_env, "")
    if not secret.strip():
        print(
            f"error: environment variable {args.secret_env} is not set or empty",
            file=sys.stderr,
        )
        return 1
    if len(secret) < 32:
        print(
            f"error: {args.secret_env} must be at least 32 bytes (got {len(secret)})",
            file=sys.stderr,
        )
        return 1

    preset = PERSONA_PRESETS[args.persona]
    now = int(time.time())
    ttl = max(60, int(args.ttl))
    claims: dict[str, Any] = {
        "sub": (args.sub or preset["sub"]).strip(),
        "iss": (args.issuer or "know-ai").strip(),
        "iat": now,
        "exp": now + ttl,
        "tenant_id": (args.tenant_id or preset["tenant_id"]).strip(),
        "acl_scopes": _split_csv(args.scopes) if args.scopes is not None else list(preset["acl_scopes"]),
        "roles": _split_csv(args.roles) if args.roles is not None else list(preset["roles"]),
    }
    if args.nbf_offset is not None:
        claims["nbf"] = now + int(args.nbf_offset)

    token = sign_hs256(claims, secret)
    if args.json:
        print(json.dumps({"token": token, "token_type": "Bearer", "claims": claims}, ensure_ascii=False))
    else:
        print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
