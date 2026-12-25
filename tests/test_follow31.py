import json

import pytest

from browserops_agent import trace
from evals.miniwob import finalize31, held31, panels31
from evals.miniwob import research31 as research


def test_archive_must_be_complete_prefix(tmp_path):
    journal = trace.RunJournal(tmp_path)
    journal.append("run_started", {"title": "v1"})
    journal.append("episode", {"episode": 1})
    events = finalize31.read_prefix(journal.path)
    assert events[-1]["sha256"] == journal.last_sha256
    original = journal.path.read_bytes()
    for corrupt in (original[:-1], original.replace(b"v1", b"v2")):
        journal.path.write_bytes(corrupt)
        with pytest.raises(ValueError):
            finalize31.read_prefix(journal.path)
    journal.path.write_bytes(original)
    journal.append("run_finished", {"episodes": 1})
    with pytest.raises(ValueError):
        finalize31.read_prefix(journal.path)


def test_registered_cross_source_followup():
    a = [x["task"] for x in held31.NEW]
    b = [x["task"] for x in panels31.cases("mall31")]
    assert len(set(a + b)) == 8
    assert held31.REGRESSION == panels31.cases("mall31")


def test_only_model_selected_visible_quotes_participate():
    quotes = {"@1": ["Price: 2.00"], "@2": ["Price: 10"], "@3": ["Price: 2"], "@4": ["Price: 0.01"]}
    decisions = {"@1": "keep", "@2": "keep", "@3": "keep", "@4": "exclude", "mode": "cheapest"}
    assert research.reduce_offers(quotes, decisions) == "@1###@3"
    assert research.reduce_offers(quotes, {**decisions, "mode": "all"}) == "@1###@2###@3"
    assert research.reduce_offers({}, {"mode": "all"}) == "Done"
    with pytest.raises(ValueError):
        research.reduce_offers({"@1": ["Price: unavailable"]}, decisions)


def test_research_schema_never_permits_stale_unlisted_action():
    allowed = {"inspect": ["none", "1", "2"], "next_site": ["One", "Three"]}
    pick = {"inspect": "2", "next_site": "Three"}
    assert research.parse(json.dumps(pick), allowed) == pick
    for fault in (dict(inspect="0"), dict(next_site="Elsewhere"), dict(extra="3")):
        with pytest.raises(ValueError):
            research.parse(json.dumps({**pick, **fault}), allowed)
    with pytest.raises(ValueError):
        research.unique({"1": "Search", "2": "Search"}, "Search")


def test_followup_task_preserves_raw_request():
    assert research.brief("Find ink.") == "Find ink."
    assert research.brief("Format...<task>Find the best kit.</task>") == "Find the best kit."


def test_order_restoration_after_canonicalization():
    from evals.miniwob import order31, replay30

    original: dict = dict(
        stage="inspect",
        data=dict(query="ink", results={"8": "blue"}, remaining=["B"]),
        fields=dict(inspect=["8"], next_site=["B"]),
    )
    request = research.request("inspect", "Find ink", original["data"], original["fields"])
    decoded = json.loads(trace.canonical_json(original))
    rebuilt = order31.request(decoded, "Find ink")
    assert rebuilt.messages == request.messages
    assert rebuilt.response_schema == request.response_schema
    assert replay30.sha(rebuilt.messages) == replay30.sha(request.messages)


def test_altered_controller_rejected():
    from evals.miniwob import follow31, order31

    current = follow31.sources()
    assert order31.same(current, current)
    old = {
        **current,
        "follow31.py": "c24a12677c9f8e86c50a5abdbb88ee2528a2059e9f3a22d650ce15d83447d03d",
    }
    assert order31.same(old, current)
    assert not order31.same({**old, "research31.py": "0" * 64}, current)


def test_unfinished_run_requires_explicit_resume_and_full_protocol(tmp_path):
    journal = trace.RunJournal(tmp_path)
    journal.append("run_started", {"panel": "fresh31", "strategy": "plan31"})
    journal.append("episode", {"task": "missing other episodes"})
    with pytest.raises(ValueError, match="requires all episodes"):
        finalize31.finish(tmp_path, tmp_path)
    assert len(finalize31.read_prefix(journal.path)) == 2


def test_followup_still_enforces_ui_budget(tmp_path):
    from evals.miniwob import replay31

    for panel in ("ui_repair", "ui_new"):
        with pytest.raises(ValueError, match="budget"):
            replay31.validate(tmp_path, dict(steps=[{}] * 15, frames=[{}]), panel, "progress31")
