"""Strategy comparison on synthetic offline journals only."""

import hashlib
import json
import sys

import pytest

from browserops_agent.trace import RunJournal, canonical_json
from evals.miniwob import compare26, run

CASES = [{"task": "a" if i < 2 else "b", "seed": i, "group": "g"} for i in range(3)]
FILES = {
    name: "a" * 64 for name in ("run.py", "policy.py", "gateway.py", "trace.py", "requirements.txt")
}


def journal(
    path,
    *,
    cases=CASES,
    strategy=None,
    model="m",
    digest="d",
    page="go",
    goal="do",
    wins=(0,),
    queued=None,
    **changes,
):
    j = RunJournal(path)
    protocol = dict(
        cases=cases,
        commit="upstream",
        html_sha256="h",
        workers=4,
        chromium="159",
        python="3.12",
        packages={"version": 1},
        ollama="v",
        files=FILES,
    )
    if strategy:
        protocol.update(
            strategy=strategy, panel="regression", files={**FILES, "planner26.py": "b" * 64}
        )
    protocol.update(changes)
    checksum = hashlib.sha256(canonical_json(protocol).encode()).hexdigest()
    j.append(
        "run_started", {**protocol, "model": model, "digest": digest, "protocol_sha256": checksum}
    )
    for i, case in enumerate(cases):
        raw = 1 if i in wins else 0.2 if i == 1 else -1
        step = dict(page=page, command="click('7')", input_tokens=9, output_tokens=3)
        steps = [step]
        if queued is not None:
            steps.append(
                {
                    **step,
                    "input_tokens": None,
                    "output_tokens": None,
                    "model_call": False,
                    "verify": "changed",
                    "loop": "duplicate",
                    "replan": "stale",
                    **queued,
                }
            )
        j.append(
            "episode",
            {
                **case,
                "goal": goal,
                "raw_reward": raw,
                "reward": int(raw > 0),
                "terminated": True,
                "truncated": False,
                "outcome": "success" if raw > 0 else "rejected",
                "steps": steps,
                "elapsed_s": 1.5,
            },
        )
    j.append("run_finished", {"episodes": len(cases)})
    return path


def test_strict_pairs_and_costs(tmp_path, monkeypatch):
    a = journal(tmp_path / "a")
    b = journal(tmp_path / "b", strategy="full", wins=(1, 2), queued={})
    c = journal(tmp_path / "c", strategy="full", model="other", digest="other")
    out = tmp_path / "result.json"
    monkeypatch.setattr(sys, "argv", ["compare26", str(a), str(b), str(c), "--output", str(out)])
    compare26.main()
    d = json.loads(out.read_text())
    assert d["panel"] == "regression" and d["distinct_initial_inputs"] == 1
    assert len(d["pairs"]) == 3
    assert d["arms"]["m/legacy"]["overall"]["successes"] == 2
    full = d["arms"]["m/full"]
    assert full["macro_task_full_credit_rate"] == 0.75
    assert full["by_task"]["a"]["full_credit"] == 1
    x = full["overall"]
    assert (x["model_calls"], x["executed_actions"], x["input_tokens"], x["output_tokens"]) == (
        3,
        6,
        27,
        9,
    )
    assert (
        x["verify"] == {"changed": 3}
        and x["replan"] == {"stale": 3}
        and x["loop"] == {"duplicate": 3}
    )
    assert x["repair_episodes"] == 3 and x["loop_episodes"] == 3
    assert x["full_after_repair"] == 2 and x["partial_credit"] == 0
    assert d["arms"]["m/legacy"]["overall"]["partial_credit"] == 1
    assert x["queued_actions"] == 3 and x["repeated_dispatches"] == 3
    p = d["pairs"][0]
    assert p["a_only_cases"] == CASES[:1] and p["b_only_cases"] == CASES[1:]
    assert p["by_group"]["g"]["delta_pp"] == pytest.approx(100 / 3)
    assert p["leave_one_task_out_pp"] == {"a": 100, "b": 0}
    with pytest.raises(SystemExit):
        compare26.main()


@pytest.mark.parametrize(
    "changes",
    [
        {"workers": 1},
        {"strategy": "unknown"},
        {"cases": CASES[::-1]},
        {"digest": "other"},
        {"goal": "other"},
        {"page": "x"},
        {"files": {**FILES, "run.py": "c" * 64}},
        {"files": {}},
        {"strategy": None},
        {"queued": {"model_call": 1}},
        {"queued": {"input_tokens": 3}},
        {"panel": "fresh"},
    ],
)
def test_reject_unpaired_or_invalid(tmp_path, changes):
    a = journal(tmp_path / "a")
    b = journal(tmp_path / "b", **{"strategy": "full", **changes})
    with pytest.raises(ValueError):
        compare26.compare([a, b])


def test_only_frozen_ablation_prefix(tmp_path):
    full = journal(tmp_path / "a", cases=run.PANEL, strategy="full", wins=(0, 45))
    ab = journal(tmp_path / "b", cases=run.PANEL[:40], strategy="no_loop", panel="ablation")
    data = compare26.compare([full, ab])
    assert data["episodes"] == 40 and data["panel"] == "ablation"
    assert data["pairs"][0]["delta_pp"] == 0
    wrong = journal(tmp_path / "c", cases=run.PANEL[20:60], strategy="no_loop", panel="ablation")
    with pytest.raises(ValueError, match="frozen"):
        compare26.compare([full, wrong])
