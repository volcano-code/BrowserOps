"""Synthetic fixtures for replay-only relevance checks, separate from browser scores."""

import json

import pytest

from evals.miniwob import precheck34, role34, rolecheck34, rolemodel34


def test_shuffling_preserves_a_bijection_and_never_exposes_a_label():
    offers = {f"url{i}": f"title {i}" for i in range(10)}
    mapping = rolemodel34.blinded(offers, 7)
    assert set(mapping.values()) == set(offers)
    assert mapping == rolemodel34.blinded(offers, 7) != rolemodel34.blinded(offers, 8)
    _, _, _, keys, request = next(rolemodel34.jobs(None, "synthetic"))
    prompt = json.loads(request.messages[-1]["content"])
    assert set(prompt) == {"task", "titles"}
    assert list(prompt["titles"]) == list(keys)
    assert all(isinstance(s, str) for s in prompt["titles"].values())


def test_supplement_cannot_invent_products():
    with pytest.raises(ValueError):
        rolemodel34.compare(["new"], ["a"], {"a"})
    with pytest.raises(ValueError):
        role34.screen("device", [], ["fabricated"])
    with pytest.raises(ValueError):
        role34.screen("device", [dict(title="device", url="a")], ["a", "a"])


def test_type_guard_is_directional():
    offers = [
        dict(title="Camera bundled with a pouch", url="device"),
        dict(title="Replacement pouch for camera", url="pouch"),
    ]

    def judge(req, stage, step, feedback):
        data = json.loads(req.messages[-1]["content"])
        assert stage == "role" and step == 12
        accessory = "pouch" in data["task"]
        return {
            k: title.startswith("Replacement") == accessory for k, title in data["titles"].items()
        }

    for seed in (1, 34, 126):
        assert precheck34.review(
            "Find all offers for a camera", offers, ["pouch", "device"], judge, step=12, seed=seed
        ) == (["device"], ["pouch"])
        assert precheck34.review(
            "Find all offers for a pouch for the camera",
            offers,
            ["pouch", "device"],
            judge,
            step=12,
            seed=seed,
        ) == (["pouch"], ["device"])


def test_incomplete_or_unbound_role_decisions_stop_the_submit():
    offers = [dict(title="Camera", url="a")]
    for reply in ({}, {"c1": "true"}, {"c1": True, "c2": False}):
        with pytest.raises(ValueError, match="ambiguous"):
            precheck34.review(
                "Camera", offers, ["a"], lambda *_, result=reply: result, step=1, seed=2
            )
    with pytest.raises(ValueError, match="visited"):
        precheck34.review("Camera", offers, ["b"], None, step=1, seed=2)
    assert precheck34.review("Camera", offers, [], None, step=1, seed=2) == ([], [])


def test_lexical_comparator_has_limited_vocabulary():
    # Document the frozen control's singular/plural disagreement. It is excluded
    # from the optional operational precheck, including as a fallback on failure.
    assert role34.role("pouches for cameras", request=True) == "accessory"
    assert role34.role("pouch for cameras", request=True) == "product"


def test_semantic_holdout_counts_true_and_false_rejections():
    row = dict(
        task="Need a camera",
        items=[dict(title="Camera", keep=True), dict(title="Case", keep=False)],
    )
    metrics = rolecheck34.challenge([row])
    assert metrics["passed"] == metrics["dropped_bad"] == metrics["kept_good"] == 1
    with pytest.raises(ValueError):
        rolecheck34.challenge([dict(task="Camera", items=[dict(title="Camera", keep="Yes")])])


def test_evaluate_as_filter_does_not_recover_missing_candidates():
    counts = rolemodel34.compare(["a"], ["a", "z"], {"a", "b"})
    assert not counts["exact"]
    assert counts["kept_good"] == counts["dropped_bad"] == 1
    assert counts["kept_bad"] == counts["dropped_good"] == 0
