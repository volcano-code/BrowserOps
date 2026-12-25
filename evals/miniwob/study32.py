"""Run paired R32 studies in separate interpreter processes without replacing logs."""

from __future__ import annotations

import argparse
import shlex
import subprocess
import sys
from pathlib import Path

from evals.miniwob import blind32, held32, panels32

STAGES = ("primary", "repair", "blind", "native", "audit")


def commands(stage, dest: Path, miniwob: Path, live_python: str):
    def command(module, *args):
        python = live_python if module in ("wmrun32", "wmreplay32") else sys.executable
        return [python, "-m", "evals.miniwob." + module, *map(str, args)]

    root = ["--root", miniwob]
    if stage == "primary":
        for size, tag, registry in (
            ("14b", panels32.LARGE, panels32.ARMS),
            ("8b", panels32.SMALL, panels32.BRIDGE),
        ):
            for panel, arms in registry.items():
                for arm in arms:
                    path = dest / size / panel / arm
                    yield command(
                        "run32", path, *root, "--panel", panel, "--arm", arm, "--model", tag
                    )
                    yield command("replay32", path, *root)
    elif stage == "repair":
        for panel, arms in held32.ARMS.items():
            for arm in arms:
                path = dest / "post" / panel / arm
                yield command("supp32", path, *root, "--panel", panel, "--arm", arm)
                yield command("checkpost32", path, *root)
    elif stage == "blind":
        for arm in blind32.ARMS:
            run = command("blind32", dest, *root, "--arm", arm)
            yield run
            yield [*run, "--replay"]
        yield command("baseline32", dest, *root)
        yield command("baseline32", dest, *root, "--replay")
    elif stage == "native":
        for panel in panels32.NATIVE:
            for arm in panels32.SHOPS:
                path = dest / "native" / panel / arm
                yield command("wmrun32", path, "--panel", panel, "--arm", arm)
                yield command("wmreplay32", path)
    elif stage == "audit":
        yield command(
            "audit32", dest, "--output", dest / "audit.json", "--csv", dest / "首测逐题.csv"
        )
        yield command("checkpost32", dest)
        yield command("blind32", dest)
        yield command("baseline32", dest)
    else:
        raise ValueError("unknown study stage")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("destination", type=Path)
    cli.add_argument("--root", type=Path, required=True, help="MiniWoB++ checkout")
    cli.add_argument("--live-python", default=".venv/bin/python", help="WebMall interpreter")
    cli.add_argument("--stage", choices=STAGES)
    cli.add_argument("--show", action="store_true", help="print commands without running them")
    args = cli.parse_args()
    for stage in (args.stage,) if args.stage else STAGES:
        for cmd in commands(stage, args.destination, args.root, args.live_python):
            print(shlex.join(cmd), flush=True)
            if not args.show:
                subprocess.run(cmd, check=True)


if __name__ == "__main__":
    main()
