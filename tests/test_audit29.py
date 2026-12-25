"""Synthetic matched trials, independent of the benchmarking environment and Ollama."""

import base64
import csv
import hashlib
import json
import sys

import pytest

from browserops_agent import trace
from evals.miniwob import (
    audit29,
    panels28,
    panels29,
    report,
    run,
    run29,
    vision28,
    vision29,
)

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
SHA = hashlib.sha256(PNG).hexdigest()
PAGE = "[7] button 'Red', clickable\n[8] button 'Blue', clickable"
VISION = dict(
    image_sha256=SHA,
    vision_input_tokens=13,
    vision_output_tokens=3,
    vision_reply=json.dumps(dict(observation="Colour", answer="Blue", target="7")),
)
GEOMETRY = dict(centres_xy={"7": [1, 2], "8": [3, 4]}, swatches_rgb={}, repeated_tiles=[])
STEP = dict(
    phase="reactive",
    memory_size=0,
    page=PAGE,
    command="click('8')",
    input_tokens=12,
    output_tokens=3,
    model_call=True,
    reply=json.dumps(dict(plan=[dict(action="click", target="8", text="")])),
    plan_index=0,
    limit=1,
    points={},
    scope={"click": ["8"]},
    action_error=False,
)


def study(tmp_path, monkeypatch, mutation=""):
    for panel, strategies in panels29.ARMS.items():
        case = dict(task=panel, seed=100, group="visual" if panel == "visual29" else "other")
        monkeypatch.setitem(panels29.PANELS, panel, [case])
        for arm in strategies:
            primary = arm == audit29.REFERENCE
            visual = panel == "visual29" and arm != "novision29"
            directory = tmp_path / panel / arm
            journal = trace.RunJournal(directory)
            run29.store_frame(directory, PNG)
            protocol = dict(
                panel=panel,
                strategy=arm,
                cases=[case],
                files=run29.sources(),
                controller_files=run29.controller_sources(arm),
                todo=run29.todo_sources(panel),
                html_sha256=run.HTML,
                commit=run.COMMIT,
                chromium="test",
                vision_model=vision28.MODEL,
                vision_digest="a" * 64,
                vision_limit=vision28.MAX_FRAMES,
                budgets={s: panels29.budget(s) for s in panels29.STRATEGIES},
            )
            fault = mutation if primary and panel == "visual29" else ""
            if fault == "controller":
                protocol["controller_files"] = {}
            if fault == "weights":
                protocol["vision_digest"] = "c" * 64
            if fault == "workers":
                protocol["workers"] = 1
            checksum = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
            journal.append(
                "run_started",
                dict(**protocol, model="model", digest="b" * 64, protocol_sha256=checksum),
            )
            step: dict = dict(STEP)
            if visual:
                step.update(VISION)
            if visual and primary:
                hint = vision29.ground("choose", PAGE, GEOMETRY, step["vision_reply"])
                step.update(raw_image_sha256=SHA, visual_geometry=GEOMETRY, visual_hint=hint)
                if fault == "hint":
                    hint["target"] = "7"
            if fault == "goal":
                goal = "other"
            else:
                goal = "=choose"
            if fault == "page":
                step["page"] += "\nStaticText 'extra'"
            if fault == "budget":
                steps = [step] + [STEP] * 14
            else:
                steps = [step] + [STEP] * (6 if primary else 0)
            journal.append(
                "episode",
                dict(
                    **case,
                    goal=goal,
                    outcome="success",
                    reward=1.0,
                    raw_reward=1.0 if primary else 0.5,
                    elapsed_s=1.5,
                    steps=steps,
                    truncated=False,
                    terminated=True,
                    initial_image_sha256=SHA,
                ),
            )
            journal.append("run_finished", dict(episodes=1))
            image = dict(task=panel, seed=100, sha256=SHA)
            frame = dict(image, step=1)
            trace.write_json(
                directory / "replay.json",
                dict(
                    model="model",
                    strategy=arm,
                    panel=panel,
                    chromium="test",
                    protocol_sha256=checksum,
                    journal_sha256=journal.last_sha256,
                    episodes=1,
                    exact_matches=1,
                    matching_verdicts=1,
                    successes=1,
                    initial_checks=[image],
                    image_checks=[frame] if visual else [],
                    raw_image_checks=[frame] if visual and primary else [],
                    mismatches=[],
                ),
            )
    return tmp_path


def test_paired_costs_and_exports(tmp_path, monkeypatch):
    root = study(tmp_path, monkeypatch)
    output, table = tmp_path / "report.json", tmp_path / "pairs.csv"
    monkeypatch.setattr(
        sys, "argv", ["audit", str(root), "--output", str(output), "--csv", str(table)]
    )
    audit29.main()
    result = json.loads(output.read_text())
    totals = result["totals"]
    assert (
        totals["episodes"]
        == totals["matching_initial_images"]
        == sum(map(len, panels29.ARMS.values()))
    )
    assert totals["full_credit"] == totals["full_credit_over_six_actions"] == 3
    assert totals["matching_images"] == 2 and totals["matching_raw_images"] == 1
    assert totals["visual_group_without_vision"] == 1
    for section in result["panels"].values():
        assert all(
            (p["a_only"], p["b_only"], p["delta_pp"]) == (0, 1, 100) for p in section["pairs"]
        )
    arm = result["panels"]["visual29"]["arms"]["grounded29"]
    assert arm["total_input_tokens"] == 97 and arm["total_output_tokens"] == 24
    assert arm["model_calls"] == arm["executed_actions"] == 7
    assert arm["total_calls"] == 8 and arm["label_rebindings"] == 1
    with table.open(encoding="utf-8-sig") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == 3 and rows[0]["goal"] == "'=choose"
    assert rows[0]["tools29_full_credit"] == ""
    with pytest.raises(SystemExit):
        audit29.main()


