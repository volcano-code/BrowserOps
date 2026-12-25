"""Controls for evidence projection, model provenance, and independent trial audit."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from browserops_agent import trace
from evals.miniwob import (
    agency38,
    audit38,
    evidence38,
    inference33,
    local38,
    native32,
    planning33,
    replay38,
    run38,
)
from evals.miniwob import panels38 as p


@pytest.mark.parametrize(
    "title", ["Delta AB-421", "(AB421)", "ＡＢ ４２１", "ab_421", "ab–421: tablet"]
)
def test_model_boundaries(title):
    assert evidence38.mentions(title, "AB-421")


@pytest.mark.parametrize("title", ["AB4219", "AB-421XL", "XAB421", "BA-421", "AB 42 1", ""])
def test_other_variants_fail(title):
    assert not evidence38.mentions(title, "AB421")


@pytest.mark.parametrize(
    "task",
    [
        "Alternative to AL-452",
        "Cover for my AB421",
        "DDR5-6000",
        "Choose AB-421 or AB-422",
        "Laptop with HDMI 2.1",
        "Two tablets XT123, TY123",
        "12x18cm cable compatible with XT123",
        "256GB 2TB",
        "exclude devices without ZX-999",
    ],
)
def test_nonmandatory_code(task):
    assert not evidence38.required_code(task)


def test_model_requirement_does_not_override_other_conflicts():
    check = dict(status="conflict", conflicts=["wrong product"], support=[])
    item = dict(title="Atlas KB-678 replacement")
    assert evidence38.bind("Find KB678", "same", item, check) == check
    assert evidence38.bind("Find KB678", "direct", item, check)["conflicts"] == ["wrong product"]
    assert len(evidence38.bind("Find KB679", "direct", item, check)["conflicts"]) == 2
    assert check["support"] == []


@pytest.mark.parametrize("arm", p.ARMS)
def test_all_controllers_use_restricted_observations(arm, monkeypatch):
    card = dict(title="Sample", url="shop", price="4", description="NEVER SEND", data="secret")
    source = SimpleNamespace(
        used=3,
        has_next=True,
        inspect=lambda *_: card,
        reference=lambda *_: card,
        search=lambda *_: [card],
        next_page=lambda *_: [card],
        submit=lambda a: a,
    )
    filtered = evidence38.TitleView(source)
    expected = dict(title="Sample", price="4", url="shop")
    assert filtered.inspect(1, 0) == filtered.reference("") == expected
    assert filtered.search(1, "Sample") == filtered.next_page(1) == [expected]
    assert filtered.used == 3 and filtered.has_next
    assert filtered.submit([]) == []
    assert "description" in card
    goal = "Get this http://localhost:18081/product/ref. Use only product titles and listed prices."

    class End(Exception):
        pass

    def stop(req, *args):
        text = req.messages[1]["content"]
        assert "NEVER SEND" not in text and "secret" not in text
        assert "Sample" in text
        raise End

    with pytest.raises(End):
        agency38.research(goal, arm, source, stop, {})


def fixture(path):
    items = [
        dict(id=uid, goal="Task " + uid, family=p.FAMILIES[i // 4]) for i, uid in enumerate(p.IDS)
    ]
    refs = {uid: [native32.SHOPS[1] + "/product/" + uid] for uid in p.IDS}

    def write():
        (path / "tasks.json").write_text(json.dumps(items))
        (path / "gold.json").write_text(json.dumps(refs))
        return p.manifest(path)

    return items, refs, write


def test_label_digests_are_independent(tmp_path):
    items, refs, write = fixture(tmp_path)
    key = write()
    cases, gold = p.load(tmp_path, key)
    assert cases[p.IDS[0]] == items[0] and refs == gold
    refs[p.IDS[1]].append("http://localhost:18082/product/new")
    assert key["tasks.json"] == write()["tasks.json"]
    with pytest.raises(ValueError, match="digest"):
        p.load(tmp_path, key)


@pytest.mark.parametrize(
    "variant", ["order", "id", "family", "repeat", "extra", "answers", "empty"]
)
def test_invalid_assignment(tmp_path, variant):
    items, refs, write = fixture(tmp_path)
    if variant == "order":
        items.reverse()
    elif variant == "id":
        items[0]["id"] = "missing"
    elif variant == "family":
        items[0]["family"] = "unknown"
    elif variant == "repeat":
        items[0]["goal"] = items[1]["goal"]
    elif variant == "extra":
        items[0]["target"] = "x"
    elif variant == "answers":
        refs[items[0]["id"]] *= 2
    else:
        refs[items[0]["id"]] = []
    with pytest.raises(ValueError):
        p.load(tmp_path, write())


@pytest.mark.parametrize(
    "url",
    [
        None,
        12,
        "https://localhost:18082/product/a",
        "http://example.org/product/a",
        "http://localhost:18082/product/",
        "http://localhost:18082/product/thing?view=1",
        "http://localhost:18084/cart",
        "http://localhost:18081/product/item/",
    ],
)
def test_target_hosts(url):
    assert not p.valid(url)


REQ = planning33.request("Choose a position", dict(task="x"), dict(key=planning33.enum("a", "b")))


@pytest.fixture
def model():
    calls = []

    def respond(request):
        assert request.url.host == "127.0.0.1"
        assert "authorization" not in request.headers
        if request.url.path == "/api/tags":
            return httpx.Response(200, json=dict(models=[dict(name=p.MODEL, digest=p.DIGEST)]))
        assert request.url.path == "/api/chat"
        data = json.loads(request.content)
        assert data["model"] == p.MODEL and data["think"] is False
        assert data["options"]["num_ctx"] == p.CONTEXT and data["options"]["temperature"] == 0
        calls.append(data)
        return httpx.Response(
            200,
            json=dict(
                model=p.MODEL,
                done=True,
                done_reason="stop",
                prompt_eval_count=5,
                eval_count=3,
                total_duration=1,
                message=dict(content=json.dumps(dict(key="a"))),
            ),
        )

    client = local38.Local(transport=httpx.MockTransport(respond))
    try:
        yield client, calls
    finally:
        client.client.close()


def test_reuse_requires_exact_phase_context_and_limit(model):
    client, calls = model
    replay38.engine_check(client.check())
    client(REQ, "plan", 3, "")
    parent = client.decisions
    client.reset(parent)
    assert client(REQ, "plan", 4, "") == dict(key="a")
    assert client.decisions[0]["shared"]
    assert client(REQ, "inspect", 5, "") == dict(key="a")
    changed = replace(REQ, max_output_tokens=40)
    client(changed, "plan", 6, "")
    assert len(calls) == 3 and calls[-1]["options"]["num_predict"] == 40
    tape = replay38.Decisions(client.decisions, parent)
    for step in [(REQ, "plan", 4), (REQ, "inspect", 5), (changed, "plan", 6)]:
        assert tape(*step, "") == dict(key="a")
    with pytest.raises(ValueError, match="reuse"):
        replay38.Decisions(client.decisions, [])(REQ, "plan", 4, "")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("input_sha", "wrong"),
        ("served", "not32b"),
        ("cost_micro", 1),
        ("input_tokens", 9000),
        ("ns", 0),
        ("output_tokens", 0),
        ("stop", "length"),
        ("raw", '{"key":"b"}'),
        ("raw", "malformed"),
        ("reply", {"key": "b"}),
        ("shared", True),
        ("at", 0),
        ("request", "changed"),
        ("stage", "different"),
    ],
)
def test_audit_refuses_changed_call(model, field, value):
    client, _ = model
    client(REQ, "plan", 3, "")
    client.decisions[0][field] = value
    with pytest.raises(ValueError):
        replay38.Decisions(client.decisions, [])(REQ, "plan", 3, "")


def test_unrecognized_weights():
    def wrong(request):
        return httpx.Response(200, json=dict(models=[dict(name=p.MODEL, digest="different")]))

    client = local38.Local(transport=httpx.MockTransport(wrong))
    try:
        with pytest.raises(ValueError):
            client.check()
    finally:
        client.client.close()


def test_wrong_model_in_response():
    def wrong(request):
        return httpx.Response(200, json=dict(model="other"))

    client = local38.Local(transport=httpx.MockTransport(wrong))
    try:
        with pytest.raises(inference33.Unavailable):
            client(REQ, "plan", 0, "")
    finally:
        client.client.close()


def test_unfinished_journal_rejected(tmp_path):
    j = trace.RunJournal(tmp_path)
    j.append("run_started", {})
    j.append("episode", {})
    with pytest.raises(ValueError, match="incomplete|unfinished"):
        run38.read(tmp_path)


def test_pairs_account_for_both_directions():
    def arm(ids):
        return [dict(id=i, strict=i in ids) for i in "abcd"]

    assert audit38.compare(arm("ab"), arm("ac")) == dict(
        win=["b"], loss=["c"], both=1, neither=1, p=1
    )
    assert audit38.compare(arm("abcd"), arm(""))["p"] == 0.125
    with pytest.raises(ValueError):
        audit38.compare(arm("a")[:-1], arm("a"))


def test_probe_outcomes_do_not_reassign_prior_results():
    f = dict(
        executed=True,
        contribution=0.2,
        at=0,
        term="new",
        site="1",
        move="retry",
        allow=False,
        expected=0,
        bonus=0.1,
        cost=0.2,
        discovery=0.4,
        risk=0.3,
    )
    old = dict(items=[dict(url="old")])
    new = dict(items=[dict(url="old"), dict(url="other")], action="search", query="new", shop=1)
    row = dict(trace=[old, new], verification=dict(forecasts=[f]))
    result = audit38.probes(row, {"old"}, {"old", "other"})[0]
    assert (result["discovery"], result["contribution"], result["wrong"]) == (0, 0, 1)
    new["shop"] = 2
    with pytest.raises(ValueError):
        audit38.probes(row, {"old"}, set())
