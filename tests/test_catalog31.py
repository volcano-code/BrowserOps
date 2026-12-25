"""WebMall data integrity, strict scoring and original upstream scorer integration."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import sync_playwright

from evals.miniwob import catalog31 as c
from evals.miniwob import panels31, run


@pytest.fixture(scope="module")
def root():
    value = os.environ.get("BROWSEROPS_WEBMALL_ROOT")
    if not value:
        pytest.skip("set BROWSEROPS_WEBMALL_ROOT to the pinned WebMall checkout")
    return Path(value)


@pytest.mark.parametrize("filename", c.MANIFEST)
def test_reject_edits_before_parsing_or_running(filename, tmp_path):
    path = tmp_path / filename
    path.parent.mkdir(parents=True)
    path.write_text("raise RuntimeError('never execute')")
    with pytest.raises(ValueError, match="content mismatch"):
        c._read(tmp_path, filename)
    copy = tmp_path / "copy"
    path.rename(copy)
    path.symlink_to(copy)
    with pytest.raises(ValueError, match="unexpected WebMall link"):
        c._read(tmp_path, filename)


def test_item_url_derived_without_task_labels():
    record = {"Name": "Caméra A&amp;B 2.5", "Sale price": "11,5", "Regular price": "15.40"}
    assert c._item("2", record) == {
        "name": "Caméra A&B 2.5",
        "url": "https://shop2.test/product/camera-a-b-2-5",
        "price": "11.50",
    }
    record["Sale price"] = ""
    assert c._item("2", record)["price"] == "15.40"
    record["Regular price"] = ""
    assert c._item("2", record)["price"] == ""


def test_strict_format():
    first = "https://shop3.test/product/a"
    second = "https://shop4.test/product/b"
    expected = {first, second}
    assert c._exact(f"Offer1: {second}###Offer2: {first}/", expected)
    assert c._exact(f"{first}###{second}", expected)
    assert not c._exact(f"{first}\n{second}", expected)
    assert not c._exact(f"{first}###{second}###{second}", expected)
    assert not c._exact(f"{first}###{second}###unknown", expected)
    assert not c._exact(f"{first}###{second}?extra", expected)


def test_catalogs_and_locked_study(root):
    catalogs = c.load(root)
    assert {k: len(v) for k, v in catalogs.items()} == {"1": 1152, "2": 1095, "3": 1156, "4": 1020}
    rows = [row for shop in catalogs.values() for row in shop]
    assert all(set(r) == {"url", "price", "name"} for r in rows)
    urls = {row["url"] for row in rows}
    assert len(urls) == len(rows)
    tasks = c.tasks(root)
    assert len(tasks) == 66
    assert "Webmall_Cheapest_Offer_Specific_Requirements_Task1" not in tasks
    for case in panels31.cases("mall31"):
        data = tasks[case["task"]]
        assert set(data["answers"]) <= urls
        assert data["task"] in data["goal"]
        assert "{{" not in data["goal"] and c.FRONTEND in data["goal"]
        assert all(a not in data["goal"] for a in data["answers"])


@pytest.mark.browser
def test_upstream_form_and_checkpoint_weights(root, monkeypatch):
    monkeypatch.setenv("FRONTEND_URL", "https://unused.test")
    answers = c.tasks(root)["Webmall_Find_Specific_Product_Task1"]["answers"]
    first, second = answers
    form = c.frontend(root)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=run.chromium().get("executable_path"))
        try:
            page = browser.new_page(offline=True)
            page.route(
                "**/*",
                lambda route: route.fulfill(
                    content_type="text/html",
                    body=form if route.request.url == c.FRONTEND + "/" else "<p>Fixture</p>",
                ),
            )
            for visits, submitted, score, strict, wrong in [
                (answers, f"{second}###{first}", 1.0, True, []),
                (
                    answers,
                    f"{second}###{first}###https://shop1.test/other",
                    1.0,
                    False,
                    ["https://shop1.test/other"],
                ),
                (answers, f"{second}###{first}###{first}", 1.0, False, []),
                (answers, first, 0.6, False, []),
                ([], f"{second}###{first}", 0.8, False, []),
                ([first + "-other", second], f"{second}###{first}", 1.0, False, []),
            ]:
                grader = c.Grader(root, answers)
                page.goto(c.FRONTEND)
                assert grader.step(page)["score"] == 0
                for url in visits:
                    page.goto(url)
                    assert not grader.step(page)["done"]
                page.goto(c.FRONTEND)
                page.locator("#finalInput").fill(submitted)
                assert not grader.step(page)["done"]
                page.locator("#submitBtn").click()
                result = grader.step(page)
                assert result["submitted"] == submitted and result["done"]
                assert result["score"] == pytest.approx(score)
                assert result["wrong"] == wrong
                assert result["success"] is strict
                with pytest.raises(ValueError, match="already scored"):
                    grader.step(page)
        finally:
            browser.close()
    assert os.environ["FRONTEND_URL"] == "https://unused.test"
