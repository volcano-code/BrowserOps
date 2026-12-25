"""In-memory public form and image fixtures. No model, external sites or browser binaries."""

import io
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from PIL import Image

from evals.miniwob import uirun33 as ui

CASE = {"task": "fake", "seed": 8, "group": "form"}


class Form:
    closed = False
    goal = "Open notes."
    start = "[1] button 'Notes', clickable"

    def obs(self, tree):
        return dict(
            goal=self.goal,
            axtree_object=tree,
            screenshot=SimpleNamespace(shape=[120, 180]),
            extra_element_properties={"1": {"visibility": 1}},
            last_action_error="",
        )

    def reset(self, *, seed):
        return self.obs(self.start), {}

    def step(self, cmd):
        assert cmd == "click('1')"
        return (
            self.obs("StaticText 'Finished'"),
            1,
            True,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": 1}},
        )

    def close(self):
        self.closed = True


@pytest.fixture
def form(monkeypatch):
    f = Form()
    buf = io.BytesIO()
    Image.new("RGB", (180, 120)).save(buf, format="PNG")
    monkeypatch.setattr(ui.run, "html_url", lambda root: "test")
    monkeypatch.setattr(ui.run29, "environment", lambda url, task: (f, lambda text, **kw: text))
    monkeypatch.setattr(ui.run30.vision28, "frame", lambda obs, ids: (buf.getvalue(), {}))
    return f


def choose(req, stage, at, feedback):
    assert (stage, at, feedback) == ("ui", 0, "")
    assert "fake" not in str(req.messages)
    result: dict = dict(next="Open notes", option="1", text="")
    if "plan" in req.response_schema["properties"]:
        result.update(plan=[], expect="change")
    return result


@pytest.mark.parametrize("arm", ui.ARMS)
def test_ask_transcript_and_replay(tmp_path, form, arm):
    row = ui.execute(tmp_path, tmp_path, CASE, arm, choose)
    assert form.closed and row["outcome"] == "success"
    row = json.loads(json.dumps(row))
    ui.verify(tmp_path, row, arm)
    ui.verify(tmp_path, row, arm, choose)
    assert ui.replay(tmp_path, row, arm)["verdict_match"]
    for field in ("reply", "request_sha256", "verify", "page", "command"):
        bad = deepcopy(row)
        bad["steps"][0][field] = "{}"
        with pytest.raises(ValueError):
            ui.verify(tmp_path, bad, arm, choose)
    with pytest.raises(ValueError):
        ui.verify(tmp_path, row, arm, lambda *a: dict(choose(*a), option="stop"))
    next((tmp_path / "images").iterdir()).write_bytes(b"changed")
    with pytest.raises(ValueError):
        ui.verify(tmp_path, row, arm)


@pytest.mark.parametrize("reason", ["guard_stop", "model_stop", "no_actions"])
def test_stop_without_external_effects(tmp_path, form, reason):
    if reason == "no_actions":
        form.start = "StaticText 'No choices'"

    def ask(*a):
        return dict(choose(*a), option="stop" if reason == "model_stop" else "bogus")

    row = ui.execute(tmp_path, tmp_path, CASE, "surface33", ask)
    assert row["outcome"] == reason and len(row["frames"]) == 1
    ui.verify(tmp_path, row, "surface33", ask)
    assert ui.replay(tmp_path, row, "surface33")["verdict_match"]


def test_propagate_error_without_leaking_env(tmp_path, form):
    def fail(*_):
        raise TimeoutError

    with pytest.raises(TimeoutError):
        ui.execute(tmp_path, tmp_path, CASE, "surface33", fail)
    assert form.closed
