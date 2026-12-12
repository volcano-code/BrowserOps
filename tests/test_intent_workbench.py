"""Opt-in natural-language previews must never grant data or queue access."""

import json
import os
import time

import pytest
from fastapi.testclient import TestClient
from playwright.async_api import async_playwright, expect
from test_secure_workbench_browser import login
from test_secure_workbench_browser import secure_workbench as secure_workbench
from test_workspace_security import PASSWORD
from test_workspace_security import secured as secured

from browserops_agent.gateway import GatewayError, ModelReply, OpenAICompatibleGateway
from browserops_demo.app import create_app
from browserops_demo.security import SecurityConfig

API = "/api/agent/intents/"
GOAL = {"kind": "customer_lookup", "customer_id": "CUST-0005"}
QUERY = {"instruction": "查一下 CUST-0005 的客户信息"}


@pytest.fixture
def model(monkeypatch):
    for name in tuple(os.environ):
        if name.startswith("BROWSEROPS_MODEL_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("BROWSEROPS_INTENT_ENABLED", "1")
    monkeypatch.setenv("BROWSEROPS_MODEL_BASE_URL", "http://127.0.0.1:9/v1")
    monkeypatch.setenv("BROWSEROPS_MODEL_NAME", "offline-test")
    monkeypatch.setenv("BROWSEROPS_MODEL_API_KEY", "never-return-test-key")
    calls = []
    actions = []

    async def complete(self, request):
        calls.append(request)
        action = actions.pop(0) if actions else "execute"
        if action == "error":
            raise GatewayError("never-return-test-key")
        message = "哪位客户？" if action == "clarify" else "请核对条件"
        if action == "refuse":
            message += '<img id="untrusted-output" src="/oops">'
        decision = {
            "action": action,
            "goal": GOAL if action == "execute" else None,
            "message": message,
            "missing_fields": ["customer_id"] if action == "clarify" else [],
        }
        return ModelReply(json.dumps(decision), model="offline-test")

    monkeypatch.setattr(OpenAICompatibleGateway, "complete", complete)
    return actions, calls


def send(user, route, payload, workspace="acme"):
    return user.client.post(API + route, headers=user.write_headers(workspace), json=payload)


def test_off_by_default_and_disabled_for_anonymous_demo(secured, model, monkeypatch):
    monkeypatch.delenv("BROWSEROPS_INTENT_ENABLED")
    assert send(secured, "preview", QUERY).status_code == 404
    monkeypatch.setenv("BROWSEROPS_INTENT_ENABLED", "1")
    with TestClient(create_app(SecurityConfig(mode="demo"))) as client:
        assert client.post(API + "preview", json=QUERY).status_code == 404
    assert not model[1]


def test_preview_and_server_bound_idempotent_confirmation(secured, model):
    response = send(secured, "preview", QUERY)
    assert response.status_code == 200
    assert response.json()["goal"] == GOAL
    assert "never-return-test-key" not in response.text
    assert secured.acme.store.list_agent_runs(10) == []
    assert len(model[1]) == 1
    token = {"preview_id": response.json()["preview_id"]}
    assert send(secured, "confirm", {**token, "goal": GOAL}).status_code == 422
    assert send(secured, "confirm", {**token, "provider": "compatible"}).status_code == 422
    assert send(secured, "confirm", token, "beta").status_code == 404
    assert send(secured, "clarify", {**token, "clarification": "别查"}).status_code == 404
    first = send(secured, "confirm", token)
    assert first.status_code == 202
    assert first.json()["created"] is True
    run = first.json()["run"]
    assert run["task"]["goal"] == GOAL and run["provider"] == "fixture"
    assert run["submitted_by"] == secured.user["id"]
    retry = send(secured, "confirm", token).json()
    assert not retry["created"] and retry["run"]["id"] == run["id"]
    assert len(secured.acme.store.list_agent_runs(10)) == 1
    assert not secured.beta.store.list_agent_runs(10)
    assert len(model[1]) == 1


def test_preview_rejects_invalid_csrf_or_provider_before_model_call(secured, model):
    headers = secured.write_headers()
    del headers["X-CSRF-Token"]
    assert secured.client.post(API + "preview", json=QUERY, headers=headers).status_code == 403
    assert send(secured, "preview", {"instruction": " "}).status_code == 422
    assert send(secured, "preview", {**QUERY, "provider": "compatible"}).status_code == 403
    assert send(secured, "preview", {**QUERY, "goal": GOAL}).status_code == 422
    assert not model[1]


def test_confirmation_rechecks_access_and_rejects_regranted_role(secured, model):
    token = {"preview_id": send(secured, "preview", QUERY).json()["preview_id"]}
    secured.identity.set_membership(secured.user["id"], "acme", "viewer")
    assert send(secured, "confirm", token).status_code == 403
    assert send(secured, "preview", QUERY).status_code == 403
    secured.identity.set_membership(secured.user["id"], "acme", "operator")
    assert send(secured, "confirm", token).status_code == 404
    assert not secured.acme.store.list_agent_runs(10)
    assert len(model[1]) == 1


def test_session_binding_rejects_second_login(secured, model):
    token = {"preview_id": send(secured, "preview", QUERY).json()["preview_id"]}
    login_data = secured.client.post(
        "/api/auth/login", headers={"Origin": secured.config.public_origin},
        json={"username": "operator", "password": PASSWORD},
    ).json()
    secured.csrf = login_data["csrf_token"]
    assert send(secured, "confirm", token).status_code == 404
    assert not secured.acme.store.list_agent_runs(10)


@pytest.mark.parametrize("action", ["refuse", "unsupported"])
def test_non_query_never_produces_a_confirmation_handle(secured, model, action):
    model[0].append(action)
    preview = send(secured, "preview", QUERY).json()
    assert preview["action"] == action and not preview.get("preview_id")
    assert not secured.acme.store.list_agent_runs(10)


@pytest.mark.parametrize("second", ["clarify", "execute"])
def test_only_one_scoped_clarification(secured, model, second):
    model[0].extend(["clarify", second])
    preview = send(secured, "preview", {"instruction": "查一下客户"}).json()
    token = {"preview_id": preview["preview_id"]}
    assert send(secured, "confirm", token).status_code == 404
    payload = {**token, "clarification": "CUST-0005"}
    assert send(secured, "clarify", payload, "beta").status_code == 404
    result = send(secured, "clarify", payload).json()
    assert send(secured, "clarify", payload).status_code == 404
    assert len(model[1]) == 2
    assert not secured.acme.store.list_agent_runs(10)
    if second == "clarify":
        assert not result.get("preview_id")
        assert result["use_form"] is True
    else:
        run = send(secured, "confirm", {"preview_id": result["preview_id"]}).json()["run"]
        assert "CUST-0005" in run["task"]["instruction"]


def test_gateway_diagnostics_do_not_reach_the_user(secured, model):
    model[0].append("error")
    response = send(secured, "preview", QUERY)
    assert response.status_code == 503 and "never-return-test-key" not in response.text
    assert not secured.acme.store.list_agent_runs(10)


def test_expired_preview_cannot_enqueue(secured, model, monkeypatch):
    token = {"preview_id": send(secured, "preview", QUERY).json()["preview_id"]}
    clock = time.monotonic
    with monkeypatch.context() as changed:
        changed.setattr(time, "monotonic", lambda: clock() + 301)
        assert send(secured, "confirm", token).status_code == 404
    assert not secured.acme.store.list_agent_runs(10)


def test_provider_can_be_disabled_before_confirmation(secured, model, monkeypatch):
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "1")
    preview = send(secured, "preview", {**QUERY, "provider": "compatible"}).json()
    monkeypatch.setenv("BROWSEROPS_AGENT_ALLOW_COMPATIBLE", "0")
    assert send(secured, "confirm", {"preview_id": preview["preview_id"]}).status_code == 403
    assert not secured.acme.store.list_agent_runs(10)


