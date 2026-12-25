"""Stress-test the frozen interface repair on disjoint MiniWoB++ templates."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit32,
    checkpost32,
    held32,
    panels28,
    panels32,
    run,
    run29,
    run32,
    supp32,
)

CASES = panels28.cases(
    {
        "forms": ["login-user", "login-user-popup"],
        "manipulation": ["drag-shapes-2", "use-colorwheel"],
        "feedback": ["hot-cold", "tic-tac-toe"],
    },
    (3295, 3296),
)
ARMS = (panels32.MAIN, held32.SCREENS)


@contextmanager
def registration():
    """Reuse the sealed repair runner in an isolated process, pinning this registry too."""
    sources = supp32.sources
    with (
        patch.object(held32, "CASES", {"blind": CASES}),
        patch.object(held32, "ARMS", {"blind": ARMS}),
        patch.object(supp32, "sources", lambda: {**sources(), **run29.hashes("blind32.py")}),
    ):
        yield


def summary(root: Path):
    with registration():
        return checkpost32.summary(root)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--root", type=Path)
    cli.add_argument("--arm", choices=ARMS)
    cli.add_argument("--replay", action="store_true")
    args = cli.parse_args()
    if args.arm and args.root:
        path = args.directory / "post" / "blind" / args.arm
        with registration(), gateway.without_model_api_key():
            if args.replay:
                checkpost32.execute(args.root, path)
            else:
                with patch.object(run, "BASE", run32.address(panels32.LARGE)):
                    supp32.execute(path, args.root, "blind", args.arm)
    elif args.arm or args.root or args.replay:
        cli.error("inference and replay require --arm and --root")
    else:
        output, csv = args.directory / "blind.json", args.directory / "新模板逐题.csv"
        if output.exists() or csv.exists():
            cli.error("refusing to replace previous results")
        data, rows = summary(args.directory)
        trace.write_json(output, data)
        audit32.export(csv, rows)
        print(data["additional"])


if __name__ == "__main__":
    main()
