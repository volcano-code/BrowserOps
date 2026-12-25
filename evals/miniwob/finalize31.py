"""Recheck local weights and resume only missing episodes in an interrupted run.

By default all registered episodes must be present. The explicit --resume flag
allows continuation from a validated prefix. Completed episodes are immutable.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import (
    audit31,
    panels31,
    replay30,
    replay31,
    report,
    run,
    run30,
    run31,
    vision28,
)


def read_prefix(path: Path) -> list[dict]:
    raw = path.read_bytes()
    if not raw.endswith(b"\n"):
        raise ValueError("incomplete event")
    events = []
    previous = "0" * 64
    for i, line in enumerate(raw.splitlines(), 1):
        event = json.loads(line)
        digest = event.pop("sha256")
        if (
            digest != replay30.sha(event)
            or event["sequence"] != i
            or event["previous_sha256"] != previous
        ):
            raise ValueError("changed event")
        events.append({**event, "sha256": digest})
        previous = digest
    if not events or events[-1]["event"] != "episode":
        raise ValueError("expected an unfinished run")
    return events


def finish(directory: Path, root: Path, *, resume=False):
    path = directory / "events.jsonl"
    events: list[Any] = read_prefix(path)
    header = events[0]["payload"]
    panel, arm = header["panel"], header["strategy"]
    cases = panels31.cases(panel)
    if (
        len(events) > 1 + len(cases)
        or (not resume and len(events) != 1 + len(cases))
        or events[0]["event"] != "run_started"
        or any(e["event"] != "episode" for e in events[1:])
        or arm not in panels31.STRATEGIES[panel]
    ):
        raise ValueError("requires all episodes, without a completion record")
    run.html_url(root)
    info = run.local_model(run30.MODEL)
    spec: dict = run30.protocol("fresh30", "agent30", info, vision28.local_model())
    limit = panels31.limit(panel)
    spec.update(
        study="R31",
        panel=panel,
        strategy=arm,
        files=run31.sources(panel, arm),
        cases=cases,
        limit=limit,
    )
    if header != {**spec, **info, "protocol_sha256": replay30.sha(spec)}:
        raise ValueError("different weights, source, protocol or environment")
    for c, e in zip(cases[: len(events) - 1], events[1:], strict=True):
        row = e["payload"]
        ep = report.Episode.model_validate(row)
        if report.Case.model_validate(row) != report.Case.model_validate(c):
            raise ValueError("different task")
        if panel in replay31.SITES and ep.full_credit != row["host"]["success"]:
            raise ValueError("different verdict")
        replay31.validate(directory, row, panel, arm)
        audit31.verify_proposals(row, arm, limit)
    if events != read_prefix(path):
        raise ValueError("journal changed")
    digest = events[-1]["sha256"]
    stream = trace.RunJournal.__new__(trace.RunJournal)
    stream.path = path
    stream.sequence = len(events)
    stream.last_sha256 = digest
    if len(events) - 1 < len(cases):
        trace.write_json(
            directory / f"resume-{len(events) - 1}.json",
            {"completed": len(events) - 1, "prefix_sha256": digest, "total": len(cases)},
        )
        with gateway.without_model_api_key():
            for case in cases[len(events) - 1 :]:
                row = run31.episode(run.html_url(root), directory, panel, arm, case)
                stream.append("episode", row)
        finish(directory, root, resume=True)
        return
    retry = {
        "before_postflight": digest,
        "episodes": len(cases),
        "postflight": "resumed_after_interruption" if resume else "retried_after_service_restart",
    }
    trace.write_json(directory / "postflight.json", retry)
    stream.append("run_finished", retry)
    replay31.read(directory)
    print(panel, arm, retry)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    finish(args.directory, args.root, resume=args.resume)


if __name__ == "__main__":
    main()