@pytest.mark.browser
async def test_browser_chinese_preview_confirm_and_reset(secure_workbench, model):
    model[0].extend(["clarify", "execute", "refuse"])
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(
            executable_path=os.getenv("BROWSEROPS_CHROMIUM_EXECUTABLE") or None
        )
        try:
            page = await browser.new_page()
            page.set_default_timeout(5000)
            await login(page, secure_workbench)
            await page.locator('[data-view="agent-runs"]').click()
            await page.locator("#intent-instruction").fill("看看他的客户信息")
            await page.locator("#intent-parse").click()
            await expect(page.locator("#intent-result")).to_contain_text("哪位客户")
            await page.locator("#intent-reply").fill("CUST-0005")
            await page.locator("#intent-parse").click()
            await expect(page.locator("#intent-result")).to_contain_text("CUST-0005")
            await expect(page.locator(".agent-run-card")).to_have_count(0)
            await page.locator("#intent-confirm").click()
            await expect(page.locator(".agent-run-card")).to_have_count(1)
            await page.locator("#intent-instruction").fill("帮我关闭工单")
            await page.locator("#intent-parse").click()
            await expect(page.locator("#intent-result")).to_contain_text("请核对条件")
            await expect(page.locator("#intent-result")).to_contain_text("<img")
            await expect(page.locator("#untrusted-output")).to_have_count(0)
            await expect(page.locator("#intent-confirm")).to_be_hidden()
            await page.locator("#workspace-select").select_option("beta")
            await expect(page.locator("#intent-instruction")).to_have_value("")
            await expect(page.locator("#intent-result")).to_have_text("")
            await expect(page.locator("#agent-task-form")).to_be_visible()
        finally:
            await browser.close()
