"""Offline journal checks, no browser or inference dependencies."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

from browserops_agent.trace import RunJournal, canonical_json
from evals.miniwob.report import main, report

CASES = [{"task": "click", "group": "simple", "seed": i} for i in range(3)] + [
    {"task": "fill", "group": "form", "seed": 0}
]


def run(path: Path, wins=(0, 1), *, cases=CASES, protocol="a", change=None, corrupt=False):
    journal = RunJournal(path)
    metadata = {"cases": cases, "version": protocol}
    checksum = hashlib.sha256(canonical_json(metadata).encode()).hexdigest()
    plan = {**metadata, "model": path.name, "digest": path.name, "protocol_sha256": checksum}
    if corrupt:
        plan["version"] = "modified"
    journal.append("run_started", plan)
    for i, case in enumerate(cases):
        row = {
            **case,
            "goal": f"do task {i}",
            "raw_reward": (0.5 if i == 1 else 1) if i in wins else None,
            "outcome": "success" if i in wins else "budget",
            "reward": int(i in wins),
            "terminated": i in wins,
            "truncated": i not in wins,
            "steps": [
                {
                    "page": "[1] button",
                    "input_tokens": 12,
                    "output_tokens": None if i == 3 else 3,
                    "command": "click(1)" if i != 2 else None,
                }
            ],
            "elapsed_s": i + 1,
        }
        if i == 0 and change is not None:
            row.update(change)
        journal.append("episode", row)
    journal.append("run_finished", {"episodes": len(cases)})
    return path


def test_paired_report_cli(tmp_path, monkeypatch):
    a = run(tmp_path / "a")
    b = run(tmp_path / "b", wins=(0, 3))
    out = tmp_path / "results.json"
    monkeypatch.setattr(sys, "argv", ["report", str(a), str(b), "--output", str(out)])
    main()
    data = json.loads(out.read_text())
    assert data["distinct_initial_inputs"] == 4
    assert data["pairs"] == [
        {"a": "a", "b": "b", "both": 1, "a_only": 1, "b_only": 1, "neither": 1}
    ]
    assert data["full_credit_pairs"] == [
        {"a": "a", "b": "b", "both": 1, "a_only": 0, "b_only": 1, "neither": 2}
    ]
    model = data["models"]["a"]
    assert model["overall"] == {
        "episodes": 4,
        "successes": 2,
        "success_rate": 0.5,
        "full_credit": 1,
        "full_credit_rate": 0.25,
        "executed_actions": 3,
        "failures": {"budget": 2},
        "steps": 4,
        "input_tokens": 48,
        "output_tokens": None,
        "median_s": 2.5,
        "p95_s": 4,
    }
    assert model["macro_task_success_rate"] == pytest.approx(1 / 3)
    assert model["macro_task_full_credit_rate"] == pytest.approx(1 / 6)
    assert model["by_group"]["simple"]["output_tokens"] == 9
    assert model["by_task"]["fill"]["successes"] == 0
    assert len(report([a, b, run(tmp_path / "c")])["pairs"]) == 3


@pytest.mark.parametrize(
    "change",
    [
        {"goal": None},
        {"raw_reward": "1"},
        {"raw_reward": -1},
        {"raw_reward": None},
        {"steps": []},
        {"reward": 0},
        {"reward": True},
        {"truncated": True},
        {"terminated": False},
        {"outcome": "budget"},
        {"task": "fill"},
        {"seed": 1},
        {"elapsed_s": -1},
        {"steps": [{"input_tokens": 1, "output_tokens": -1, "page": "a", "command": "click(1)"}]},
    ],
)
def test_invalid_episodes(tmp_path, change):
    with pytest.raises(ValueError):
        report([run(tmp_path, change=change)])


def test_reject_incomplete_and_corrupted(tmp_path):
    path = run(tmp_path) / "events.jsonl"
    lines = path.read_text().splitlines()
    for broken in (lines[:-1], [*lines[:1], *lines[2:]]):
        path.write_text("\n".join(broken))
        with pytest.raises(ValueError):
            report([tmp_path])


def test_cases_and_models_must_match(tmp_path):
    a = run(tmp_path / "a")
    with pytest.raises(ValueError, match="duplicate model"):
        report([a, a])
    with pytest.raises(ValueError, match="duplicate task"):
        report([run(tmp_path / "b", cases=CASES * 2)])
    with pytest.raises(ValueError, match="unpaired"):
        report([a, run(tmp_path / "c", protocol="b")])
    with pytest.raises(ValueError, match="unpaired"):
        report([a, run(tmp_path / "d", cases=CASES[::-1])])
    with pytest.raises(ValueError, match="protocol checksum"):
        report([run(tmp_path / "e", corrupt=True)])
    with pytest.raises(ValueError, match="unpaired goal for click, seed 0"):
        report([a, run(tmp_path / "f", change={"goal": "different goal"})])
    other = {"page": "different", "command": "click(1)", "input_tokens": 1, "output_tokens": 1}
    with pytest.raises(ValueError, match="unpaired input"):
        report([a, run(tmp_path / "g", change={"steps": [other]})])
