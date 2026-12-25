from evals.miniwob import blind32, held32, panels32, supp32


def test_fresh_templates_and_separate_hash_domain():
    seen = {
        r["task"]
        for study in (
            panels32.panels26.PANELS,
            panels32.panels28.PANELS,
            panels32.panels29.PANELS,
            panels32.panels31.CASES,
            panels32.CASES,
            held32.CASES,
        )
        for rows in study.values()
        for r in rows
    }
    seen.update(
        c["task"] for c in panels32.hold30.HOLDOUT + panels32.panels30.NEW + panels32.screen31.FRESH
    )
    fresh = {r["task"] for r in blind32.CASES}
    assert not fresh & seen
    assert len(fresh) == 6
    assert len({(r["task"], r["seed"]) for r in blind32.CASES}) == 12
    original = supp32.sources()
    with blind32.registration():
        assert set(held32.CASES) == {"blind"}
        assert held32.ARMS["blind"] == ("hybrid32", "grounded32")
        assert set(supp32.sources()) - set(original) == {"blind32.py"}
    assert supp32.sources() == original
    assert set(held32.CASES) == {"repair", "seeds"}
