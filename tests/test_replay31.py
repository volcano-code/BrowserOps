"""Replay a synthetic R31 study without a browser or model."""

import io
from copy import deepcopy

import pytest
from PIL import Image

from browserops_agent import trace
from evals.miniwob import replay31 as r
from evals.miniwob import run29

PAGE = "[1] button 'Go', clickable"
COMMAND = "click('1')"
CONTROL = r.panels31.CONTROL
PANEL = "workflow31"


class Fake:
    def __init__(self, row):
        self.row = deepcopy(row)
        self.commands = []
        self.error = False

    def obs(self):
        return {
            "goal": self.row["goal"],
            "frame": self.row["frames"][len(self.commands)],
            "last_action_error": self.error,
            "extra_element_properties": {"1": {"visibility": 1}},
        }

    def reset(self, *, seed):
        assert seed == self.row["seed"]
        return self.obs(), {}

    def step(self, cmd):
        self.commands.append(cmd)
        return self.obs(), 1, True, False, {"task_info": {"RAW_REWARD_GLOBAL": 1}}

    def audit(self):
        return self.row["host"]


@pytest.fixture
def row(tmp_path, monkeypatch):
    def save(color):
        buf = io.BytesIO()
        Image.new("RGB", (4, 4), color).save(buf, "PNG")
        return run29.store_frame(tmp_path, buf.getvalue())

    monkeypatch.setattr(r.run30, "frame", lambda obs, flat: obs["frame"])
    a, b = save("white"), save("black")
    return dict(
        **r.panels31.cases(PANEL)[0],
        steps=[
            dict(
                page=PAGE,
                command=COMMAND,
                action_error=False,
                model_call=True,
                options={"1": {"commands": [COMMAND]}},
                reply='{"choice":"1","text":""}',
                input_tokens=2,
                output_tokens=1,
            )
        ],
        frames=[dict(page=PAGE, image=a, command=None), dict(page="end", image=b, command=COMMAND)],
        goal="Click Go.",
        initial_image_sha256=a,
        outcome="success",
        elapsed_s=0.25,
        reward=1.0,
        raw_reward=1,
        terminated=True,
        truncated=False,
    )


@pytest.mark.parametrize(
    "bad",
    [
        "click('2')",
        "click('1'); click('1')",
        "click(1)",
        "click('1', True)",
        "click('1' + '')",
        "click(f'1')",
        "click('1') # comment",
        "fill('1', value='ok')",
        "click(str(1))",
        "press('1', 'Ctrl+W')",
        "mouse_click(32, -1)",
        "mouse_drag_and_drop(1, 2, 3, 5000)",
        "scroll_at(1, 2, False, -100)",
        "choose('1')",
        "goto('1')",
        "fill('1', '" + "x" * 161 + "')",
        "fill('1', 'a\\nb')",
        "click",
        "page.click('1')",
        "(" * 2500,
    ],
)
def test_canonical_dispatch_only(bad):
    with pytest.raises(ValueError):
        r.check_command(bad, PAGE, PANEL)


def test_panel_specific_command_bounds():
    r.check_command("scroll_at(5, 15, 0, -16000)", PAGE, PANEL)
    with pytest.raises(ValueError):
        r.check_command("scroll_at(5, 15, 0, -16000)", PAGE, "mall31")
    page = "[41] textbox 'answer'"
    cmd = "fill('41', '" + "w" * 161 + "')"
    r.check_command(cmd, page, "mall31")
    with pytest.raises(ValueError):
        r.check_command(cmd, page, "transfer31")


