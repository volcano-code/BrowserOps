"""Security configuration and permissions shared by HTTP and worker entry points."""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from urllib.parse import urlsplit

SESSION_TTL_SECONDS = 8 * 60 * 60
SESSION_IDLE_SECONDS = 30 * 60

PERMISSIONS = MappingProxyType(
    {
        "viewer": frozenset({"read"}),
        "operator": frozenset(
            {
                "read",
                "agent.submit",
                "agent.cancel",
                "proposal.create",
                "operation.execute",
                "evidence.read",
            }
        ),
        "approver": frozenset({"read", "approval.decide", "evidence.read"}),
        "admin": frozenset(
            {
                "read",
                "agent.submit",
                "agent.cancel",
                "proposal.create",
                "approval.decide",
                "operation.execute",
                "members.manage",
                "audit.read",
                "evidence.read",
                "evidence.manage",
            }
        ),
    }
)


def allows(role: str | None, permission: str) -> bool:
    return permission in PERMISSIONS.get(role or "", frozenset())


def normalize_public_origin(value: str, *, allow_insecure_http: bool = False) -> str:
    if not isinstance(value, str) or any(ord(character) < 33 for character in value):
        raise ValueError("public origin must be an HTTP(S) origin")
    if "\\" in value:
        raise ValueError("public origin must not contain a backslash")
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("public origin must contain only a scheme, host, and optional port")
    host = parsed.hostname.lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("public origin has an invalid port") from exc
    if port == 0:
        raise ValueError("public origin has an invalid port")
    if parsed.scheme == "http":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host == "localhost"
        if not allow_insecure_http or not loopback:
            raise ValueError("HTTP requires explicit development opt-in and a loopback origin")
    authority = f"[{host}]" if ":" in host else host
    default_port = 443 if parsed.scheme == "https" else 80
    if port is not None and port != default_port:
        authority += f":{port}"
    return f"{parsed.scheme}://{authority}"


@dataclass(frozen=True)
class SecurityConfig:
    mode: Literal["secure", "demo"] = "secure"
    data_dir: Path = Path(".data/browserops")
    public_origin: str = "https://localhost:3100"
    allow_insecure_http: bool = False

    def __post_init__(self) -> None:
        if self.mode not in {"secure", "demo"}:
            raise ValueError("BROWSEROPS_AUTH_MODE must be secure or demo")
        if type(self.allow_insecure_http) is not bool:
            raise ValueError("allow_insecure_http must be a boolean")
        object.__setattr__(self, "data_dir", Path(self.data_dir).expanduser().resolve())
        object.__setattr__(
            self,
            "public_origin",
            normalize_public_origin(
                self.public_origin,
                allow_insecure_http=self.allow_insecure_http,
            ),
        )

    @classmethod
    def from_env(cls) -> SecurityConfig:
        mode = os.getenv("BROWSEROPS_AUTH_MODE", "secure")
        if mode not in {"secure", "demo"}:
            raise ValueError("BROWSEROPS_AUTH_MODE must be secure or demo")
        return cls(
            mode="demo" if mode == "demo" else "secure",
            data_dir=Path(os.getenv("BROWSEROPS_DATA_DIR", ".data/browserops")),
            public_origin=os.getenv("BROWSEROPS_PUBLIC_ORIGIN", "https://localhost:3100"),
            allow_insecure_http=os.getenv("BROWSEROPS_ALLOW_INSECURE_HTTP") == "1",
        )

    @property
    def identity_path(self) -> Path:
        return self.data_dir / "identity.sqlite3"

    @property
    def secure_cookies(self) -> bool:
        return self.public_origin.startswith("https://")

    @property
    def cookie_secure(self) -> bool:
        return self.secure_cookies

    @property
    def cookie_name(self) -> str:
        return "__Host-browserops-session" if self.secure_cookies else "browserops-dev-session"
