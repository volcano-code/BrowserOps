"""Run the BrowserOps demo SaaS."""

from __future__ import annotations

import argparse
import os
import sys

import uvicorn


def main(argv: list[str] | None = None) -> int:
    """Run the installed API command with the same environment as module launch."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        port = int(os.getenv("BROWSEROPS_DEMO_PORT", "3100"))
        if not 1 <= port <= 65535:
            raise ValueError("invalid port")
    except ValueError:
        print("BROWSEROPS_DEMO_PORT must be an integer from 1 to 65535.", file=sys.stderr)
        return 2
    uvicorn.run(
        "browserops_demo.app:app",
        host=os.getenv("BROWSEROPS_DEMO_HOST", "127.0.0.1"),
        port=port,
        reload=os.getenv("BROWSEROPS_DEMO_RELOAD", "false").lower() == "true",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
