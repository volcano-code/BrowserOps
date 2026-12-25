"""R30 journal and replay integrity tests on synthetic images, without a browser."""

import io
import json

import pytest
from PIL import Image

from browserops_agent import trace
from evals.miniwob import replay30 as r
from evals.miniwob import run29

PAGE = "[1] button 'Proceed', clickable"
CMD = "click('1')"
CASE = dict(task="synthetic", seed=95, group="test")


class Fake:
    def __init__(self, row):
        self.row = row
        self.i = 0

    def observation(self):
        return dict(goal=self.row["goal"], frame=self.row["frames"][self.i], last_action_error="")

    def reset(self, *, seed):
        assert seed == CASE["seed"]
        return self.observation(), {}

    def step(self, cmd):
        assert cmd == CMD
        self.i += 1
        return self.observation(), 1, True, False, dict(task_info={"RAW_REWARD_GLOBAL": 1})

    def audit(self):
        return {"observed": self.i}


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(r.run30, "frame", lambda obs, flat: obs["frame"])
    monkeypatch.setattr(r.planner26, "observe", lambda obs, flat: (obs["frame"]["page"], ["1"]))
    monkeypatch.setattr(r.actions29, "locations", lambda *args: {})

    def img(c):
        buf = io.BytesIO()
        Image.new("RGB", (16, 16), c).save(buf, format="PNG")
        return run29.store_frame(tmp_path, buf.getvalue())

    before = img("red")
    after = img("blue")
    goal = "Click Proceed."
    options = r.agent30.State(r.agent30.Ledger(True)).choices({}, PAGE, goal, before, 14)
    step = dict(
        page=PAGE,
        options=options,
        memory={},
        feedback="",
        command=CMD,
        model_call=True,
        plan_index=0,
        input_tokens=1,
        output_tokens=1,
        reply='{"choice":"1","text":""}',
        action_error=False,
    )
    return dict(
        **CASE,
        goal=goal,
        reward=1.0,
        raw_reward=1,
        terminated=True,
        truncated=False,
        outcome="success",
        elapsed_s=1.0,
        initial_image_sha256=before,
        frames=[
            dict(page=PAGE, image=before, command=None),
            dict(page="done", image=after, command=CMD),
        ],
        steps=[step],
    )


@pytest.mark.parametrize("strategy", ["grounded29", "agent30", "stateless30"])
def test_rebind_live_response_and_compare_final_image(sample, tmp_path, strategy):
    if strategy == "grounded29":
        sample["steps"][0].update(
            points={},
            scope={"click": ["1"]},
            limit=1,
            reply='{"plan":[{"action":"click","target":"1","text":""}]}',
        )
    r.validate(tmp_path, sample, strategy)
    result = r.replay(Fake(sample), sample, None, strategy)
    assert result["verdict_match"] and not result["differences"]
    assert len(result["frames"]) == 2
    result["frames"][-1]["image"] = "0" * 64
    assert r.compare(sample, result)["differences"] == ["frames:1"]


def test_unbound_option_is_never_dispatched(sample):
    env = Fake(sample)
    s = sample["steps"][0]
    s["command"] = s["options"]["1"]["commands"][0] = sample["frames"][1]["command"] = "click('9')"
    result = r.replay(env, sample, None, "agent30")
    assert env.i == 0 and "choices_changed:0" in result["differences"]


def test_stale_frame_halts_even_on_same_text(sample):
    from copy import deepcopy

    env = Fake(deepcopy(sample))
    env.row["frames"][0]["image"] = "0" * 64
    result = r.replay(env, sample, None, "agent30")
    assert env.i == 0 and "frame_changed:0" in result["differences"]


def test_zero_step_and_cross_site_host(sample, tmp_path):
    sample.update(
        steps=[],
        frames=sample["frames"][:1],
        reward=0,
        raw_reward=None,
        terminated=False,
        outcome="no_targets",
        host={"observed": 0},
    )
    r.validate(tmp_path, sample, "grounded29")
    result = r.replay(Fake(sample), sample, None, "grounded29")
    assert len(result["frames"]) == 1 and not result["differences"]
    sample["host"] = {"observed": 1}
    assert r.compare(sample, result)["differences"] == ["host"]


@pytest.mark.parametrize("fault", ["frame", "image", "command", "proposal", "ledger"])
def test_detect_altered_steps(sample, tmp_path, fault):
    step = sample["steps"][0]
    if fault == "frame":
        sample["frames"][0]["page"] = "redacted"
    if fault == "image":
        digest = sample["frames"][0]["image"]
        (tmp_path / "images" / f"{digest}.png").write_bytes(b"bad")
    if fault == "command":
        sample["frames"][1]["command"] = "click('0')"
    if fault == "proposal":
        step["reply"] = '{"choice":"stop","text":""}'
    if fault == "ledger":
        step["memory"] = {"x": "x"}
    with pytest.raises(ValueError):
        r.validate(tmp_path, sample, "stateless30")


def test_offline_recalculation_of_counters(tmp_path, sample, monkeypatch):
    monkeypatch.setattr(r.panels30, "cases", lambda _: [CASE])
    header = dict(
        panel="history30",
        strategy="agent30",
        cases=[CASE],
        files=r.run30.sources("history30", "agent30"),
        chromium="test",
        workers=1,
        limit=14,
        commit=r.run.COMMIT,
        html_sha256=r.run.HTML,
        vision_model=r.vision28.MODEL,
        vision_digest="0" * 64,
        vision_limit=r.vision28.MAX_FRAMES,
    )
    header.update(protocol_sha256=r.sha(header), model="test", digest="f" * 64)
    journal = trace.RunJournal(tmp_path)
    journal.append("run_started", header)
    journal.append("episode", sample)
    journal.append("run_finished", {"episodes": 1})
    result = r.replay(Fake(sample), sample, None, "agent30")
    summary = r.summary(header, journal.last_sha256, [sample], [result])
    path = tmp_path / "replay.json"
    trace.write_json(path, summary)
    assert r.verify(tmp_path)["exact_matches"] == 1
    changed = json.loads(path.read_text())
    changed["cases"][0]["actual"]["raw_reward"] = 0
    trace.write_json(path, changed)
    with pytest.raises(ValueError):
        r.verify(tmp_path)
