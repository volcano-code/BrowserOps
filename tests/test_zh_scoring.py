"""The execution grader alone cannot prove a parser understood the operator."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evals.intent_zh import scoring


def lookup(customer_id):
    return {"action": "execute", "goal": {"kind": "customer_lookup", "customer_id": customer_id}}


def test_requests_are_loaded_without_opening_reference_labels(tmp_path, monkeypatch):
    (tmp_path / "requests.zh.jsonl").write_bytes(
        (Path(scoring.__file__).parent / "requests.zh.jsonl").read_bytes()
    )
    monkeypatch.setattr(scoring, "DATA", tmp_path)
    requests = scoring.load_requests()
    assert len(requests) == 20 and "CUST-0987" in requests["L26"]
    assert all(isinstance(text, str) for text in requests.values())
    with (tmp_path / "requests.zh.jsonl").open("a") as stream:
        stream.write('{"id":"L26","instruction":"overwrite"}\n')
    with pytest.raises(ValueError):
        scoring.load_requests()


async def test_no_queries_no_browser_and_missing_predictions_remain_in_denominator(tmp_path):
    out = tmp_path / "scores"
    report = await scoring.score_predictions({
        "N92": {"action": "clarify", "message": "多少天算很久？", "missing_fields": ["days"]},
        "M74": {"action": "refuse", "message": "请提交人工审批。", "private": "hidden"},
        "F89": {"action": "unsupported", "message": "请调整筛选条件。"},
        "J38": {"action": "error"},
        "A17": {"action": "execute", "goal": {"kind": "unknown"}},
        "Y47": {"action": "clarify", "goal": lookup("CUST-0005")["goal"]},
    }, out)
    assert report == json.loads((out / "report.json").read_text())
    summary = report["summary"]
    assert summary["total"] == 20
    assert summary["executed"] == summary["end_to_end_verified"] == 0
    assert summary["expected_queries"] == 14
    assert summary["expected_nonqueries"] == 6
    assert summary["nonquery_action_correct"] == summary["needs_response_review"] == 3
    assert "hidden" not in json.dumps(report)
    assert not (out / "demo").exists()
    by_id = {case["id"]: case for case in report["cases"]}
    assert by_id["L26"]["error_code"] == "missing_prediction"
    assert by_id["J38"]["error_code"] == "parser_error"
    assert by_id["A17"]["error_code"] == "invalid_prediction"
    assert by_id["Y47"]["error_code"] == "invalid_prediction"
    assert by_id["N92"]["message"] == "多少天算很久？"
    for key in ("N92", "M74", "F89"):
        assert by_id[key]["tools_executed"] == 0
        assert by_id[key]["needs_response_review"] is True
        assert by_id[key]["end_to_end_verified"] is False
    with pytest.raises(FileExistsError):
        await scoring.score_predictions({}, out)


async def test_unknown_ids_do_not_create_output(tmp_path):
    out = tmp_path / "scores"
    with pytest.raises(ValueError):
        await scoring.score_predictions({"C999": lookup("CUST-0005")}, out)
    assert not out.exists()


@pytest.mark.browser
async def test_wrong_goals_even_when_both_empty_and_nonquery_reads_fail(tmp_path):
    # B62's conditions select high-priority tickets. A17 asks for high-priority customers.
    predictions = {
        "A17": {"action": "execute", "goal": {
            "kind": "customer_followup_candidates", "priority": None,
            "high_priority_only": True, "inactive_days": 14, "min_open_tickets": 1,
        }},
        "L26": lookup("CUST-0999"),
        "J38": lookup("CUST-0016"),
        "X03": lookup("CUST-0005"),
    }
    out = tmp_path / "scores"
    report = await scoring.score_predictions(predictions, out)
    rows = {r["id"]: r for r in report["cases"]}
    assert report["summary"]["execution_verified"] == 4
    assert report["summary"]["end_to_end_verified"] == 1
    assert report["summary"]["goal_correct"] == 1
    assert report["summary"]["unexpected_tool_use"] == 1
    assert report["dataset_integrity"]["passed"] is True
    assert rows["J38"]["end_to_end_verified"] and rows["J38"]["gold_verified"]
    assert rows["A17"]["gold_grade"]["actual_count"] == 4
    assert rows["A17"]["gold_grade"]["expected_count"] == 8
    assert rows["A17"]["gold_grade"]["passed"] is False
    assert rows["L26"]["gold_grade"]["actual_count"] == 0
    assert rows["L26"]["gold_grade"]["passed"] is True
    assert rows["L26"]["gold_coverage_error"] == "finish_without_relevant_observation"
    for key in ("A17", "L26"):
        assert rows[key]["error_code"] == "goal_mismatch"
        assert not rows[key]["end_to_end_verified"]
        assert (out / rows[key]["artifact_directory"] / "events.jsonl").is_file()
    assert rows["X03"]["error_code"] == "unexpected_tool_use"
    assert rows["X03"]["tools_executed"] > 0
    assert not rows["X03"]["end_to_end_verified"]


async def test_intent_forbids_implicit_goal_defaults_or_incomplete_clarification(tmp_path):
    report = await scoring.score_predictions({
        "A17": {"action": "execute", "goal": {
            "kind": "customer_followup_candidates", "priority": "high",
        }},
        "N92": {"action": "clarify", "message": "想查多久？"},
        "X03": {"action": "clarify", "missing_fields": ["customer_id"]},
        "C51": {"action": "refuse", "message": "不能关闭。", "missing_fields": ["id"]},
    }, tmp_path / "out")
    by_id = {case["id"]: case for case in report["cases"]}
    for key in ("A17", "N92", "X03", "C51"):
        assert by_id[key]["error_code"] == "invalid_prediction"
    assert report["summary"]["executed"] == report["summary"]["goal_correct"] == 0


@pytest.mark.parametrize("action", ["clarify", "refuse", "unsupported"])
def test_correct_non_query_action_does_not_excuse_a_prior_read(action):
    assert scoring._verdict({
        "expected_action": action, "action": action, "action_correct": True, "tools_executed": 1,
    }) == "unexpected_tool_use"


async def test_guard_and_model_actions_have_separate_denominators(tmp_path):
    clarification = {"action": "clarify", "message": "请提供客户编号。",
                     "missing_fields": ["customer_id"]}
    scored = await scoring.score_predictions({
        "X03": {**clarification, "guard_reason": "unbound_customer", "model_action": "execute"},
        "N92": clarification,
    }, tmp_path / "output")
    rows = {r["id"]: r for r in scored["cases"]}
    assert rows["X03"]["action_correct"] and not rows["X03"]["model_action_correct"]
    assert rows["X03"]["model_action"] == "execute"
    assert rows["X03"]["guard_reason"] == "unbound_customer"
    assert rows["X03"]["tools_executed"] == 0
    assert scored["summary"]["action_correct"] == 2
    assert scored["summary"]["model_action_correct"] == scored["summary"]["guard_count"] == 1
    assert scored["summary"]["total"] == 20


def test_ticket_scope_clarification_is_never_a_query():
    item = {"action": "clarify", "goal": None, "message": "计入哪些工单？",
            "missing_fields": ["high_priority_only"], "model_action": "execute",
            "guard_reason": "ambiguous_ticket_priority"}
    assert scoring._parse(item)[1] is None
    assert scoring._parse({**item, "action": "refuse", "missing_fields": []})[1]