@pytest.mark.parametrize("strategy", [CONTROL, "plan31", "react31"])
def test_compare_replay_and_reject_counter_drift(row, tmp_path, strategy):
    r.validate(tmp_path, row, PANEL, strategy)
    case = r.replay(Fake(row), row, None, PANEL, strategy)
    assert case["verdict_match"] and not case["differences"]
    header = dict(model="m", panel=PANEL, strategy=strategy, protocol_sha256="a" * 64, chromium="c")
    assert r.summary(header, "b" * 64, [row], [case])["exact_matches"] == 1
    case["frames"][0]["image"] = "0" * 64
    with pytest.raises(ValueError, match="inconsistent"):
        r.summary(header, "b" * 64, [row], [case])


def test_image_changes_are_reported_not_rejected(row):
    env = Fake(row)
    env.row["frames"][0]["image"] = "a" * 64
    env.row["frames"][1]["page"] = "other"
    env.error = True
    case = r.replay(env, row, None, PANEL, CONTROL)
    assert env.commands == [COMMAND]
    assert case["verdict_match"]
    assert case["differences"] == ["image:0", "text_sha256:1", "action_error:1"]


@pytest.mark.parametrize("fault", ["page", "goal", "visible"])
def test_stop_before_dispatch_on_changed_observation(row, fault):
    env = Fake(row)
    if fault == "visible":
        row["steps"][0]["page"] = "button 'Go', clickable"
    elif fault == "goal":
        env.row["goal"] = "Changed request"
    else:
        env.row["frames"][0]["page"] = "[1] button 'Changed', clickable"
    case = r.replay(env, row, None, PANEL, "plan31")
    assert not env.commands and case["halt"] and not case["verdict_match"]


def test_unexecuted_rejected_and_empty_steps(row, tmp_path):
    step = row["steps"][0]
    rejected = {k: v for k, v in step.items() if k not in {"command", "action_error"}}
    rejected.update(verify="invalid_proposal", reply="{}")
    row["steps"].insert(0, rejected)
    r.validate(tmp_path, row, PANEL, CONTROL)
    env = Fake(row)
    assert r.replay(env, row, None, PANEL, CONTROL)["verdict_match"]
    assert env.commands == [COMMAND]
    row.update(
        frames=row["frames"][:1],
        steps=[],
        outcome="no_actions",
        raw_reward=None,
        reward=0,
        terminated=False,
    )
    env = Fake(row)
    assert r.replay(env, row, None, PANEL, CONTROL)["verdict_match"]
    assert not env.commands


def test_independent_host_check(row):
    row["host"] = {"success": True, "visited_count": 2}
    env = Fake(row)
    env.row["host"]["visited_count"] = 1
    case = r.replay(env, row, None, "mall31", CONTROL)
    assert case["differences"] == ["host"] and not case["verdict_match"]


def test_frozen_source_and_png_hashes(row, tmp_path, monkeypatch):
    cases = [{k: row[k] for k in ("task", "seed", "group")}]
    monkeypatch.setattr(r.panels31, "cases", lambda panel: cases)
    spec = dict(
        study="R31",
        panel=PANEL,
        strategy=CONTROL,
        commit=r.run.COMMIT,
        html_sha256=r.run.HTML,
        cases=cases,
        files=r.run31.sources(PANEL, CONTROL),
        limit=r.panels31.limit(PANEL),
        workers=1,
        vision_model=r.vision28.MODEL,
        vision_limit=r.vision28.MAX_FRAMES,
        vision_digest="1" * 64,
        chromium="1",
    )
    journal = trace.RunJournal(tmp_path)
    journal.append(
        "run_started",
        dict(**spec, model=r.run30.MODEL, digest="2" * 64, protocol_sha256=r.replay30.sha(spec)),
    )
    journal.append("episode", row)
    journal.append("run_finished", {"episodes": 1})
    assert r.read(tmp_path)[2] == [row]
    with monkeypatch.context() as m:
        m.setattr(r.run31, "sources", lambda *args: {})
        with pytest.raises(ValueError, match="source"):
            r.read(tmp_path)
    next((tmp_path / "images").glob("*.png")).write_bytes(b"changed")
    with pytest.raises(ValueError, match="PNG"):
        r.read(tmp_path)
