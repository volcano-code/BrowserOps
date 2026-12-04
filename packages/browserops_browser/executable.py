"""Select the installed Playwright binary without guessing cache paths.

The custom isolation launcher must choose its target explicitly. Playwright's
public Chromium executable_path is the regular browser, whereas its default
headless launch uses chromium-headless-shell. The locked Playwright registry is
the source of truth for that binary's revision, platform and cache configuration.
Its internal adapter is deliberately small and fails closed when incompatible.
"""

from __future__ import annotations

import json
import os
import selectors
import subprocess
import time
from pathlib import Path

from .sandbox import BrowserIsolationUnavailable

_OUTPUT_LIMIT = 8192
_QUERY_TIMEOUT_SECONDS = 5.0
_REGISTRY_SCRIPT = r"""
try {
  const bundle = require(process.argv[1]);
  const executable = bundle.registry.registry.findExecutable('chromium-headless-shell');
  if (!executable || executable.name !== 'chromium-headless-shell' ||
      executable.browserName !== 'chromium' || typeof executable.executablePath !== 'function')
    process.exit(20);
  const path = executable.executablePath();
  if (typeof path !== 'string' || !path || Buffer.byteLength(path, 'utf8') > 4096)
    process.exit(21);
  process.stdout.write(JSON.stringify({
    schema_version: 1, name: executable.name, browserName: executable.browserName, path
  }));
} catch (_) {
  // Do not expose registry exception messages, host paths or Node options.
  process.exit(22);
}
"""


def _bounded_query(command: list[str], environment: dict[str, str]) -> bytes:
    """Read one small JSON response with a hard byte/deadline bound and no stderr."""
    process = None
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=environment,
        )
        assert process.stdout is not None
        deadline = time.monotonic() + _QUERY_TIMEOUT_SECONDS
        output = bytearray()
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not selector.select(timeout=remaining):
                    raise BrowserIsolationUnavailable("registry_unavailable")
                chunk = os.read(process.stdout.fileno(), _OUTPUT_LIMIT + 1 - len(output))
                if not chunk:
                    break
                output.extend(chunk)
                if len(output) > _OUTPUT_LIMIT:
                    raise BrowserIsolationUnavailable("registry_unavailable")
        remaining = deadline - time.monotonic()
        if remaining <= 0 or process.wait(timeout=remaining) != 0:
            raise BrowserIsolationUnavailable("registry_unavailable")
        return bytes(output)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise BrowserIsolationUnavailable("registry_unavailable") from None
    finally:
        if process is not None:
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
            if process.stdout is not None:
                process.stdout.close()


def _registry_payload() -> bytes:
    try:
        # This is the same bundled/configured Node executable used by the Python
        # driver. No npm lookup, installation command or cache-directory glob.
        from playwright._impl._driver import compute_driver_executable

        node, cli = compute_driver_executable()
        bundle = Path(cli).parent / "lib" / "coreBundle.js"
        environment = dict(os.environ)
        # Prevent Node preloads from changing this fixed read-only adapter. Keep
        # Playwright/HOME/XDG/INIT_CWD settings so registry cache semantics match.
        environment.pop("NODE_OPTIONS", None)
        environment.pop("NODE_PATH", None)
        return _bounded_query([node, "-e", _REGISTRY_SCRIPT, str(bundle)], environment)
    except BrowserIsolationUnavailable:
        raise
    except Exception:
        raise BrowserIsolationUnavailable("registry_unavailable") from None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("duplicate registry field")
        result[name] = value
    return result


def resolve_chromium_executable(
    default_path: str, *, headless: bool = True, explicit_path: str | None = None
) -> str:
    """Honor overrides/headed defaults; otherwise select the exact headless shell.

    Explicit paths and the public headed default retain the existing sandbox
    validation. An unavailable default shell never falls back to another browser
    or revision and is never installed at runtime.
    """
    if explicit_path is not None:
        return explicit_path
    if not headless:
        return default_path
    payload = _registry_payload()
    try:
        if len(payload) > _OUTPUT_LIMIT:
            raise ValueError("oversized registry response")
        result = json.loads(payload, object_pairs_hook=_unique_object)
        if (
            not isinstance(result, dict)
            or set(result) != {"schema_version", "name", "browserName", "path"}
            or type(result["schema_version"]) is not int
            or result["schema_version"] != 1
            or result["name"] != "chromium-headless-shell"
            or result["browserName"] != "chromium"
            or not isinstance(result["path"], str)
            or not result["path"]
            or "\x00" in result["path"]
        ):
            raise ValueError("incompatible registry response")
        selected = Path(result["path"])
        if not selected.is_absolute():
            raise ValueError("relative registry executable")
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise BrowserIsolationUnavailable("registry_unavailable") from None
    try:
        selected = selected.resolve(strict=True)
        if not selected.is_file() or not os.access(selected, os.X_OK):
            raise OSError("headless shell unavailable")
    except (OSError, RuntimeError, ValueError):
        raise BrowserIsolationUnavailable("headless_shell_missing") from None
    return str(selected)
