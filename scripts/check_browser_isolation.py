"""Check the required Linux profile without starting Chromium or calling a model."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
from pathlib import Path

from playwright.async_api import async_playwright

from browserops_browser.executable import resolve_chromium_executable
from browserops_browser.sandbox import BrowserIsolationUnavailable, BubblewrapBrowserLaunch


async def check(output: Path) -> int:
    report: dict[str, object] = {
        "schema_version": 1,
        "check": "kernel_preflight",
        "browser_launched": False,
        "commit": os.getenv("GITHUB_SHA"),
        "workflow_run_id": os.getenv("GITHUB_RUN_ID"),
        "kernel": platform.release(),
    }
    launch = None
    try:
        async with async_playwright() as playwright:
            executable = resolve_chromium_executable(
                playwright.chromium.executable_path,
                explicit_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE"),
            )
        report["browser_binary_name"] = Path(executable).name
        launch = BubblewrapBrowserLaunch(executable, protected_paths=[Path.cwd(), output.parent])
        launch.prepare()
        report.update(status="passed", profile=launch.evidence)
        result = 0
    except BrowserIsolationUnavailable as exc:
        report.update(status="failed", error_code=exc.code, reason=exc.reason)
        result = 1
    finally:
        if launch is not None:
            launch.close()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, sort_keys=True))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/isolation/preflight.json"))
    args = parser.parse_args()
    return asyncio.run(check(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
