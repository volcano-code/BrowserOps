"""Run the BrowserOps demo SaaS."""

from __future__ import annotations

import os

import uvicorn

if __name__ == "__main__":
    uvicorn.run(
        "browserops_demo.app:app",
        host=os.getenv("BROWSEROPS_DEMO_HOST", "127.0.0.1"),
        port=int(os.getenv("BROWSEROPS_DEMO_PORT", "3100")),
        reload=os.getenv("BROWSEROPS_DEMO_RELOAD", "false").lower() == "true",
    )
