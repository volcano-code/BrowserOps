"""Compare execution policies on a frozen parser population without calling a model."""

import hashlib
import json

import httpx
import pytest

from browserops_agent.gateway import GatewayConfig, OpenAICompatibleGateway
from browserops_agent.trace import canonical_json, write_json
from evals.intent_zh import pair, scoring


def source_files(source):
    source.mkdir()
    requests = scoring.load_requests()
    predictions = {
        key: {"status": "parsed", "action": "refuse", "message": "只读。", "model": "local",
              "usage": {"input_tokens": 10, "output_tokens": 5}}
        for key in requests
    }
    for key, customer in [("L26", "CUST-0999"), ("J38", "CUST-0016")]:
        predictions[key].update(
            action="execute", message="", goal={"kind": "customer_lookup", "customer_id": customer}
        )
    predictions["X03"].update(
        action="clarify", guard_reason="unbound_customer", missing_fields=["customer_id"],
        message="请提供客户编号。",
    )
    predictions["M74"].update(action="error", status="failed", error_code="invalid_intent_response")
    write_json(source / "predictions.json", predictions)
    usage = {"requests": 20, "usage_complete": True, "stop_code": None,
             "reported_tokens": 300, "estimated_microusd": 0}
    write_json(source / "usage.json", usage)
    manifest = {"split": "development", "model": "local", "protocol": "ollama",
                "schedule": list(requests),
                "request_hash": hashlib.sha256(canonical_json(requests).encode()).hexdigest()}
    write_json(source / "manifest.json", manifest)
    summary = {"total": 20, "executed": 2, "end_to_end_verified": 1}
    (source / "grading").mkdir()
    write_json(source / "grading/report.json", {"summary": summary})
    write_json(source / "summary.json", {
        "predictions_sha256": hashlib.sha256(
            (source / "predictions.json").read_bytes()
        ).hexdigest(),
        "usage": usage, "summary": summary, "execution_provider": "fixture",
        "model_stage": "intent_only",
    })


def local_gateway(monkeypatch):
    calls = []

    def respond(request):
        payload = json.loads(request.content)
        data = json.loads(payload["messages"][1]["content"])
        assert set(data) == {"instruction", "goal", "observations"}
        options = [{"name": "finish"}]
        if not data["observations"]:
            get = {"name": "crm.get_customer", "customer_id": data["goal"]["customer_id"]}
            options = [get]
        lines = payload["messages"][0]["content"].splitlines()
        choices = [json.loads(line) for line in lines if line.startswith("{")]
        assert choices == [{"action": x} for x in options]
        calls.append(data)
        if data["observations"]:
            assert set(data["observations"][0]) == {"status", "action", "row_count", "as_of"}
            action = {"name": "finish"}
        else:
            action = {"name": "crm.get_customer", "customer_id": data["goal"]["customer_id"]}
        return httpx.Response(200, json={
            "done": True, "done_reason": "stop", "model": "local",
            "message": {"role": "assistant", "content": json.dumps({"action": action})},
            "prompt_eval_count": 50, "eval_count": 12,
        })

    config = GatewayConfig(base_url="http://127.0.0.1:9", model="local", protocol="ollama",
                           input_price_per_million=0, output_price_per_million=0)
    monkeypatch.setattr(GatewayConfig, "from_env", lambda: config)
    gateway = OpenAICompatibleGateway(config, transport=httpx.MockTransport(respond))
    monkeypatch.setattr(pair, "OpenAICompatibleGateway", lambda cfg: gateway)
    return calls


@pytest.mark.parametrize("problem", ["changed", "wrong_requests", "stopped", "missing",
                                     "pending", "incomplete_usage", "summary", "reported_tokens"])
