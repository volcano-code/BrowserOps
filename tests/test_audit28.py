"""Only synthetic traces. No browser process, inference, or benchmark installation."""

import base64
import hashlib
import json
import sys

import pytest

from browserops_agent import trace
from evals.miniwob import audit28, panels26, panels28, replay, run, run28, vision28

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
IMAGE = hashlib.sha256(PNG).hexdigest()
CLICK = {"action": "click", "target": "7", "text": ""}
STEP = {
    "page": "[7] button 'Go'",
    "input_tokens": 12,
    "output_tokens": 3,
    "model_call": True,
    "plan_index": 0,
    "command": "click('7')",
    "reply": json.dumps({"plan": [CLICK]}),
    "action_error": False,
}
OBS = dict(memory_size=0, phase="take_action")
VISION = dict(
    image_sha256=IMAGE,
    vision_input_tokens=10,
    vision_output_tokens=3,
    vision_reply=json.dumps({"observation": "a blue square", "answer": "", "target": "7"}),
)


def synthetic_study(tmp_path, monkeypatch, changed_panel=""):
    """Each control gets partial credit; the reference needs seven *dispatches*."""
    for panel, strategies in panels28.ARMS.items():
        case = {"task": panel, "seed": 123, "group": "synthetic"}
        monkeypatch.setitem(panels28.PANELS, panel, [case])
        for strategy in strategies:
            directory = tmp_path / panel / strategy
            journal = trace.RunJournal(directory)
            protocol = dict(
                panel=panel,
                strategy=strategy,
                cases=[case],
                commit=run.COMMIT,
                html_sha256=run.HTML,
                files=run28.sources(),
                workers=4,
                python="test",
                chromium="test",
                packages={},
                ollama="local",
                vision_model=vision28.MODEL,
                vision_limit=vision28.MAX_FRAMES,
                budgets={s: panels28.budget(s) for s in panels28.STRATEGIES},
                vision_digest=("d" if changed_panel == panel else "c") * 64,
            )
            checksum = hashlib.sha256(trace.canonical_json(protocol).encode()).hexdigest()
            journal.append(
                "run_started",
                dict(**protocol, model="controller", digest="b" * 64, protocol_sha256=checksum),
            )
            visual = panel != "journey28" and strategy not in {"adaptive", "no_vision28"}
            if visual:
                (directory / "images").mkdir()
                (directory / "images" / (IMAGE + ".png")).write_bytes(PNG)
            step = STEP if strategy == "adaptive" else STEP | OBS
            if strategy == "no_plan28":
                step = step | {"phase": "reactive"}
            long = strategy == "long28"
            steps = [step | (VISION if visual else {})]
            if long:
                steps.extend([step | {"memory_size": 1}] * 6)
            result = dict(
                reward=1.0, raw_reward=1.0 if long else 0.5, terminated=True, truncated=False
            )
            journal.append(
                "episode",
                dict(**case, **result, goal="go", steps=steps, elapsed_s=1.0, outcome="success"),
            )
            journal.append("run_finished", {"episodes": 1})
            trace.write_json(
                directory / "replay.json",
                dict(
                    panel=panel,
                    strategy=strategy,
                    model="controller",
                    chromium="test",
                    journal_sha256=journal.last_sha256,
                    protocol_sha256=checksum,
                    episodes=1,
                    successes=1,
                    matching_verdicts=1,
                    exact_matches=1,
                    image_checks=[dict(task=panel, seed=123, step=1, sha256=IMAGE)]
                    if visual
                    else [],
                    mismatches=[],
                ),
            )
    return tmp_path


@pytest.fixture
def study(tmp_path, monkeypatch):
    return synthetic_study(tmp_path, monkeypatch)


