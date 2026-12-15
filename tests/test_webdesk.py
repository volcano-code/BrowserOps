"""Smoke and regression checks for synthetic, rendered-page execution."""

import json
from pathlib import Path

import pytest

from browserops_agent.trace import verify_journal
from browserops_agent.webdemo import run_demo

pytestmark = pytest.mark.browser


@pytest.mark.parametrize("layout", ["classic", "shifted"])
async def test_join_includes_both_tickets_and_provenance(tmp_path: Path, layout: str):
    report = await run_demo(tmp_path, layout=layout)
    assert report["status"] == "verified"
    assert report["links"] == {
        "CUST-0005": ["TKT-0101", "TKT-0102"],
        "CUST-0010": ["TKT-0104"],
        "CUST-0016": ["TKT-0106"],
        "CUST-0045": ["TKT-0110"],
    }
    assert report["inference_calls"] == 0
    events = verify_journal(tmp_path / "events.jsonl")
    assert events[-1]["payload"]["status"] == "verified"
    pages = json.loads((tmp_path / "browser-evidence.json").read_text())
    assert len(pages) > 2
    assert all((tmp_path / p["image"]).stat().st_size for p in pages)
    assert sum(p["opened_details"] for p in pages) == 5
    assert sorted(c["expected_count"] for c in report["source_checks"]) == [47, 80]
    assert all(c["passed"] for c in report["source_checks"])
    assert sum(len(p["ids"]) for p in pages) == 127
    assert not json.loads((tmp_path / "blocked-requests.json").read_text())


@pytest.mark.parametrize(
    "task,count",
    [
        ("customers", 16),
        ("tickets", 3),
        ("empty", 0),
        ("overview", 5),
        ("lookup", 1),
    ],
)
async def test_read_goals(tmp_path, task, count):
    report = await run_demo(tmp_path, task=task)
    assert report["status"] == "verified"
    assert len(report["results"]) == count


async def test_failed_pagination_never_returns_partial_answer(tmp_path):
    report = await run_demo(tmp_path, layout="gap")
    assert report["status"] == "tool_error"
    assert report["failure"] == "missing_next_page"
    assert not report["results"] and not report["links"]


async def test_other_data_profile(tmp_path):
    report = await run_demo(tmp_path, dataset="crm-baseline-v1")
    assert report["status"] == "verified"
    assert report["results"] == [] and report["links"] == {}


@pytest.mark.parametrize("recover", [False, True])
async def test_interrupted_page(tmp_path, recover):
    report = await run_demo(tmp_path, task="customers", layout="transient", recover=recover)
    assert (tmp_path / "customers-02-interrupted.png").exists()
    if recover:
        assert report["status"] == "verified"
        assert report["source_checks"][0]["passed"]
        assert len(report["results"]) == 16
        assert len(report["recoveries"]) == 1
    else:
        assert report["failure"] == "page_interrupted"
        assert report["results"] == []


async def test_missing_source_field_on_non_returned_record_blocks_delivery(tmp_path, monkeypatch):
    # Alter only a visible, normal-priority ticket. The selected four customers
    # remain unchanged, so final-answer grading alone cannot catch this defect.
    from browserops_agent import webreader

    original = webreader.parse_rows

    def read_with_bad_title(headers, cells, tickets):
        rows = original(headers, cells, tickets)
        for row in rows:
            if row["id"] == "TKT-0001":
                row["title"] = ""
        return rows

    monkeypatch.setattr(webreader, "parse_rows", read_with_bad_title)
    report = await run_demo(tmp_path)
    assert json.loads((tmp_path / "run.json").read_text())["status"] == "verified"
    assert report["status"] == "source_verification_failed"
    assert report["source_checks"][-1]["codes"] == ("answer_mismatch",)
    assert not report["results"]


async def test_interactive_replay_uses_recorded_screenshots(tmp_path):
    from playwright.async_api import async_playwright

    from browserops_agent.webdemo import export_replay

    report = await run_demo(tmp_path, task="overview", layout="shifted")
    assert report["status"] == "verified"
    export_replay(tmp_path, report)
    async with async_playwright() as driver:
        browser = await driver.chromium.launch()
        try:
            page = await browser.new_page(viewport={"width": 390, "height": 800})
            page.set_default_timeout(4000)
            await page.goto((tmp_path / "replay.html").as_uri())
            await page.get_by_role("button", name="TKT-0101").click()
            assert "工单记录" in await page.locator("#label").inner_text()
            assert "TKT-0101" in await page.locator("#focus").inner_text()
            await page.locator("#screen").evaluate("image => image.decode()")
            await page.get_by_role("button", name="上一张").click()
            assert "客户名录" in await page.locator("#label").inner_text()
        finally:
            await browser.close()