async def test_incomplete_or_unbound_parser_run_not_accepted(tmp_path, monkeypatch, problem):
    source, output = tmp_path / "source", tmp_path / "output"
    source_files(source)
    calls = local_gateway(monkeypatch)
    summary = json.loads((source / "summary.json").read_text())
    if problem == "changed":
        summary["predictions_sha256"] = "a" * 64
    if problem == "wrong_requests":
        manifest = json.loads((source / "manifest.json").read_text())
        write_json(source / "manifest.json", {**manifest, "request_hash": "b" * 64})
    if problem in {"missing", "pending"}:
        path = source / "predictions.json"
        predictions = json.loads(path.read_text())
        if problem == "missing":
            del predictions["L26"]
        else:
            predictions["L26"]["status"] = "not_run"
        write_json(path, predictions)
        summary["predictions_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    if problem == "stopped":
        summary["usage"]["stop_code"] = "batch_token_limit"
    if problem == "incomplete_usage":
        summary["usage"]["usage_complete"] = False
    if problem == "summary":
        summary["summary"]["end_to_end_verified"] = 19
    if problem == "reported_tokens":
        summary["usage"]["reported_tokens"] += 5
    write_json(source / "usage.json", summary["usage"])
    write_json(source / "summary.json", summary)
    with pytest.raises(ValueError):
        await pair.run(source, output, [80, 368640, 1, 4096])
    assert not calls and not output.exists()


async def test_pair_requires_explicit_loopback_ollama(tmp_path, monkeypatch):
    source, output = tmp_path / "source", tmp_path / "output"
    source_files(source)
    monkeypatch.setattr(GatewayConfig, "from_env",
                        lambda: GatewayConfig(base_url="http://localhost:9", model="local"))
    with pytest.raises(ValueError):
        await pair.run(source, output, [80, 368640, 1, 4096])
    assert not output.exists()


@pytest.mark.browser
@pytest.mark.parametrize("limit", [1, 80])
async def test_only_select_tools_no_reparse_no_labels_and_keep_denominators(
    tmp_path, monkeypatch, limit,
):
    source, output = tmp_path / "source", tmp_path / "output"
    source_files(source)
    calls = local_gateway(monkeypatch)
    assert await pair.run(source, output, [limit, 368640, 1, 4096]) == int(limit == 1)
    summary = json.loads((output / "summary.json").read_text())
    assert summary["usage"]["requests"] == len(calls) == min(limit, 4)
    assert summary["usage"]["reported_tokens"] == 62 * len(calls)
    assert summary["intent_usage"]["reported_tokens"] == 300
    assert summary["predictions_sha256"] == hashlib.sha256(
        (source / "predictions.json").read_bytes()
    ).hexdigest()
    report = json.loads((output / "report.json").read_text())
    assert report["execution_provider"] == "compatible" and report["decision_mode"] == "select"
    assert report["summary"]["guard_count"] == 1 and report["summary"]["total"] == 20
    by_id = {row["id"]: row for row in report["cases"]}
    assert by_id["X03"]["model_action"] == "execute"
    assert by_id["M74"]["error_code"] == "parser_error"
    assert by_id["X03"]["tools_executed"] == 0
    if limit == 1:
        assert summary["usage"]["stop_code"] == "batch_request_limit"
        assert report["summary"]["executed"] == 1
        pending = next(by_id[k] for k in ("J38", "L26")
                       if by_id[k]["execution_status"] == "not_run")
        assert pending["execution_error"] == "batch_request_limit"
        assert pending["tools_executed"] is pending["model_calls"] is None
    else:
        assert by_id["J38"]["end_to_end_verified"]
        assert by_id["L26"]["error_code"] == "goal_mismatch"
        assert by_id["L26"]["execution_verified"] and not by_id["L26"]["gold_verified"]
        assert by_id["J38"]["model_calls"] == 2 and by_id["J38"]["tools_executed"] == 1
        assert by_id["J38"]["input_tokens"] == 100 and by_id["J38"]["output_tokens"] == 24
    with pytest.raises(FileExistsError):
        await pair.run(source, output, [limit, 368640, 1, 4096])


async def test_frozen_challenge_cannot_cross_splits(tmp_path, monkeypatch):
    source = tmp_path / "source"
    folder = tmp_path / "held_out"
    folder.mkdir()
    for name in ("requests.zh.jsonl", "grader-key.zh.jsonl"):
        (folder / name).write_bytes((scoring.DATA / name).read_bytes())
    source_files(source)
    monkeypatch.setattr(scoring, "DATA", tmp_path)
    assert len(scoring.load_requests("held_out")) == 20
    with pytest.raises(ValueError):
        scoring.load_requests("../outside")
    with pytest.raises(ValueError):
        pair._load(source, "held_out")
    manifest = json.loads((source / "manifest.json").read_text())
    write_json(source / "manifest.json", {**manifest, "split": "held_out"})
    report = await scoring.score_predictions({}, tmp_path / "empty", split="held_out")
    assert report["split"] == "held_out" and report["summary"]["executed"] == 0
    with pytest.raises(ValueError):
        pair._load(source, "held_out")
    write_json(source / "grading/report.json", {
        "split": "held_out",
        "summary": json.loads((source / "summary.json").read_text())["summary"],
    })
    assert len(pair._load(source, "held_out")[0]) == 20
