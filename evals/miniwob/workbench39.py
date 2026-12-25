"""Explicit source-only WebMall lab in the authenticated loopback CRM workbench."""

from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from browserops_demo.app import create_app
from browserops_demo.market import MarketLab
from browserops_demo.security import SecurityConfig
from evals.miniwob import ask38


def main():
    security = SecurityConfig.from_env()
    origin = urlsplit(security.public_origin)
    if security.mode != "secure" or origin.scheme != "http" or origin.hostname != "127.0.0.1":
        raise ValueError("configure a secure account store and explicit HTTP loopback origin")
    lab = MarketLab(
        Path(__file__).resolve().parents[2], ask38.user_request, security.data_dir / "market"
    )
    uvicorn.run(
        create_app(security, market_lab=lab),
        host="127.0.0.1",
        port=origin.port or 80,
        access_log=False,
    )


if __name__ == "__main__":
    main()
