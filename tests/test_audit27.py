"""Round 27 audits use synthetic journals, without BrowserGym or Ollama."""

import hashlib
import json
import sys

import pytest

from browserops_agent import trace
from evals.miniwob import audit27, panels26, report, run

WIN = {"reward": 1.0, "raw_reward": 1, "terminated": True, "truncated": False}
STEP = {
    "page": "[7] button 'Go'",
    "input_tokens": 5,
    "output_tokens": 3,
    "model_call": True,
    "plan_index": 0,
    "command": "click('7')",
    "reply": '{"plan":[{"action":"click","target":"7","text":""}]}',
    "action_error": False,
}


def make_study(tmp_path, monkeypatch, phase="current"):
    """Generate paired, journaled cases with one simulated page-only replay discrepancy."""
    panels = {p: [{"task": p, "seed": 42, "group": "fake"}] for p in audit27.PANELS}
    if phase == "followup":
        panels = {
            "adapt27": [
                {"task": run.PANEL[0]["task"], "seed": 12345, "group": "diagnostic"},
                {"task": "unseen", "seed": 12345, "group": "holdout"},
            ]
        }
    for panel, cases in panels.items():
        monkeypatch.setitem(panels26.PANELS, panel, cases)
        for name, model in audit27.MODELS.items():
            for strategy in audit27.STRATEGIES:
                base = tmp_path
                if phase == "postcheck" and strategy == "adaptive":
                    base = tmp_path / "postcheck"
                path = base / name / panel / strategy
                protocol = dict(
                    panel=panel,
                    strategy=strategy,
                    cases=cases,
                    files=audit27.expected_sources(strategy, phase),
                    commit=run.COMMIT,
                    html_sha256=run.HTML,
                    workers=4,
                    chromium="1",
                    python="3.12",
                    packages={},
                    ollama="test",
                )
                digest = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
                journal = trace.RunJournal(path)
                journal.append(
                    "run_started",
                    {
                        **protocol,
                        "model": model,
                        "digest": hashlib.sha256(model.encode()).hexdigest(),
                        "protocol_sha256": digest,
                    },
                )
                for case in cases:
                    # Holdout improves and diagnostic regresses. Either partial credit
                    # or pooling would obscure the paired effect on the two groups.
                    partial = (case["group"], strategy) in {
                        ("diagnostic", "adaptive"),
                        ("holdout", "full"),
                    }
                    journal.append(
                        "episode",
                        {
                            **case,
                            **WIN,
                            "raw_reward": 0.25 if partial else 1,
                            "goal": "Go",
                            "steps": [STEP],
                            "elapsed_s": 1,
                            "outcome": "success",
                        },
                    )
                journal.append("run_finished", {"episodes": len(cases)})
                changed = (name, panel, strategy) == ("qwen", "fresh27", "adaptive")
                verdict = {**WIN, "success": True}
                diff = dict(
                    task=panel, seed=42, expected=verdict, actual=verdict, differences=["page:1"]
                )
                trace.write_json(
                    path / "replay.json",
                    dict(
                        panel=panel,
                        strategy=strategy,
                        model=model,
                        chromium="1",
                        protocol_sha256=digest,
                        journal_sha256=journal.last_sha256,
                        episodes=len(cases),
                        successes=len(cases),
                        exact_matches=len(cases) - int(changed),
                        matching_verdicts=len(cases),
                        mismatches=[diff] if changed else [],
                    ),
                )
    return tmp_path


@pytest.fixture
def study(tmp_path, monkeypatch):
    return make_study(tmp_path, monkeypatch)


def test_complete_cli_and_no_overwrite(study, monkeypatch):
    output = study / "audit.json"
    monkeypatch.setattr(
        sys, "argv", ["audit", str(study), "--output", str(output), "--details", str(study)]
    )
    audit27.main()
    audit = json.loads(output.read_text())
    assert audit["totals"] == {
        "episodes": 8,
        "model_calls": 8,
        "executed_actions": 8,
        "matching_verdicts": 8,
        "exact_matches": 7,
    }
    assert len(audit["panels"]["fresh27"]["pairs"]) == 2
    assert len(json.loads((study / "regression27.json").read_text())["pairs"]) == 6
    with pytest.raises(SystemExit):
        audit27.main()


def test_replay_changed_verdict(study):
    path = study / "qwen/fresh27/adaptive/replay.json"
    data = json.loads(path.read_text())
    mismatch = data["mismatches"][0]
    mismatch["actual"]["raw_reward"] = 0.25  # Still positive, no longer full credit.
    mismatch["differences"].append("raw_reward")
    data["matching_verdicts"] = 0
    trace.write_json(path, data)
    result, _ = audit27.audit(study)
    assert result["totals"]["matching_verdicts"] == 7
    assert result["totals"]["exact_matches"] == 7


