"""Exercise the R33 budget and transport boundary with synthetic messages only."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest

from browserops_agent.gateway import ModelRequest
from evals.miniwob import inference33 as api
from evals.miniwob import panels33

DUMMY = "fake-test-placeholder"
PRIVATE = "never-include-provider-body"
REQ = ModelRequest(
    messages=({"role": "system", "content": "Choose"}, {"role": "user", "content": "Blue 玻璃"}),
    response_schema={
        "type": "object",
        "properties": {"pick": {"type": "integer"}},
        "required": ["pick"],
        "additionalProperties": False,
    },
)


def completion():
    return {
        "model": panels33.CLOUD,
        "id": PRIVATE,
        "choices": [
            {
                "message": {"content": '{"pick":1}', "reasoning_content": PRIVATE},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 19,
            "total_tokens": 119,
            "completion_tokens_details": {"reasoning_tokens": 12},
        },
    }


def rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


@pytest.fixture
def cloud(tmp_path):
    clients = []
    path = tmp_path / "budget.jsonl"

    def build(handle, cap=api.MAX_MICRO):
        runner = api.Inference(
            "cloud",
            key=DUMMY,
            ledger=api.Ledger(path, cap),
            transport=httpx.MockTransport(handle),
        )
        clients.append(runner.client)
        return runner, path

    yield build
    for client in clients:
        client.close()


@pytest.mark.parametrize("cap", [True, 0, -1, 1.5, 5_000_001])
def test_invalid_cap(tmp_path, cap):
    with pytest.raises(ValueError):
        api.Ledger(tmp_path / "budget.jsonl", cap)


def test_pending_and_settled_reservations(tmp_path):
    path = tmp_path / "budget.jsonl"
    a = api.Ledger(path, 100)
    b = api.Ledger(path, 100)
    first = a.reserve(80, api.fingerprint(REQ))
    with pytest.raises(api.Limit):
        b.reserve(21, api.fingerprint(REQ))
    second = b.reserve(20, api.fingerprint(REQ))
    assert second != first
    for ref, actual in ((second, 21), (first, -1), (999, 1)):
        with pytest.raises(api.Limit):
            a.settle(ref, actual)
    assert sum(row["delta"] for row in rows(path)) == 100
    b.settle(second, 10)
    a.settle(first, 45)
    with pytest.raises(api.Limit):
        b.settle(first, 0)
    a.reserve(45, api.fingerprint(REQ))
    assert sum(row["delta"] for row in rows(path)) == 100


def test_parallel_reservations_and_duplicate_refunds_cannot_overspend(tmp_path):
    path = tmp_path / "budget.jsonl"
    barrier = Barrier(6)

    def attempt(ref):
        ledger = api.Ledger(path, 100)
        barrier.wait(timeout=10)
        try:
            if ref is None:
                return ledger.reserve(70, api.fingerprint(REQ))
            ledger.settle(ref, 40)
            return True
        except api.Limit:
            return None

    with ThreadPoolExecutor(max_workers=6) as pool:
        accepted = [r for r in pool.map(attempt, [None] * 6) if r is not None]
        assert len(accepted) == 1
        refunds = list(pool.map(attempt, accepted * 6))
        assert refunds.count(True) == 1
    assert sum(row["delta"] for row in rows(path)) == 40


def test_preflight_fails_before_http_when_budget_would_be_exceeded(cloud):
    runner, path = cloud(lambda _: pytest.fail("must not send request"), 100)
    with pytest.raises(api.Limit):
        runner(REQ, "plan", 0, "")
    assert not path.exists() or not path.read_text()


def test_corrupted_last_line_never_calls_provider(cloud):
    runner, path = cloud(lambda _: pytest.fail("must not send request"))
    path.write_text('{"id":1,"delta":')
    with pytest.raises((ValueError, api.Limit)):
        runner(REQ, "plan", 0, "")
    assert path.read_text() == '{"id":1,"delta":'


def test_peak_price_reservation_includes_reasoning_without_exposing_thoughts(cloud):
    sent = []

    def handle(req: httpx.Request):
        assert req.headers["authorization"] == "Bearer " + DUMMY
        if req.method == "GET":
            assert str(req.url) == "https://api.deepseek.com/models"
            return httpx.Response(200, json={"data": [{"id": panels33.CLOUD}]})
        assert str(req.url) == "https://api.deepseek.com/chat/completions"
        body = json.loads(req.content)
        assert body["thinking"] == {"type": "enabled"}
        assert body["response_format"] == {"type": "json_object"}
        assert body["model"] == panels33.CLOUD
        assert not body["stream"]
        assert "tools" not in body
        assert body["max_tokens"] == api.OUTPUT
        # A crash after sending but before a response must retain the worst-case charge.
        prior = rows(path)
        assert len(prior) == 1
        assert prior[0]["delta"] >= len(req.content) * 2 + body["max_tokens"] * 8
        sent.append(req.url)
        return httpx.Response(200, json=completion())

    runner, path = cloud(handle)
    assert runner.check()["thinking"]
    assert runner(REQ, "plan", 0, "") == {"pick": 1}
    assert len(sent) == 1
    assert sum(r["delta"] for r in rows(path)) == 100 * 2 + 19 * 8
    entry = runner.decisions[0]
    assert entry["cost_micro"] == 352 and entry["reasoning_tokens"] == 12
    log = json.dumps(runner.decisions, ensure_ascii=False) + path.read_text()
    assert all(secret not in log for secret in [PRIVATE, DUMMY, "Blue 玻璃", "reasoning_content"])


@pytest.mark.parametrize("status", [307, 401, 429, 503, "timeout", "usage"])
def test_failure_keeps_full_reservation_and_never_falls_back(cloud, status):
    sent = []

    def handle(req: httpx.Request):
        sent.append(str(req.url))
        if status == "timeout":
            raise httpx.ReadTimeout(PRIVATE)
        if status == "usage":
            result = completion()
            result["usage"]["total_tokens"] = 118
            return httpx.Response(200, json=result)
        return httpx.Response(
            status, headers={"Location": "https://other.invalid/redirect"}, text=PRIVATE
        )

    runner, path = cloud(handle)
    with pytest.raises((api.Unavailable, api.Limit)) as caught:
        runner(REQ, "plan", 0, "")
    assert sent == ["https://api.deepseek.com/chat/completions"]
    saved = rows(path)
    assert len(saved) == 1 and saved[0]["delta"] == runner.decisions[0]["cost_micro"] > 0
    assert not runner.decisions[0]["reply"]
    assert PRIVATE not in str(caught.value) + path.read_text() + json.dumps(runner.decisions)
    # A process restart cannot reclaim an unresolved request.
    ledger = api.Ledger(path, api.MAX_MICRO)
    with pytest.raises(api.Limit):
        ledger.reserve(api.MAX_MICRO - saved[0]["delta"] + 1, api.fingerprint(REQ))


def test_rejected_schema_spends_tokens_without_retaining_bad_content(cloud):
    def handle(_):
        item = completion()
        item["choices"][0]["message"]["content"] = json.dumps({"pick": PRIVATE})
        return httpx.Response(200, json=item)

    runner, path = cloud(handle)
    with pytest.raises(ValueError):
        runner(REQ, "plan", 0, "")
    assert len(runner.decisions) == 2
    assert all(row["reply"] == {} for row in runner.decisions)
    assert sum(r["delta"] for r in rows(path)) == 352 * 2
    assert PRIVATE not in json.dumps(runner.decisions) + path.read_text()


def test_no_credential_on_local_transport_and_no_auto_switch(tmp_path):
    ledger = api.Ledger(tmp_path / "budget.jsonl", 500)
    transport = httpx.MockTransport(lambda _: pytest.fail("must not send request"))
    for mode, args in [
        ("cloud", {"key": DUMMY}),
        ("cloud", {"ledger": ledger}),
        ("local", {"ledger": ledger}),
        ("local", {"key": DUMMY}),
        ("auto", {}),
    ]:
        with pytest.raises(ValueError):
            api.Inference(mode, transport=transport, **args)

    def handle(req: httpx.Request):
        assert "authorization" not in req.headers
        if req.method == "GET":
            assert str(req.url) == "http://127.0.0.1:11434/api/tags"
            model = {"name": panels33.LOCAL, "digest": "a" * 64}
            return httpx.Response(200, json={"models": [model]})
        assert str(req.url) == "http://127.0.0.1:11434/api/chat"
        assert not json.loads(req.content)["think"]
        return httpx.Response(
            200, json={"model": panels33.LOCAL, "message": {"content": '{"pick":2}'}}
        )

    runner = api.Inference("local", transport=httpx.MockTransport(handle))
    with runner.client:
        assert not runner.check()["thinking"]
        assert runner(REQ, "plan", 0, "") == {"pick": 2}
    assert runner.decisions[0]["cost_micro"] == 0
    assert not ledger.path.exists()


def test_repeated_settlement_in_persisted_file_fails_closed(tmp_path):
    ledger = api.Ledger(tmp_path / "ledger.jsonl", 100)
    ref = ledger.reserve(90, api.fingerprint(REQ))
    for invalid in (1.0, True, 0):
        with pytest.raises(api.Limit):
            ledger.settle(invalid, 10)
    ledger.settle(ref, 70)
    data = ledger.path.read_text()
    ledger.path.write_text(data + data.splitlines(keepends=True)[-1])
    with pytest.raises(api.Limit):
        ledger.reserve(45, api.fingerprint(REQ))


@pytest.mark.parametrize(
    "model", ["DeepSeek-V4.1-Flash-1214", "deepseek-v4-flash", "deepseek-flash"]
)
def test_supported_aliases_preserve_actual_version(cloud, model):
    data = completion()
    data["model"] = model
    runner, _ = cloud(lambda _: httpx.Response(200, json=data))
    assert runner(REQ, "plan", 0, "") == {"pick": 1}
    assert runner.decisions[0]["served"] == model


@pytest.mark.parametrize(
    "field", ["alias", "missing", "body", "usage", "total", "tokens", "reasoning", "details"]
)
def test_malformed_cloud_envelopes_fail_closed(cloud, field):
    data = completion()
    if field == "alias":
        data["model"] = "deepseek-v4-pro"
    elif field == "missing":
        data.pop("model")
    elif field == "body":
        data["model"] = "deepseek-flash-" + PRIVATE
    elif field == "usage":
        data.pop("usage")
    elif field == "total":
        data["usage"]["total_tokens"] = 119.0
    elif field == "tokens":
        data["usage"]["completion_tokens"] = api.OUTPUT + 1
        data["usage"]["total_tokens"] = api.OUTPUT + 101
    elif field == "reasoning":
        data["usage"]["completion_tokens_details"]["reasoning_tokens"] = PRIVATE
    else:
        data["usage"]["completion_tokens_details"] = PRIVATE
    runner, path = cloud(lambda _: httpx.Response(200, json=data))
    with pytest.raises((api.Unavailable, api.Limit)) as error:
        runner(REQ, "plan", 0, "")
    assert len(rows(path)) == 1 and len(runner.decisions) == 1
    assert PRIVATE not in str(error.value) + path.read_text() + json.dumps(runner.decisions)
