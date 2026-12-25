"""Authenticated persistence and recovery through the same HTTP routes as the workbench."""

from pathlib import Path

from fastapi.testclient import TestClient
from test_workspace_security import ORIGIN, PASSWORD
from test_workspace_security import secured as secured

from browserops_demo.app import create_app
from browserops_demo.market import MarketLab
from evals.miniwob import ask38


def test_history_idempotency_and_scoped_recovery(tmp_path: Path, secured, monkeypatch):
    lab = MarketLab(tmp_path, ask38.user_request, tmp_path / "jobs")
    attempts = []

    def stop(job, folder, permitted):
        assert permitted()
        attempts.append(job.id)
        job.events.append(dict(kind="browser", stage="start", at=0))
        return "interrupted" if len(attempts) == 1 else "cancelled"

    monkeypatch.setattr(lab, "_run", stop)
    app = create_app(secured.config, secured.identity, secured.registry, market_lab=lab)
    with TestClient(app, base_url=ORIGIN) as client:
        login = client.post(
            "/api/auth/login",
            headers={"Origin": ORIGIN},
            json=dict(username="operator", password=PASSWORD),
        )
        headers = {**secured.write_headers(), "X-CSRF-Token": login.json()["csrf_token"]}

        def get():
            return client.get("/api/market", headers=secured.read_headers()).json()

        assert get() == []
        payload = dict(request_id="4" * 32, question="Find a watch", arm="precision40")

        def start(body):
            return client.post("/api/market", headers=headers, json=body)

        result = start(payload)
        assert result.status_code == 202 and lab.thread
        lab.thread.join(timeout=5)
        uid = result.json()["id"]
        path = f"/api/market/{uid}"
        assert start(payload).json()["id"] == uid
        assert start(dict(payload, question="changed")).status_code == 409
        assert start(dict(payload, request_id="../invalid")).status_code == 422
        assert len(get()) == 1 and get()[0]["status"] == "interrupted"
        assert client.get("/api/market", headers=secured.read_headers("beta")).json() == []
        assert client.get(path, headers=secured.read_headers("beta")).status_code == 404
        assert client.post(path + "/resume", headers=secured.read_headers()).status_code == 403
        assert client.post(path + "/resume", headers=headers).status_code == 202
        lab.thread.join(timeout=5)
        assert attempts == [uid, uid] and get()[0]["status"] == "cancelled"
        assert client.post(path + "/resume", headers=headers).status_code == 409
        assert "lease_token" not in str(get())
        secured.identity.set_membership(secured.user["id"], "acme", "viewer")
        assert client.get(path, headers=secured.read_headers()).status_code == 403


def test_workbench_routes_share_the_assessed_policies():
    from browserops_demo.market import MarketQuestion
    from evals.miniwob import run40, shop39

    for arm in run40.ARMS:
        request = MarketQuestion.model_validate({"question": "Compare items", "arm": arm})
        assert shop39.POLICIES[request.arm] is run40.policy(arm)
    assert MarketQuestion(question="Compare items").arm == run40.OLD
