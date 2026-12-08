"""Compatibility entry point for the packaged Linux isolation preflight."""

from browserops_browser.preflight import main

if __name__ == "__main__":
    raise SystemExit(main())