def test_paired_controls_and_costs(study, monkeypatch):
    output = study / "audit.json"
    monkeypatch.setattr(sys, "argv", ["audit", str(study), "--output", str(output)])
    audit28.main()
    data = json.loads(output.read_text())
    count = sum(map(len, panels28.ARMS.values()))
    assert data["totals"]["episodes"] == data["totals"]["exact_matches"] == count
    assert data["totals"]["full_credit_over_six_actions"] == len(panels28.ARMS)
    for panel, expected in panels28.ARMS.items():
        section = data["panels"][panel]
        assert {p["control"] for p in section["pairs"]} == set(expected) - {"long28"}
        for pair in section["pairs"]:
            assert (pair["a_only"], pair["b_only"], pair["delta_pp"]) == (0, 1, 100.0)
            assert pair["delta_model_calls"] == 6
            assert pair["delta_executed_actions"] == 6
        long = section["arms"]["long28"]
        assert long["memory_peak"] == 1 and long["full_credit_over_six_actions"] == 1
        assert long["model_calls"] == 7
        assert long["total_calls"] == 7 + int(panel != "journey28")
        assert long["vision_input_tokens"] == (0 if panel == "journey28" else 10)
        assert long["input_tokens"] == 84
        assert long["total_input_tokens"] == 84 + long["vision_input_tokens"]
        assert long["long_full_cases"][0]["actions"] == 7
        assert section["arms"]["adaptive"]["partial_credit"] == 1
    with pytest.raises(SystemExit):
        audit28.main()


@pytest.mark.parametrize("mutation", ["missing", "image", "replay", "source", "unplanned"])
def test_incomplete_or_tampered_study(study, monkeypatch, mutation):
    directory = study / "diagnostic28" / "long28"
    if mutation == "missing":
        (directory / "events.jsonl").unlink()
    if mutation == "image":
        (directory / "images" / (IMAGE + ".png")).write_bytes(PNG + b"extra")
    if mutation == "replay":
        path = directory / "replay.json"
        trace.write_json(path, json.loads(path.read_text()) | {"exact_matches": 0})
    if mutation == "source":
        monkeypatch.setattr(run28, "sources", lambda: {})
    if mutation == "unplanned":
        path = study / "fresh28" / "no_plan28"
        path.mkdir()
        (path / "events.jsonl").touch()
    with pytest.raises(ValueError):
        audit28.audit(study)


def test_detect_weight_mismatch_across_panels(tmp_path, monkeypatch):
    directory = synthetic_study(tmp_path, monkeypatch, "journey28")
    with pytest.raises(ValueError, match="unpaired controller or vision weights"):
        audit28.audit(directory)


def test_detect_fresh_overlap(tmp_path, monkeypatch):
    monkeypatch.setitem(panels28.PANELS, "fresh28", panels26.PANELS["transfer"])
    with pytest.raises(ValueError, match="overlaps"):
        audit28.audit(tmp_path)


def test_vision_errors_preserve_unknown_tokens(tmp_path):
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    (image_dir / (IMAGE + ".png")).write_bytes(PNG)
    step = STEP | OBS | dict(vision_error="timeout", image_sha256=IMAGE)
    report = audit28.observations(tmp_path, "long28", [{"steps": [step, STEP | OBS | VISION]}])
    assert report["vision_calls"] == 2 and report["vision_errors"] == 1
    assert report["distinct_images"] == 1 and report["vision_episodes"] == 1
    assert report["vision_input_tokens"] is None and report["vision_output_tokens"] is None


@pytest.mark.parametrize(
    "strategy,change",
    [
        ("adaptive", VISION),
        ("no_vision28", VISION),
        ("no_memory28", {"memory_size": 1}),
        ("no_memory28", {"memory": ["prior page"]}),
        ("no_vision28", {"visual_cache_hit": True}),
        ("no_plan28", {"phase": "resolve"}),
        ("no_plan28", {"phase": "reactive", "milestones": ["advance"]}),
        ("long28", {"memory_size": False}),
        ("long28", {"phase": ""}),
        ("long28", {"vision_input_tokens": 1}),
        ("long28", {"vision_reply": "no image"}),
        ("long28", {"image_sha256": IMAGE}),
        ("long28", VISION | {"vision_output_tokens": -1}),
        ("long28", VISION | {"model_call": False}),
    ],
)
def test_ablation_contracts(strategy, change):
    with pytest.raises(ValueError):
        audit28.check_step(STEP | OBS | change, strategy)


