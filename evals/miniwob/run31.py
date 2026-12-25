"""Single-worker R31 paired studies on local sites, with independent grading."""

from __future__ import annotations

import argparse
import importlib
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    panels30,
    panels31,
    precision30,
    replay30,
    report,
    retest30,
    run,
    run29,
    run30,
    variant30,
    vision28,
)


def sources(panel: str, strategy: str):
    names = ["panels31.py", "run31.py"]
    if panel == "mall31":
        names += ["mall31.py", "catalog31.py", "todo29.py"]
    if panel == "transfer31":
        names += ["variant30.py", "cross30.py", "todo29.py"]
    if strategy != panels31.CONTROL:
        names += ["tools31.py", "planner31.py"]
    return {**retest30.sources("precision30"), **run29.hashes(*names)}


def environment(url: str, panel: str, task: str) -> tuple[Any, Any]:
    if panel == "mall31":
        return importlib.import_module("evals.miniwob.mall31").make(
            Path(os.environ["BROWSEROPS_WEBMALL_ROOT"]), task
        )
    if panel == "transfer31":
        return variant30.make(task)
    return run29.environment(url, task)


@contextmanager
def budget(panel: str):
    """Both historical policy and capture adapter read this shared budget.

    Scope the override to this single-worker process. No controller edits.
    """
    previous = panels30.LIMIT
    panels30.LIMIT = panels31.limit(panel)
    try:
        yield
    finally:
        panels30.LIMIT = previous


def episode(url, directory, panel, strategy, case):
    policy: Any = (
        precision30
        if strategy == panels31.CONTROL
        else importlib.import_module("evals.miniwob.planner31")
    )
    env, flatten = environment(url, panel, case["task"])
    try:
        with budget(panel):
            captured = run30.Capture(env, flatten, directory)
            result = policy.interact(
                captured, case["seed"], run30.MODEL, flatten, strategy, directory
            )
        row: dict = dict(
            **case,
            **result,
            frames=captured.frames,
            initial_image_sha256=captured.frames[0]["image"],
        )
        if panel in ("transfer31", "mall31"):
            row["host"] = env.audit()
            if row["host"]["success"] != report.Episode.model_validate(row).full_credit:
                raise ValueError("host verdict mismatch")
        if len(captured.frames) > panels31.limit(panel) + 1:
            raise ValueError("over budget")
        return row
    finally:
        env.close()


def execute(root: Path, directory: Path, panel: str, strategy: str):
    if strategy not in panels31.STRATEGIES[panel]:
        raise ValueError("unregistered strategy")
    if directory.exists():
        raise FileExistsError(directory)
    url = run.html_url(root)
    info, visual = run.local_model(run30.MODEL), vision28.local_model()
    spec: dict = run30.protocol("fresh30", "agent30", info, visual)
    spec.update(
        study="R31",
        panel=panel,
        strategy=strategy,
        files=sources(panel, strategy),
        cases=panels31.cases(panel),
        limit=panels31.limit(panel),
    )
    journal = trace.RunJournal(directory)
    journal.append("run_started", {**spec, **info, "protocol_sha256": replay30.sha(spec)})
    with gateway.without_model_api_key():
        for i, case in enumerate(spec["cases"], 1):
            row = episode(url, directory, panel, strategy, case)
            journal.append("episode", row)
            print(i, "/", len(spec["cases"]), row["outcome"], len(row["steps"]), flush=True)
    if (
        info != run.local_model(run30.MODEL)
        or visual != vision28.local_model()
        or spec["files"] != sources(panel, strategy)
        or url != run.html_url(root)
    ):
        raise ValueError("runtime changed")
    journal.append("run_finished", {"episodes": len(spec["cases"])})
    report.read(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--panel", choices=panels31.CASES, required=True)
    parser.add_argument("--strategy", required=True)
    args = parser.parse_args()
    execute(args.root, args.directory, args.panel, args.strategy)


if __name__ == "__main__":
    main()
