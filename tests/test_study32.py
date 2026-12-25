from pathlib import Path

from evals.miniwob import study32


def test_registry_covers_every_pair_and_uses_the_matching_interpreter():
    def jobs(stage):
        return list(study32.commands(stage, Path("my out"), Path("my root"), "live python"))

    for stage, count in (("primary", 18), ("repair", 3), ("blind", 3), ("native", 6)):
        commands = jobs(stage)
        assert len(commands) == count * 2
        assert len({tuple(command) for command in commands}) == len(commands)
        for run, replay in zip(commands[::2], commands[1::2], strict=True):
            assert run[0] == replay[0]
            assert (run[0] == "live python") == (stage == "native")
            assert ("my root" in run and "my root" in replay) == (stage != "native")
            assert run[3] == replay[3]
            if stage == "blind":
                assert run + ["--replay"] == replay
    assert len(jobs("audit")) == 4
    assert all("--root" not in cmd for cmd in jobs("audit"))


def test_extra_baseline_cannot_change_the_original_registries():
    from evals.miniwob import baseline32, blind32, panels32, run32

    before = run32.sources("unseen", "plan31")
    with baseline32.registration():
        assert panels32.ARMS == {"blind": ("plan31",)}
        assert panels32.cases("blind") == blind32.CASES
        assert set(run32.sources("blind", "plan31")) - set(before) == {
            "blind32.py",
            "baseline32.py",
        }
    assert "blind" not in panels32.CASES
    assert "blind" not in panels32.ARMS
    assert before == run32.sources("unseen", "plan31")
