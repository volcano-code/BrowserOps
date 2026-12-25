"""Task-independent checks for the offline WebMall storefront adapter."""

import os
from pathlib import Path

import pytest

from evals.miniwob import catalog31, planner26
from evals.miniwob import mall31 as m


def catalog():
    return {
        str(i): [
            dict(
                name=f"Studio & Field Adapter WX-{j} Usb-C",
                url=f"{origin}/product/adapter-{j}-" + "x" * 64,
                price=f"{10 + j + i}.99",
            )
            for j in range(8)
        ]
        for i, origin in enumerate(m.SHOPS, 1)
    }


def test_title_retrieval_is_deterministic_and_task_independent():
    data = catalog()
    rows = data["1"]
    a = m.Search(rows)
    b = m.Search(list(reversed(rows)))
    assert not a.results(" ")
    assert not a.results("unrelated brand absent adapter")
    assert not m.Search([]).results("adapter")
    assert a.results("WX-3")[0] == rows[3]
    assert a.results("wx ３") == b.results("Wx-3")
    assert len(a.results("Adapter")) == 6
    sites = m.Storefronts(data)
    page = sites.render(m.SHOPS[0] + "/search?q=wx-3")
    assert page and rows[3]["url"] in page and "Studio &amp; Field" in page
    assert rows[3]["url"] not in (sites.render(m.SHOPS[1] + "/search?q=wx-3") or "")
    assert sites.render(m.SHOPS[1] + "/search?q=x&q=y") is None
    assert sites.render(m.SHOPS[1] + "/checkout") is None
    assert sites.render(m.SHOPS[1] + ".other.test/") is None
    data["1"][0]["url"] = "https://other.test/product/foreign"
    with pytest.raises(ValueError, match="catalogue URL"):
        m.Storefronts(data)


def test_render_escapes_names_and_query_text():
    data = catalog()
    data["1"][0]["name"] = "<Test product>"
    sites = m.Storefronts(data)
    detail = sites.render(data["1"][0]["url"])
    assert detail and "&lt;Test product&gt;" in detail
    result = sites.render(m.SHOPS[0] + "/search?q=%22%3ETest")
    assert result and "&quot;&gt;Test" in result


def test_binding_length_and_single_literal_call():
    live = {"1": "input", "41": "textarea"}
    text = "a" * 1600
    assert m.decode("click('1')", live) == ("click", "1", "")
    assert m.decode(f"fill('41', {text!r})", live) == ("fill", "41", text)
    for bad in (
        f"fill('1', {text!r})",
        f"fill('41', {text + 'b'!r})",
        "fill('41', 'a' * 20)",
        "fill('41', 'a\\nb')",
        "press('41', 'invalid')",
        "fill('41', 'a'); click('42')",
        "fill('41', other())",
    ):
        with pytest.raises(ValueError):
            m.decode(bad, live)
    with pytest.raises(ValueError):
        m.decode(f"fill('41', {text!r})", {"1": "input"})


@pytest.mark.browser
def test_four_sites_and_real_submission_against_fabricated_case(monkeypatch):
    root = os.environ.get("BROWSEROPS_WEBMALL_ROOT")
    if not root:
        pytest.skip("set BROWSEROPS_WEBMALL_ROOT to the pinned WebMall checkout")
    data = catalog()
    answers = [data[key][3]["url"] for key in ("1", "2")]
    spec = {"demo": {"answers": answers, "goal": "Practice only"}}
    monkeypatch.setattr(catalog31, "tasks", lambda _: spec)
    monkeypatch.setattr(catalog31, "load", lambda _: data)
    env, flatten = m.make(Path(root), "demo")
    try:
        for all_shops in (False, True):
            obs, _ = env.reset(seed=13)
            assert env.audit()["visited"] == [m.SHOPS[0] + "/"]
            assert not env.audit()["searched"] and not env.audit()["score"]
            assert obs["goal"] == "Practice only"
            assert "answers" not in obs and "score" not in obs
            count = 4 if all_shops else 2
            for i, origin in enumerate(m.SHOPS[:count], 1):
                if i != 1:
                    env.step(f"click('{10 + i}')")
                assert env.page.url == origin + "/"
                env.step("fill('1', 'wx-3')")
                search = "press('1', 'Enter')" if i % 2 else "click('2')"
                obs, reward, done, _, info = env.step(search)
                assert not reward and not done and not info["task_info"]["RAW_REWARD_GLOBAL"]
                text, ids = planner26.observe(obs, flatten)
                assert "WX-3" in text and "21" in ids and "/product/" not in text
                assert all(
                    row["visibility"] == 1 and 0 <= row["bbox"][1] < 930
                    for row in obs["extra_element_properties"].values()
                )
                if i <= 2:
                    obs, reward, done, _, info = env.step("click('21')")
                    page, _ = planner26.observe(obs, flatten)
                    assert answers[i - 1] in page and "Product: " in page and "Price: " in page
                    assert env.audit()["score"] > 0
                    assert not reward and not done and not info["task_info"]["RAW_REWARD_GLOBAL"]
            obs, *_ = env.step("click('15')")
            assert env.page.url == m.ANSWER
            text, ids = planner26.observe(obs, flatten)
            assert ids == ["41", "42"] and "Submit Final Result" in text
            with pytest.raises(ValueError):
                env.step("click('15')")
            env.step(f"fill('41', {'###'.join(answers)!r})")
            _, reward, done, truncated, info = env.step("click('42')")
            result = env.audit()
            assert done and not truncated and result["score"] == pytest.approx(1.0)
            assert result["visited_answers"] and result["grader_success"]
            assert result["searched"] == list(m.SHOPS[:count])
            assert result["success"] is all_shops
            assert reward == info["task_info"]["RAW_REWARD_GLOBAL"] == int(all_shops)
            with pytest.raises(ValueError, match="no active episode"):
                env.step("click('42')")
        env.reset(seed=13)
        env.step("fill('1', 'wx-3')")
        env.step("click('2')")
        env.step("click('2')")
        assert env.audit()["visited"][-1] == env.audit()["visited"][-2]
        assert env.audit()["searched"] == [m.SHOPS[0], m.SHOPS[0]]
        with pytest.raises(env.action_error):
            env.page.goto("https://unlisted.test/")
    finally:
        env.close()
