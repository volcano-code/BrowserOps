"""Reproduce one R33 cohort. Skip only verified complete cases on explicit resume."""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
from pathlib import Path

from evals.miniwob import audit33, replay33, run33


def jobs(
    destination: Path,
    engine: str,
    miniwob: Path,
    *,
    live_python: str,
    cap_fen=None,
    key_file=None,
    resume=False,
):
    if engine not in audit33.ENGINES:
        raise ValueError("unknown cohort")
    credentials = []
    if engine == "cloud":
        if type(cap_fen) is not int or not 0 < cap_fen <= 500:
            raise ValueError("specify a 1 to 500 fen cap")
        credentials = ["--flash-cap-fen", str(cap_fen)]
        if key_file:
            credentials += ["--key-file", str(key_file)]
    elif cap_fen is not None or key_file is not None:
        raise ValueError("cloud config in local study")
    for panel, arm, i, case in audit33.registry(engine):
        folder = run33.folder_for(destination, engine, panel, arm, i)
        ui = panel == "repair"
        root = ["--root", str(miniwob)] if ui else []
        python = sys.executable if ui else live_python
        if folder.exists():
            if not resume:
                raise FileExistsError(folder)
            h, _, _ = replay33.read(folder)
            if (h["case"], h["arm"], h["panel"], h["engine"]) != (case, arm, panel, engine):
                raise ValueError("existing journal is not the expected case")
            if (folder / "replay.json").exists():
                replay33.load(folder)
                continue
        else:
            yield [
                python,
                "-m",
                "evals.miniwob.run33",
                str(destination),
                "--engine",
                engine,
                "--panel",
                panel,
                "--arm",
                arm,
                "--index",
                str(i),
                *credentials,
                *root,
            ]
        yield [python, "-m", "evals.miniwob.replay33", str(folder), *root]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--engine", choices=audit33.ENGINES, required=True)
    parser.add_argument("--live-python", default=".venv/bin/python")
    parser.add_argument("--flash-cap-fen", type=int)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()
    for cmd in jobs(
        args.destination,
        args.engine,
        args.root,
        live_python=args.live_python,
        cap_fen=args.flash_cap_fen,
        key_file=args.key_file,
        resume=args.resume,
    ):
        print(shlex.join(cmd), flush=True)
        if args.show:
            continue
        env = {k: v for k, v in os.environ.items() if not k.endswith("_API_KEY")}
        if (
            args.engine == "cloud"
            and cmd[2] == "evals.miniwob.run33"
            and not args.key_file
            and "DEEPSEEK_API_KEY" in os.environ
        ):
            env["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]
        subprocess.run(cmd, env=env, check=True)


if __name__ == "__main__":
    main()
