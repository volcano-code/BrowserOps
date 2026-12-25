"""Reconstruct decisions and replay only their verified primitive actions."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from browserops_agent import gateway, trace
from evals.miniwob import audit31, replay30, replay31, report, run, run32, strategy32
from evals.miniwob import panels32 as p

check = replay31.check


def verify(row, arm):
    if arm == p.OLD:
        audit31.verify_proposals(row, arm, p.LIMIT)
        return
    engine = strategy32.Controller(arm)
    steps = row["steps"]
    for i, step in enumerate(steps):
        req = engine.prepare(row["goal"], step["page"], p.LIMIT - i)
        if not req or step["view"] != engine.view:
            raise ValueError("different available tools")
        check(replay30.sha([req.messages, req.response_schema]) == step["request_sha256"], "prompt")
        if "reply" not in step:
            check(i + 1 == len(steps) and row["outcome"].startswith("gateway_"), "missing reply")
            break
        cmd = engine.dispatch(step["reply"])
        if cmd is None:
            check(
                step.get("verify") == "invalid_proposal"
                and step.get("issue") == engine.issue
                and "command" not in step,
                "unverified rejection",
            )
            continue
        if not cmd:
            check(
                i + 1 == len(steps) and row["outcome"] == "model_stop" and "command" not in step,
                "wrong stop",
            )
            break
        check(cmd == step.get("command") and step["plan"] == engine.plan, "changed model decision")
        status = engine.tools.observe(cmd, step["after"], step["action_error"])
        check(status == step["verify"], "incorrect progress")
        if i + 1 < len(steps):
            check(steps[i + 1]["page"] == step["after"], "changed observation")


def sources_match(panel, arm, files):
    current = run32.sources(panel, arm)
    if files == current:
        return True
    # The journal was started before two variable annotations and a final log check were made
    # explicit for type checking. Require byte-identical reconstructed runner.
    old = "bc91c7ccd468adca3167b756d20a83445fd6a9a43c4eda10a934d846b1cccdac"
    if files != {**current, "run32.py": old}:
        return False
    data = Path(run32.__file__).read_bytes()
    for key in (b"row", b"spec"):
        data = data.replace(key + b": dict = dict(", key + b" = dict(")
    data = data.replace(
        b'trace.verify_journal(directory / "events.jsonl")', b"report.read(directory)"
    )
    return hashlib.sha256(data).hexdigest() == old


def read(directory: Path):
    events: list[Any] = trace.verify_journal(directory / "events.jsonl")
    h = events[0]["payload"]
    digest = events[-1]["sha256"]
    count = len(h["cases"])
    check(
        len(events) == count + 2 and events[-1]["payload"] == {"episodes": count},
        "invalid event count",
    )
    check(all(e["event"] == "episode" for e in events[1:-1]), "unexpected event")
    check(len({(c["task"], c["seed"]) for c in h["cases"]}) == count, "duplicate case")
    check(len(h["digest"]) == 64, "model digest")
    check(
        replay30.sha({k: v for k, v in h.items() if k != "protocol_sha256"})
        == h["protocol_sha256"],
        "changed protocol",
    )
    panel, arm, model = h["panel"], h["strategy"], h["model"]
    arms = p.ARMS if model == p.LARGE else p.BRIDGE
    check(
        h["study"] == "R32" and arm in arms.get(panel, ()) and model in (p.LARGE, p.SMALL),
        "unregistered arm",
    )
    check(
        h["cases"] == p.cases(panel) and h["limit"] == p.LIMIT and h["vision"] is False,
        "unregistered tasks or budget",
    )
    check(h["html_sha256"] == run.HTML and sources_match(panel, arm, h["files"]), "changed source")
    rows = [e["payload"] for e in events[1:-1]]
    for r, case in zip(rows, h["cases"], strict=True):
        ep = report.Episode.model_validate(r)
        check(report.Case.model_validate(r).model_dump() == case, "incorrect case")
        check(
            ep.reward == int(ep.raw_reward is not None and ep.raw_reward > 0)
            and (ep.outcome == "success") == ep.success
            and (not ep.success or len(r["frames"]) > 1),
            "inconsistent reward",
        )
        replay31.validate(directory, r, run32.layout(panel), arm)
        check(all("advice" not in s and "image_sha256" not in s for s in r["steps"]), "vision")
        check(("host" in r) == (run32.layout(panel) == "transfer31"), "unexpected host")
        if "host" in r:
            check(r["host"]["success"] is ep.full_credit, "wrong verdict")
        verify(r, arm)
    return h, rows, digest


def load(directory: Path):
    h, rows, digest = read(directory)
    saved = json.loads((directory / "replay.json").read_text())
    check(saved == replay31.summary(h, digest, rows, saved["cases"]), "replay mismatch")
    return h, rows, saved["cases"]


def replay(root: Path, directory: Path):
    path = directory / "replay.json"
    if path.exists():
        raise FileExistsError(path)
    url = run.html_url(root)
    h, rows, digest = read(directory)
    check(h["chromium"] == run.preflight(), "different browser")
    cases = []
    for r in rows:
        env, flatten = run32.environment(url, h["panel"], r["task"])
        try:
            cases.append(replay31.replay(env, r, flatten, run32.layout(h["panel"]), h["strategy"]))
        finally:
            env.close()
    evidence = replay31.summary(h, digest, rows, cases)
    trace.write_json(path, evidence)
    print({k: evidence[k] for k in ("episodes", "exact_matches", "matching_verdicts")})


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    cli.add_argument("--root", type=Path, required=True)
    args = cli.parse_args()
    with gateway.without_model_api_key():
        replay(args.root, args.directory)


if __name__ == "__main__":
    main()
