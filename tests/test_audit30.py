"""Paired offline accounting on tiny synthetic journals independent of all study data."""

import csv
import io
import json
import sys

import pytest
from PIL import Image

from browserops_agent import trace
from evals.miniwob import audit30 as a
from evals.miniwob import (
    cross30,
    panels30,
    replay30,
    report,
    run,
    run29,
    run30,
    variant30,
    vision28,
)

CASE = dict(task="trial", seed=1, group="sample")
PANEL = "fresh30"


def setup(root, monkeypatch, fault=None):
    monkeypatch.setattr(panels30, "ARMS", {PANEL: (a.BASE, a.REFERENCE)})
    monkeypatch.setattr(panels30, "cases", lambda key: [CASE])
    for arm in panels30.ARMS[PANEL]:
        directory = root / PANEL / arm
        j = trace.RunJournal(directory)
        new = arm == a.REFERENCE
        options = {"1": {"description": "press", "commands": ["click('1')"], "evidence": {}}}
        step = dict(
            page="[1] button 'Click', clickable\n[2] button 'Stop', clickable",
            action_error=False,
            model_call=True,
            input_tokens=10,
            output_tokens=5,
            command="click('1')",
            plan_index=0,
        )
        if new:
            step.update(options=options, memory={}, reply='{"choice":"1","text":""}')
        else:
            step.update(
                scope={"click": ["1", "2"]},
                points={},
                limit=1,
                reply='{"plan":[{"action":"click","target":"1","text":""}]}',
            )
        if new and fault == "text":
            step["page"] = "[1] button 'Other', clickable"
        png = io.BytesIO()
        Image.new("RGB", (2, 2), "red" if new and fault == "pixels" else "white").save(png, "PNG")
        digest = run29.store_frame(directory, png.getvalue())
        packages = dict.fromkeys(
            [
                "browsergym-core",
                "browsergym-miniwob",
                "gymnasium",
                "playwright",
                "numpy",
                "pillow",
                "httpx",
                "pydantic",
            ],
            "1.0",
        )
        spec = dict(
            panel=PANEL,
            strategy=arm,
            cases=[CASE],
            files=run30.sources(PANEL, arm),
            vision_model=vision28.MODEL,
            vision_digest="2" * 64,
            vision_limit=vision28.MAX_FRAMES,
            commit=run.COMMIT,
            html_sha256=run.HTML,
            workers=1,
            limit=panels30.LIMIT,
            python="3.12",
            packages=packages,
            ollama="0.1",
            vision_ollama="0.1",
            chromium="1",
        )
        if new and fault == "version":
            packages["numpy"] = "1.1"
        header = dict(
            **spec,
            protocol_sha256=replay30.sha(spec),
            model="test",
            digest="3" * 64 if new and fault == "weight" else "1" * 64,
        )
        j.append("run_started", header)
        score = 1.0 if new else 0.25
        row = dict(
            **CASE,
            goal="other" if new and fault == "goal" else "=choose",
            steps=[step],
            elapsed_s=2,
            outcome="success",
            initial_image_sha256=digest,
            frames=[
                dict(image=digest, command=None, page=step["page"]),
                dict(image=digest, command=step["command"], page="done"),
            ],
            reward=1.0,
            raw_reward=score,
            terminated=True,
            truncated=False,
        )
        j.append("episode", row)
        j.append("run_finished", {"episodes": 1})
        result = replay30.compare(
            row,
            dict(
                **CASE,
                goal=row["goal"],
                frames=replay30.expected_frames(row),
                vision=[],
                host=None,
                halt="",
                actual={k: row[k] for k in replay30.OUTCOME},
            ),
        )
        trace.write_json(
            directory / "replay.json", replay30.summary(header, j.last_sha256, [row], [result])
        )
    return root


def test_cli_outputs(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    path, table = tmp_path / "audit.json", tmp_path / "cases.csv"
    monkeypatch.setattr(
        sys, "argv", ["audit", str(tmp_path), "--output", str(path), "--csv", str(table)]
    )
    a.main()
    data = json.loads(path.read_text())
    totals = data["totals"]
    assert totals["positive_partial"] == totals["full_credit"] == 1
    assert totals["exact_matches"] == totals["model_calls"] == 2
    assert totals["mean_raw_reward"] == 0.625
    assert totals["single_fixed_calls"] == totals["multi_option_calls"] == 1
    panel = data["panels"][PANEL]
    assert panel["pairs"][0]["b_only"] == 1 and panel["unpaired"] == []
    assert panel["arms"][a.REFERENCE]["by_task"]["trial"]["full_credit"] == 1
    with table.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
        assert len(rows) == 1 and rows[0]["goal"] == "'=choose"
    with pytest.raises(SystemExit):
        a.main()


@pytest.mark.parametrize("fault", ["goal", "text", "pixels"])
def test_keep_unmatched_runs_but_exclude_from_delta(tmp_path, monkeypatch, fault):
    data = a.audit(setup(tmp_path, monkeypatch, fault))
    assert data["totals"]["full_credit"] == 1
    panel = data["panels"][PANEL]
    assert len(panel["unpaired"]) == 1
    assert panel["pairs"][0]["paired"] == 0
    assert panel["pairs"][0]["delta_pp"] is None


@pytest.mark.parametrize("fault", ["version", "weight"])
def test_mismatch_rejected(tmp_path, monkeypatch, fault):
    with pytest.raises(ValueError, match="mixed weights"):
        a.audit(setup(tmp_path, monkeypatch, fault))


def test_incomplete_and_changed_image_rejected(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    directory = tmp_path / PANEL / a.BASE
    next((directory / "images").glob("*.png")).write_bytes(b"altered")
    with pytest.raises(ValueError, match="wrong PNG"):
        a.audit(tmp_path)
    (directory / "events.jsonl").unlink()
    with pytest.raises(ValueError, match="missing arm"):
        a.audit(tmp_path)


@pytest.mark.parametrize("fixture", [cross30, variant30])
def test_memory_affected_host_metrics(fixture):
    case = fixture.CASES[0]
    spec = fixture.workflow(case["task"], case["seed"])
    host = dict(
        origins=list(cross30.ORIGINS),
        documents=len(cross30.METHODS),
        ordered=True,
        source_match=True,
        receipt_match=True,
        storage_isolated=True,
        success=True,
        submitted=spec.expected,
        correct=[dict.fromkeys(fields, True) for fields in spec.expected],
    )
    ep = report.Episode(
        **case,
        steps=[],
        reward=1,
        raw_reward=1,
        terminated=True,
        truncated=False,
        goal="goal",
        elapsed_s=0,
        outcome="success",
    )
    metrics = a.host_metrics({"host": host}, ep, fixture)
    assert metrics["correct_fields"] == metrics["expected_fields"] > 0
    assert metrics["reached_third"] == metrics["three_site_isolation_checks"] == 1
    assert metrics["documents"] == 6 and metrics["visited_origins"] == 3
    assert metrics["ordered"] == metrics["source_match"] == metrics["receipt_match"] == 1
    host["submitted"][1].clear()
    with pytest.raises(ValueError, match="host outcome"):
        a.host_metrics({"host": host}, ep, fixture)


def test_queued_action_has_no_new_choice_or_cost():
    assert a.decision_counts(
        [
            dict(model_call=True, scope={"fill": ["1"]}),
            dict(model_call=False, input_tokens=0, output_tokens=0),
        ],
        a.BASE,
    ) == ([1], 1)
    with pytest.raises(ValueError, match="queued"):
        a.decision_counts([dict(model_call=False, input_tokens=3, output_tokens=0)], a.BASE)