def test_decision_budget_and_real_action_count(tmp_path):
    for strategy in panels28.STRATEGIES:
        n = panels28.budget(strategy)
        assert len(replay.checked_steps({"steps": [STEP] * n}, strategy)) == n
        with pytest.raises(ValueError, match="step count"):
            replay.checked_steps({"steps": [STEP] * (n + 1)}, strategy)
    with pytest.raises(ValueError, match="step count"):
        replay.checked_steps({"steps": [STEP] * 7}, "full")
    blocked = OBS | {"model_call": True, "error": "invalid_plan"}
    record = audit28.observations(tmp_path, "long28", [{"steps": [blocked] + [STEP | OBS] * 6}])
    assert record["episodes_over_six_slots"] == 1 and record["episodes_over_six_actions"] == 0


def test_replay_checks_skipped_prefix_and_registered_panels():
    page = "[3] textbox '' value='Blue'\n" + STEP["page"]
    plan = json.dumps({"plan": [{"action": "fill", "target": "3", "text": "Blue"}, CLICK]})
    skip = dict(
        page=page,
        reply=plan,
        model_call=True,
        plan_index=0,
        skipped=True,
        verify="already_satisfied",
    )
    suffix = STEP | dict(page=page, reply=plan, model_call=False, plan_index=1)
    assert replay.checked_steps({"steps": [skip, suffix]}, "long28") == [None, ("click('7')", "7")]
    with pytest.raises(ValueError):
        replay.checked_steps({"steps": [skip, suffix | {"page": STEP["page"]}]}, "long28")
    for panel, allowed in panels28.ARMS.items():
        for strategy in panels28.STRATEGIES:
            header = dict(panel=panel, strategy=strategy, cases=panels28.PANELS[panel])
            if strategy in allowed:
                assert replay.journal_strategy(header) == strategy
            else:
                with pytest.raises(ValueError):
                    replay.journal_strategy(header)


def test_synthetic_journey_replay_closes_on_exception(monkeypatch):
    from evals.miniwob import journey28

    class Env:
        closed = False

        def close(self):
            self.closed = True

    env = Env()
    monkeypatch.setattr(journey28, "make", lambda name: (env, None))
    with pytest.raises(ValueError):
        replay.episode(("unused", dict(task="journey-stock", steps=[STEP] * 15), "long28"))
    assert env.closed


def test_invalid_visual_target_and_per_episode_limit(tmp_path):
    step = STEP | OBS | VISION
    invalid = step | {"vision_reply": json.dumps({"observation": "", "answer": "", "target": "99"})}
    with pytest.raises(ValueError, match="unbound"):
        audit28.check_step(invalid, "long28")
    with pytest.raises(ValueError, match="vision request limit"):
        audit28.observations(tmp_path, "long28", [{"steps": [step] * (vision28.MAX_FRAMES + 1)}])


def test_partial_credit_after_seven_commands_is_not_long_success(tmp_path):
    row = dict(
        task="demo",
        seed=1,
        group="test",
        goal="go",
        steps=[STEP | OBS] * 7,
        raw_reward=0.25,
        reward=1.0,
        outcome="success",
        terminated=True,
        truncated=False,
        elapsed_s=0.0,
    )
    record = audit28.observations(tmp_path, "long28", [row])
    assert record["episodes_over_six_actions"] == 1
    assert record["full_credit_over_six_actions"] == 0 and record["long_full_cases"] == []


def test_visual_cache_is_episode_local_and_not_a_request(tmp_path):
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    (image_dir / (IMAGE + ".png")).write_bytes(PNG)
    image = STEP | OBS | VISION
    reuse = STEP | OBS | {"visual_cache_hit": True}
    metrics = audit28.observations(tmp_path, "long28", [{"steps": [image, reuse]}])
    assert metrics["vision_calls"] == 1 and metrics["visual_cache_hits"] == 1
    with pytest.raises(ValueError, match="cache hit"):
        audit28.observations(tmp_path, "long28", [{"steps": [image]}, {"steps": [reuse]}])
