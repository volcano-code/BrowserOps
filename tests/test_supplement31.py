import subprocess
import sys

import pytest

from evals.miniwob import diag31, follow31, supplement31


@pytest.mark.parametrize(
    "panel,arm,runner",
    [("ui_new", "plan31", diag31), ("external31", "research31", follow31)],
)
def test_replay_starts_in_fresh_process(tmp_path, monkeypatch, panel, arm, runner):
    directory = tmp_path / "study"
    calls = []
    monkeypatch.setattr(supplement31.run, "html_url", lambda root: root.as_uri())
    monkeypatch.setattr(runner, "execute", lambda *args: calls.append(args))
    monkeypatch.setattr(subprocess, "run", lambda cmd, check: calls.append((cmd, check)))
    supplement31.evaluate(tmp_path, directory, panel, arm)
    assert calls == [
        (tmp_path.as_uri(), directory, panel, arm),
        (
            [
                sys.executable,
                "-m",
                runner.__name__,
                str(directory),
                "--root",
                str(tmp_path),
                "--replay",
            ],
            True,
        ),
    ]


def test_follow_up_protects_primary_and_completed_runs(tmp_path):
    with pytest.raises(ValueError, match="unregistered"):
        supplement31.evaluate(tmp_path, tmp_path / "trial", "ui_repair", "plan31")
    with pytest.raises(FileExistsError):
        supplement31.evaluate(tmp_path, tmp_path, "ui_new", "plan31")
