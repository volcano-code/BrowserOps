"""Read-only market receipts, optional authenticated entry and per-user job lifecycle."""

import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_workspace_security import ORIGIN, PASSWORD
from test_workspace_security import secured as secured

from browserops_agent import market
from browserops_demo.app import create_app
from browserops_demo.market import MarketLab, MarketQuestion, child_environment
from browserops_demo.security import SecurityConfig
from evals.miniwob import ask38

URL = "http://localhost:18081/product/demo"


def receipt() -> dict:
    frames = [
        dict(action="start"),
        *[dict(action="search", shop=s) for s in range(1, 5)],
        dict(action="inspect", item=dict(title="USB Adapter", price="1", url=URL)),
        dict(action="open_answer"),
        dict(action="fill_answer", text=URL),
        dict(action="submit"),
    ]
    return dict(trace=frames, host=dict(shops=4, done=True, submitted=URL))


def test_readback():
    assert market.verify_delivery(receipt()) == [dict(title="USB Adapter", price="1", url=URL)]
    row = receipt()
    row["host"]["submitted"] = row["trace"][-2]["text"] = "Done"
    assert market.verify_delivery(row) == []


@pytest.mark.parametrize(
    "change", ["duplicate", "omission", "mismatch", "new", "order", "budget", "host"]
)
def test_reject_bad_receipt(change):
    row = receipt()
    frames = row["trace"]
    if change == "duplicate":
        row["host"]["submitted"] = frames[-2]["text"] = URL + "###" + URL
    elif change == "omission":
        del frames[1]
    elif change == "mismatch":
        frames[-2]["text"] = "Done"
    elif change == "new":
        row["host"]["submitted"] = frames[-2]["text"] = URL + "-new"
    elif change == "order":
        frames[-3]["action"] = "inspect"
    elif change == "budget":
        frames[:0] = [dict(action="other")] * 60
    else:
        row["host"]["done"] = False
    with pytest.raises(ValueError):
        market.verify_delivery(row)


def test_explicit_lab_only(secured, tmp_path):
    assert "market-lab" not in secured.client.get("/").text
    assert secured.client.get("/api/market/abc", headers=secured.read_headers()).status_code == 404
    lab = MarketLab(tmp_path, ask38.user_request)
    with pytest.raises(ValueError, match="loopback"):
        create_app(SecurityConfig(mode="demo", data_dir=tmp_path), market_lab=lab)


@pytest.mark.parametrize(
    "key", ["DEEPSEEK_API_KEY", "BROWSEROPS_MODEL_API_KEY", "BROWSEROPS_DATA_DIR", "HTTPS_PROXY"]
)
def test_child_environment(tmp_path, monkeypatch, key):
    monkeypatch.setenv(key, "test-only")
    assert key not in child_environment(tmp_path)


@pytest.fixture
def lab(secured, tmp_path, monkeypatch):
    instance = MarketLab(tmp_path, ask38.user_request)

    def block(job, folder, permitted):
        assert permitted()
        job.stop.wait(5)
        return "cancelled"

    monkeypatch.setattr(instance, "_run", block)
    app = create_app(secured.config, secured.identity, secured.registry, market_lab=instance)
    with TestClient(app, base_url=ORIGIN) as client:
        res = client.post(
            "/api/auth/login",
            headers={"Origin": ORIGIN},
            json=dict(username="operator", password=PASSWORD),
        )
        headers = {**secured.write_headers(), "X-CSRF-Token": res.json()["csrf_token"]}
        yield SimpleNamespace(client=client, headers=headers, lab=instance)


@pytest.mark.parametrize(
    "body",
    [
        {"question": " "},
        {"question": "abc", "arm": "unsupported"},
        {"question": "Demo", "labels": []},
        {"question": "http://example.com/product/test"},
        {"question": "http://localhost:18081/cart"},
        {"question": "a" * 1201},
    ],
)
def test_lab_input(lab, body):
    assert lab.client.post("/api/market", headers=lab.headers, json=body).status_code == 422
    assert not lab.lab.jobs


def test_lab_scope_and_cancel(lab, secured):
    client = lab.client
    assert 'id="market-lab"' in client.get("/").text
    payload = dict(question="Compare prices")
    assert (
        client.post("/api/market", headers=secured.read_headers(), json=payload).status_code == 403
    )
    response = client.post("/api/market", headers=lab.headers, json=payload)
    assert response.status_code == 202
    uid = response.json()["id"]
    path = "/api/market/" + uid
    assert client.get(path, headers=secured.read_headers("beta")).status_code == 404
    assert client.post("/api/market", headers=lab.headers, json=payload).status_code == 409
    with pytest.raises(HTTPException):
        lab.lab.read(("another", "acme", "another"), uid)
    assert client.delete(path, headers=lab.headers).status_code == 200
    lab.lab.thread.join(timeout=2)
    assert client.get(path, headers=lab.headers).json()["status"] == "cancelled"
    lab.lab.jobs[uid].end = time.monotonic() - 1801
    assert client.get(path, headers=lab.headers).status_code == 404


def test_revoked_membership_cannot_access(lab, secured):
    uid = lab.client.post("/api/market", headers=lab.headers, json={"question": "Search"}).json()[
        "id"
    ]
    secured.identity.set_membership(secured.user["id"], "acme", "viewer")
    assert lab.client.get("/api/market/" + uid, headers=lab.headers).status_code == 403


def test_closed_lab(tmp_path: Path):
    lab = MarketLab(tmp_path, ask38.user_request)
    lab.close()
    with pytest.raises(HTTPException):
        lab.start(("u", "w", "db"), MarketQuestion(question="Q"), lambda: True)
