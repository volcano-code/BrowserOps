"""Run R31 follow-ups, replaying each in a fresh browser process."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from browserops_agent import gateway
from evals.miniwob import diag31, follow31, held31, run, screen31

ARMS = {**screen31.ARMS, **held31.ARMS}


def evaluate(root: Path, directory: Path, panel: str, strategy: str) -> None:
    if strategy not in ARMS.get(panel, ()):
        raise ValueError("unregistered follow-up")
    if directory.exists():
        raise FileExistsError(directory)
    runner = diag31 if panel in screen31.ARMS else follow31
    with gateway.without_model_api_key():
        runner.execute(run.html_url(root), directory, panel, strategy)
        # BrowserGym may retain its sync Playwright loop after env.close().
        # Separate replay from inference, even on a clean exit. A replay
        # failure leaves the sealed journal intact for --replay alone.
        subprocess.run(
            [
                sys.executable,
                "-m",
                runner.__name__,
                str(directory),
                "--root",
                str(root),
                "--replay",
            ],
            check=True,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--panel", choices=ARMS, required=True)
    parser.add_argument("--strategy", required=True)
    args = parser.parse_args()
    evaluate(args.root, args.directory, args.panel, args.strategy)


if __name__ == "__main__":
    main()
