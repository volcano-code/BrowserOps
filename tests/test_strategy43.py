"""Task-level submission, replay and low-space checks for the local shopping agent."""

from types import SimpleNamespace

import pytest

from browserops_agent import market
from browserops_agent import strategy43 as s
from browserops_demo.market import MarketQuestion
from evals.miniwob import agency43, audit43, run43, shop39, train43

REF = "http://localhost:18081/product/abc"
OTHER = "http://localhost:18082/product/def"


def offer(score, vote="unknown", strong=False, conflict=False):
    return dict(score=score, vote=vote, strong=strong, conflict=conflict)


@pytest.mark.parametrize(
    ("text", "pref"),
    [
        ("Prioritize recall.", "recall"),
        ("Avoid false matches.", "precision"),
        ("Avoid false matches. Recall first.", "balanced"),
        ("Find the identical product.", "balanced"),
    ],
)
def test_preference(text, pref):
    assert s.objective(text) == pref


def test_model_artifact_and_adaptive_rule():
    model = s.load()
    assert model["tree"]["tasks"] == 72
    clear = [offer(0.86), offer(0.25)]
    close = [offer(0.86), offer(0.85)]
    assert s.select(clear, "balanced", model)["rule"] != s.select(close, "balanced", model)["rule"]
    assert s.select(clear, "precision", model)["selected"] == []
    assert s.select(clear, "recall", model)["selected"] == [0]
    assert s.select(close, "recall", model)["selected"] == [0, 1]
    assert not s.select(clear, "recall", model, rescue=False)["selected"]
    assert not s.select([], "recall", model)["selected"]


@pytest.mark.parametrize("rule", list(s.RULES))
def test_never_force_top_or_overrule_explicit_mismatch(rule):
    assert s.choose([offer(0.99, "different"), offer(0.99, conflict=True), offer(0.02)], rule) == []


def test_splits_minimize_set_cost_not_individual_pairs():
    a = dict(required=2, labels=[0, 1], rows=[offer(0.86), offer(0.85)])
    b = dict(required=1, labels=[0], rows=[offer(0.96, "accept"), offer(0.86)])
    data = [a] * 28 + [b] * 28
    model = train43.fit(data)
    assert model == train43.fit(data[::-1])
    assert s.select(a["rows"], "balanced", model)["selected"] == [0, 1]
    assert s.select(b["rows"], "balanced", model)["selected"] == [0]
    assert train43.utility(a, [0], "precision") > train43.utility(a, [0], "recall")


def make(url=OTHER, arm=run43.NEW):
    browser = SimpleNamespace(
        reference=lambda u: dict(title="Router XY1234", url=u),
        inspect=lambda shop, index: dict(title="XY1234 router", url=url, price="99"),
        submit=lambda urls: urls,
    )
    log: dict = dict(
        pool=[dict(url=url, probability=0.83, action="review")],
        checks={"r1": dict(conflicts=[], required_missing=[], probability=0.83, action="review")},
        challenge={"r1": "unknown"},
        route="entity",
        route_reason="cross_store",
        guard=True,
    )
    control = agency43.Finalizer(browser, log, arm, "Recall first")
    control.reference(REF)
    control.inspect(2, 0)
    return control


def test_submission_provenance_and_receipt():
    agent = make()
    assert agent.submit([]) == [OTHER]
    row = dict(verification=agent.log, trace=[dict(action="inspect", item=agent.opened[0])])
    public: dict = market.routing_summary(row)
    assert public["task_policy"]["added"] == 1
    assert public["details"][0]["outcome"] == "accepted"
    assert "任务策略补回" in public["details"][0]["reasons"]
    assert make(arm=run43.STRICT).submit([]) == []


def test_fail_closed_on_stale_or_ungrounded_vote():
    with pytest.raises(ValueError, match="invalid inspected"):
        make(REF).submit([])
    with pytest.raises(ValueError, match="inconsistent review"):
        make().submit([OTHER])
    agent = make()
    agent.log["challenge"]["r1"] = "accept"
    with pytest.raises(ValueError, match="bad vote"):
        agent.submit([])


def test_market_is_opt_in_and_falls_back(monkeypatch):
    assert MarketQuestion(question="Search for speakers").arm == "evidence39"
    assert shop39.POLICIES[run43.NEW] is agency43.research
    assert "model43.json" in run43.sources(run43.NEW)
    assert "model43.json" not in run43.sources(run43.OLD)
    original = object()
    monkeypatch.setattr(agency43.agency42, "research", lambda goal, arm, browser, ask, log: browser)
    assert (
        agency43.research("<task>Find speakers</task>", run43.NEW, original, None, {}) is original
    )


def test_reserve_both_filesystems(monkeypatch, tmp_path):
    for low in (0, 1):
        stats = [3 * 1024**3] * 2
        stats[low] = 0
        monkeypatch.setattr(
            run43.shutil, "disk_usage", lambda path, stats=stats: SimpleNamespace(free=stats.pop(0))
        )
        with pytest.raises(OSError, match="Free space"):
            run43.reserve(tmp_path)


def test_undefined_precision_is_not_zero():
    assert audit43.ratio(0, 0) is None and audit43.ratio(0, 2) == 0


@pytest.mark.parametrize(
    ("preference", "picks"), [("recall", [0, 1, 4]), ("precision", [0, 4]), ("balanced", [0, 4])]
)
def test_protection_only_preserves_corroborated_eligible(preference, picks):
    from evals.miniwob import repair43

    rows = [
        offer(0.7, "eligible"),
        offer(0.4, "eligible"),
        offer(0.85, "eligible", conflict=True),
        offer(0.99, "different"),
        offer(0.98, "accept"),
        offer(0.96, "unknown"),
    ]
    assert repair43.protect(rows, [4], preference) == picks


def test_repair_rejects_unbound_submissions():
    from evals.miniwob import repair43

    adapter = repair43.Preserve(None, dict(controller="task43", task_policy=dict(selected=[])))
    with pytest.raises(ValueError, match="unbound"):
        adapter.submit([OTHER])