@pytest.mark.parametrize(
    "fault", ["goal", "page", "hint", "weights", "controller", "workers", "budget"]
)
def test_changed_inputs(tmp_path, monkeypatch, fault):
    root = study(tmp_path, monkeypatch, fault)
    with pytest.raises(ValueError):
        audit29.audit(root)


@pytest.mark.parametrize("key", ["initial_checks", "raw_image_checks", "image_checks"])
def test_all_frame_streams_checked(tmp_path, monkeypatch, key):
    root = study(tmp_path, monkeypatch)
    path = root / "visual29" / "grounded29" / "replay.json"
    original = json.loads(path.read_text())
    for invalid in [[], original[key] * 2, [original[key][0] | {"sha256": "d" * 64}]]:
        trace.write_json(path, original | {key: invalid})
        with pytest.raises(ValueError):
            audit29.audit(root)


def test_replay_render_drift_preserves_verdict(tmp_path, monkeypatch):
    root = study(tmp_path, monkeypatch)
    path = root / "visual29" / "grounded29" / "replay.json"
    data = json.loads(path.read_text())
    verdict = dict(reward=1.0, raw_reward=1.0, terminated=True, truncated=False, success=True)
    data["exact_matches"] = 0
    data["raw_image_checks"][0]["sha256"] = "d" * 64
    data["mismatches"] = [
        dict(
            task="visual29",
            seed=100,
            expected=verdict,
            actual=verdict,
            differences=["raw_pixels:1"],
        )
    ]
    trace.write_json(path, data)
    arm = audit29.audit(root)["panels"]["visual29"]["arms"]["grounded29"]
    assert arm["exact_matches"] == arm["matching_raw_images"] == 0
    assert arm["matching_verdicts"] == arm["matching_images"] == 1


def test_no_initial_png_substitution_even_in_text_arm(tmp_path, monkeypatch):
    root = study(tmp_path, monkeypatch)
    (root / "visual29" / "novision29" / "images" / f"{SHA}.png").write_bytes(b"changed")
    with pytest.raises(ValueError, match="wrong PNG"):
        audit29.audit(root)


@pytest.mark.parametrize(
    ("arm", "change"),
    [
        ("novision29", VISION),
        ("novision29", {"points": {"7": {"part0": {"xy": [4, 8]}}}}),
        ("tools29", {"subgoal": {"entry": "test"}}),
        ("tools29", {"memory_size": 1, "memory": ["test"]}),
        ("long28", {"visual_cache_hit": True}),
        ("grounded29", {"model_call": False}),
        ("grounded29", {"command": "click('7')"}),
        ("long28", {"vision_error": "invalid_visual_response"}),
        ("long28", {"vision_reply": "{}"}),
    ],
)
def test_visual_evidence_requires_calls(tmp_path, arm, change):
    run29.store_frame(tmp_path, PNG)
    row = dict(
        task="task",
        seed=1,
        group="visual",
        goal="choose",
        outcome="success",
        reward=1,
        raw_reward=1,
        terminated=True,
        truncated=False,
        elapsed_s=1,
        initial_image_sha256=SHA,
        steps=[STEP | change],
    )
    episode = report.Episode.model_validate(row)
    with pytest.raises(ValueError):
        audit29.check_case(tmp_path, arm, row, episode)


def test_fresh_study_cannot_reuse_past_task(tmp_path, monkeypatch):
    monkeypatch.setitem(panels29.PANELS, "fresh29", panels28.PANELS["fresh28"])
    with pytest.raises(ValueError, match="overlaps"):
        audit29.audit(tmp_path)


def test_zero_step_needs_independent_confirmation():
    goal = 'Scroll to the bottom of the textarea, enter the name "X" then press "Agree"'
    page = "[15] textbox '' value='lorem ipsum', disabled=True"
    reference = goal, page, "a" * 64
    observed = goal, None, "a" * 64
    row = dict(outcome="no_actions", steps=0, model_calls=0, vision_calls=0, full_credit=False)
    repeat = dict(goal=goal, page=page, initial_image_sha256=reference[-1], points={}, scope={})
    audit29.verify_empty_domain(reference, observed, row, repeat)
    for issue in (dict(page="wrong"), dict(initial_image_sha256="b" * 64), dict(points={"15": {}})):
        with pytest.raises(ValueError):
            audit29.verify_empty_domain(reference, observed, row, repeat | issue)
    with pytest.raises(ValueError):
        audit29.verify_empty_domain(reference, observed, row | {"steps": 1}, repeat)
    with pytest.raises(ValueError):
        audit29.verify_empty_domain(reference, (goal, "bad", reference[2]), row, repeat)
