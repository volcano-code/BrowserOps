"""Immutable application-specific read policies for the controlled browser.

Only audited read endpoints belong in a policy. HTTP GET alone does not establish
read-only behavior for an arbitrary application. This is not a network sandbox.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlsplit


class NavigationBlocked(PermissionError):
    """Raised when a browser operation violates the configured read policy."""


def normalize_origin(url: str) -> str:
    """Return an unambiguous HTTP(S) origin, rejecting credentials and URL tricks."""
    if not url or any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise ValueError("origin must not contain whitespace, controls, or backslashes")
    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("origin must be an absolute HTTP(S) URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("credentials are not permitted in origins")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise ValueError("origin must not contain a path, query, or fragment")
    host = parsed.hostname.lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host):
            raise ValueError("origin hostname must be a canonical ASCII host") from None
        if ".." in host:
            raise ValueError("origin hostname contains an empty label") from None
    else:
        host = f"[{address.compressed}]" if address.version == 6 else address.compressed
    port = parsed.port  # Reject malformed and out-of-range ports.
    if port == 0 or parsed.netloc.endswith(":"):
        raise ValueError("origin port must be between 1 and 65535")
    default_port = 443 if parsed.scheme == "https" else 80
    suffix = f":{port}" if port is not None and port != default_port else ""
    return f"{parsed.scheme}://{host}{suffix}"


def url_origin(url: str) -> str:
    if not url or any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url:
        raise ValueError("URL contains whitespace, controls, or backslashes")
    parsed = urlsplit(url)
    if parsed.fragment:
        raise ValueError("URL fragments are not permitted")
    return normalize_origin(f"{parsed.scheme}://{parsed.netloc}")


@dataclass(frozen=True)
class QueryParameter:
    name: str
    values: frozenset[str] = frozenset()
    integer_range: tuple[int, int] | None = None
    pattern: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", frozenset(self.values))
        if self.integer_range is not None:
            object.__setattr__(self, "integer_range", tuple(self.integer_range))
        if self.pattern is not None:
            re.compile(self.pattern)

    def accepts(self, value: str) -> bool:
        if value in self.values:
            return True
        if self.integer_range is not None and re.fullmatch(r"0|[1-9][0-9]{0,2}", value):
            minimum, maximum = self.integer_range
            return minimum <= int(value) <= maximum
        return self.pattern is not None and re.fullmatch(self.pattern, value) is not None


@dataclass(frozen=True)
class ReadEndpoint:
    """A trusted full path pattern and its permitted optional query parameters."""

    path_pattern: str
    query_parameters: tuple[QueryParameter, ...] = ()

    def __post_init__(self) -> None:
        re.compile(self.path_pattern)
        object.__setattr__(self, "query_parameters", tuple(self.query_parameters))
        names = [item.name for item in self.query_parameters]
        if len(names) != len(set(names)):
            raise ValueError("endpoint query parameter names must be unique")

    def accepts(self, path: str, parameters: list[tuple[str, str]]) -> bool:
        if re.fullmatch(self.path_pattern, path) is None:
            return False
        allowed = {item.name: item for item in self.query_parameters}
        return all(name in allowed and allowed[name].accepts(value) for name, value in parameters)


@dataclass(frozen=True)
class FilterControl:
    page_path: str
    selector: str
    values: frozenset[str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "values", frozenset(self.values))


@dataclass(frozen=True)
class ReadOnlyBrowserPolicy:
    endpoints: tuple[ReadEndpoint, ...]
    read_selectors: frozenset[str] = frozenset({"body"})
    filter_controls: tuple[FilterControl, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "endpoints", tuple(self.endpoints))
        object.__setattr__(self, "read_selectors", frozenset(self.read_selectors))
        object.__setattr__(self, "filter_controls", tuple(self.filter_controls))

    def assert_request(self, url: str, method: str = "GET") -> None:
        if method not in {"GET", "HEAD"}:
            raise NavigationBlocked(f"HTTP method {method!r} is not permitted")
        url_origin(url)
        parsed = urlsplit(url)
        path = parsed.path or "/"
        if "%" in path or any(part in {".", ".."} for part in path.split("/")):
            raise NavigationBlocked("encoded or non-canonical URL paths are not permitted")
        try:
            parameters = parse_qsl(
                parsed.query,
                keep_blank_values=True,
                strict_parsing=True,
                errors="strict",
                max_num_fields=8,
            )
        except (ValueError, UnicodeError) as exc:
            raise NavigationBlocked("invalid URL query") from exc
        if len({name for name, _ in parameters}) != len(parameters):
            raise NavigationBlocked("duplicate query parameters are not permitted")
        if not any(endpoint.accepts(path, parameters) for endpoint in self.endpoints):
            raise NavigationBlocked("path or query is not permitted by the read-only policy")

    def assert_read_selector(self, selector: str) -> None:
        if selector not in self.read_selectors:
            raise NavigationBlocked("text selector is not permitted by the read-only policy")

    def assert_filter(self, url: str, selector: str, value: str) -> None:
        self.assert_request(url)
        path = urlsplit(url).path or "/"
        if not any(
            item.page_path == path and item.selector == selector and value in item.values
            for item in self.filter_controls
        ):
            raise NavigationBlocked("filter selector or value is not permitted on this page")


DEMO_READ_ONLY_POLICY = ReadOnlyBrowserPolicy(
    endpoints=(
        ReadEndpoint(r"/"),
        ReadEndpoint(r"/static/(?:app\.js|styles\.css)"),
        ReadEndpoint(r"/(?:api/summary|api/health|health|followups)"),
        ReadEndpoint(
            r"/crm/customers",
            (
                QueryParameter("priority", frozenset({"low", "medium", "high"})),
                QueryParameter("inactive_days", integer_range=(0, 365)),
            ),
        ),
        ReadEndpoint(r"/crm/customers/CUST-[0-9]{4}"),
        ReadEndpoint(
            r"/tickets",
            (
                QueryParameter("status", frozenset({"open", "closed"})),
                QueryParameter("customer_id", pattern=r"CUST-[0-9]{4}"),
            ),
        ),
        ReadEndpoint(
            r"/approvals",
            (QueryParameter("status", frozenset({"pending", "approved", "rejected"})),),
        ),
    ),
    read_selectors=frozenset({"body", "#overview-customer-rows"}),
    filter_controls=(
        FilterControl("/", "#overview-priority", frozenset({"", "high", "medium", "low"})),
        FilterControl("/", "#overview-inactive", frozenset({"", "7", "14", "30"})),
    ),
)