@pytest.mark.parametrize(
    "field",
    [
        "journal_sha256",
        "protocol_sha256",
        "model",
        "strategy",
        "matches",
        "unknown",
        "duplicate",
        "verdict",
        "step",
        "summary",
    ],
)
def test_reject_inconsistent_replay(study, field):
    path = study / "qwen/fresh27/adaptive/replay.json"
    data = json.loads(path.read_text())
    if field == "unknown":
        data["mismatches"][0]["seed"] = 99
    elif field == "duplicate":
        data["mismatches"] *= 2
    elif field == "verdict":
        data["mismatches"][0]["actual"]["raw_reward"] = 0.5
    elif field == "step":
        data["mismatches"][0]["differences"] = ["page:2"]
    elif field == "matches":
        data["exact_matches"] = 1
    elif field == "summary":
        data["successes"] = True
    else:
        data[field] = "incorrect"
    trace.write_json(path, data)
    with pytest.raises(ValueError, match="replay|verdict"):
        audit27.audit(study)


def test_reject_changed_runtime_source(study, monkeypatch):
    original = audit27.sources("full")
    monkeypatch.setattr(audit27, "sources", lambda _: original)
    with pytest.raises(ValueError, match="source"):
        audit27.audit(study)


def test_fresh_tasks_not_shared_with_prior_panels(tmp_path, monkeypatch):
    monkeypatch.setitem(panels26.PANELS, "fresh27", [dict(run.PANEL[0], seed=9999)])
    with pytest.raises(ValueError, match="overlaps"):
        audit27.audit(tmp_path)


def test_guard_outcomes_distinguish_partial_credit():
    base = report.Episode(
        task="demo",
        seed=1,
        group="g",
        goal="do",
        outcome="guard_stop",
        raw_reward=None,
        reward=0,
        terminated=False,
        truncated=False,
        steps=[],
        elapsed_s=1,
    )
    win = base.model_copy(update={**WIN, "outcome": "success"})
    partial = win.model_copy(update={"raw_reward": 0.5})
    assert audit27.guard_outcomes([base, base, win], [win, partial, win]) == {
        "episodes": 2,
        "adaptive_outcomes": {"success": 2},
        "adaptive_full_credit": 1,
    }


@pytest.mark.parametrize("phase", ["primary", "postcheck", "followup"])
def test_phase_cli(tmp_path, monkeypatch, phase):
    root = make_study(tmp_path, monkeypatch, phase)
    output = root / "audit.json"
    monkeypatch.setattr(
        sys,
        "argv",
        ["audit", str(root), "--phase", phase, "--output", str(output), "--details", str(root)],
    )
    audit27.main()
    result = json.loads(output.read_text())
    assert result["phase"] == phase
    assert result["totals"]["episodes"] == 8
    if phase == "followup":
        assert set(result["panels"]) == {"adapt27"}
        assert (root / "adapt27.json").exists()
        arms = result["panels"]["adapt27"]["arms"]
        assert len(arms) == 4
        assert all(a["by_group"]["diagnostic"]["episodes"] == 1 for a in arms.values())
        assert len(result["panels"]["adapt27"]["pairs"]) == 2
        for pair in result["panels"]["adapt27"]["pairs"]:
            assert "delta_pp" not in pair
            assert pair["by_group"]["diagnostic"]["delta_cases"] == -1
            holdout = pair["by_group"]["holdout"]
            assert holdout == {
                "paired_cases": 1,
                "episodes": 2,
                "full_credit_before": 0,
                "full_credit_after": 1,
                "delta_cases": 1,
                "delta_pp": 100,
                "both": 0,
                "a_only": 0,
                "b_only": 1,
                "neither": 0,
            }
    elif phase == "postcheck":
        for field in ("episodes", "model_calls", "executed_actions"):
            assert result["totals"]["reused_baseline_" + field] == 4
            assert result["totals"]["new_" + field] == 4
    else:
        assert (root / "fresh27.json").exists()
        assert "reused_baseline_episodes" not in result["totals"]


def test_primary_cannot_be_relabelled_as_postcheck(tmp_path, monkeypatch):
    make_study(tmp_path, monkeypatch, "primary")
    for model in audit27.MODELS:
        for panel in audit27.PANELS:
            path = tmp_path / model / panel / "adaptive"
            target = tmp_path / "postcheck" / model / panel / "adaptive"
            target.parent.mkdir(parents=True)
            path.rename(target)
    with pytest.raises(ValueError, match="source"):
        audit27.audit(tmp_path, "postcheck")


@pytest.mark.parametrize("repeated", ["template", "seed"])
def test_followup_leakage(tmp_path, monkeypatch, repeated):
    cases = [dict(c) for c in panels26.PANELS["adapt27"]]
    holdout = next(c for c in cases if c["group"] == "holdout")
    if repeated == "template":
        holdout["task"] = panels26.PANELS["fresh27"][0]["task"]
    else:
        holdout["seed"] = run.PANEL[0]["seed"]
    monkeypatch.setitem(panels26.PANELS, "adapt27", cases)
    with pytest.raises(ValueError, match="holdout|reuses"):
        audit27.audit(tmp_path, "followup")
