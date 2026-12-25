"""Offline WebMall search adaptation.

Real Chromium follows GET links between four local catalogue origins and an
unaltered upstream answer form. Search uses only product names from the full
catalogues. The controller sees neither the reference nor the grader's state.
These pages replace WooCommerce, so this is not an official WebMall score.
"""

from __future__ import annotations

import ast
import importlib
import io
import math
import re
import unicodedata
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from evals.miniwob import catalog31, run, todo29

SHOPS = tuple(f"https://shop{number}.test" for number in range(1, 5))
ANSWER = "https://answer.test/"
TONES = ("#205095", "#704173", "#09695a", "#875014")
STYLE = """
*{box-sizing:border-box}
body{margin:0;font:16px/1.4 system-ui,sans-serif;background:#f4f6f9;color:#163149}
main{margin:24px auto;width:960px;padding:24px 32px;background:white;
border-top:5px solid var(--tone)}
h1{margin:0;font-size:28px}p{overflow-wrap:anywhere;margin:6px 0}
nav,form{display:flex;gap:12px;margin:18px 0}
input,button,a{font:inherit;padding:8px 14px;border-radius:5px}
input{border:1px solid #66809a;flex:1}
button{color:white;background:var(--tone);border:0}
a{color:var(--tone);display:block;background:#f1f5fa;overflow-wrap:anywhere;text-decoration:none}
a:hover,a:focus{text-decoration:underline}
section a{margin-top:8px;border-left:3px solid var(--tone)}
address{font:14px/1.35 monospace;overflow-wrap:anywhere;color:#506276;margin-top:6px}
"""

# Only rendered text, visible fields, browser location and bounds. Product links
# deliberately do not reveal the destination URL until opened by the agent.
READ = """() => {
    const rows = [{name:"URL: " + location.href, role:"StaticText", bid:""}];
    const roles = {H1:"heading", P:"StaticText", A:"link", INPUT:"textbox",
                   TEXTAREA:"textbox", BUTTON:"button", DIV:"StaticText"};
    const selectors = "h1,p,a,input,button,textarea,#submittedResult";
    for (const el of document.querySelectorAll(selectors)) {
        const {x,y,width,height} = el.getBoundingClientRect();
        if (!width || !height || y+height<0 || y>=innerHeight) continue;
        const bid = el.dataset.bid || ({finalInput:"41",submitBtn:"42"})[el.id] || "";
        rows.push({name:el.ariaLabel || el.placeholder || el.innerText,
            bid:el.disabled ? "" : bid, role:roles[el.tagName],
            selector:el.id ? "#" + el.id : '[data-bid="' + bid + '"]',
            selected:false, value:el.value, bbox:[x,y,width,height],
            focused:document.activeElement===el});
    }
    return rows;
}"""


def tokens(text: str) -> list[str]:
    """Case and punctuation insensitive, including alphanumeric model codes."""
    return re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text.casefold()))


class Search:
    """Title-only BM25 ranking with a minimum overlap and deterministic ties."""

    def __init__(self, products: list[dict[str, str]]):
        self.index = [(p, Counter(tokens(p["name"]))) for p in products]
        self.frequency = Counter(t for _, doc in self.index for t in doc)
        self.average = sum(doc.total() for _, doc in self.index) / max(1, len(self.index))

    def results(self, query: str) -> list[dict[str, str]]:
        words = set(tokens(query))
        if not words or not self.average:
            return []
        weights = {w: math.log((len(self.index) + 1) / (self.frequency[w] + 0.5)) for w in words}
        scored = []
        for product, doc in self.index:
            common = sorted(words.intersection(doc))
            if len(common) < math.ceil(0.5 * len(words)):
                continue
            normalization = 1.2 * (0.25 + 0.75 * doc.total() / self.average)
            score = sum(weights[w] * doc[w] * 2.2 / (doc[w] + normalization) for w in common)
            scored.append((score, product))
        scored.sort(key=lambda pair: (-pair[0], pair[1]["url"]))
        return [p for _, p in scored[:6]]


def decode(command: str, live: dict) -> tuple[str, str, str]:
    """Allow a longer literal only for the solution form's URL list."""
    try:
        return todo29.decode(command, live)
    except ValueError:
        if not isinstance(command, str) or len(command) > 1800 or "41" not in live:
            raise
    try:
        node = ast.parse(command, mode="eval").body
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("invalid solution command") from exc
    if (
        not isinstance(node, ast.Call)
        or not isinstance(node.func, ast.Name)
        or node.func.id != "fill"
        or node.keywords
        or len(node.args) != 2
        or not isinstance(node.args[1], ast.Constant)
        or type(node.args[1].value) is not str
    ):
        raise ValueError("invalid solution arguments")
    value = node.args[1].value
    if command != f"fill('41', {value!r})" or len(value) > 1600 or not value.isprintable():
        raise ValueError("noncanonical solution")
    return "fill", "41", value


def link(bid: int, url: str, title: str) -> str:
    return f'<a data-bid="{bid}" href="{escape(url)}">{escape(title)}</a>'


def amount(p: dict[str, str]) -> str:
    return p["price"] or "unavailable"


def search_terms(url: str) -> str | None:
    parts = urlsplit(url)
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    if parts.path == "/search" and len(pairs) == 1 and pairs[0][0] == "q":
        return pairs[0][1].strip()
    return None


class Storefronts:
    """Task-blind, read-only sites. No reference IDs enter retrieval or rendering."""

    def __init__(self, data: dict[str, list[dict[str, str]]]):
        self.engines = {shop: Search(data[str(i)]) for i, shop in enumerate(SHOPS, 1)}
        self.products = {p["url"]: p for records in data.values() for p in records}
        for i, shop in enumerate(SHOPS, 1):
            if any(not p["url"].startswith(shop + "/product/") for p in data[str(i)]):
                raise ValueError("unexpected catalogue URL")

    def render(self, url: str, referer: str = "") -> str | None:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in SHOPS:
            return None
        index = SHOPS.index(origin)
        query = search_terms(url)
        page = ""
        if url in self.products:
            p = self.products[url]
            page = f"<p>Product: {escape(p['name'])}</p><p>Price: {escape(amount(p))}</p>"
            if referer.startswith(origin + "/search?") and search_terms(referer):
                page += link(30, referer, "Back to results")
        elif query is not None:
            found = self.engines[origin].results(query)
            page = "<p>Search results</p>" if found else "<p>No results. Try fewer terms.</p>"
            for bid, item in enumerate(found, 21):
                page += link(bid, item["url"], f"{item['name']} | Price: {amount(item)}")
        elif url != origin + "/":
            return None
        nav = "".join(
            link(i + 10, shop + "/", f"Shop {i}")
            for i, shop in enumerate(SHOPS, 1)
            if origin != shop
        )
        nav += link(15, ANSWER, "Solution")
        return (
            "<!doctype html><html lang=en><meta charset=utf-8>"
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
            "style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'\">"
            f"<style>{STYLE}</style><main style='--tone:{TONES[index]}'>"
            f"<h1>Shop {index + 1}</h1><address>URL: {escape(url)}</address>"
            '<form action="/search" method="get" autocomplete="off">'
            '<input type=text data-bid="1" placeholder="Search products" '
            f'aria-label="Search products" name="q" maxlength=160 value="{escape(query or "")}" '
            'required><button type="submit" data-bid="2">Search</button></form>'
            f"<nav>{nav}</nav><section>{page}</section></main></html>"
        )


class Mall:
    def __init__(self, root: Path, task: str):
        specs = catalog31.tasks(root)
        if task not in specs:
            raise ValueError("unknown WebMall task")
        self.root = root
        self.goal = specs[task]["goal"]
        self.answers = specs[task]["answers"]
        self.stores = Storefronts(catalog31.load(root))
        self.frontend = catalog31.frontend(root)
        self.done = True
        pw = importlib.import_module("playwright.sync_api")
        self.driver = pw.sync_playwright().start()
        self.action_error = pw.Error
        try:
            self.browser = self.driver.chromium.launch(**run.chromium())
        except BaseException:
            self.driver.stop()
            raise

    def close(self):
        try:
            self.browser.close()
        finally:
            self.driver.stop()

    def _route(self, route: Any):
        req = route.request
        if req.method != "GET" or not req.is_navigation_request():
            route.abort()
            return
        if req.url == ANSWER:
            page = self.frontend
        else:
            page = self.stores.render(req.url, req.headers.get("referer", ""))
        if page is None:
            route.abort()
            return
        route.fulfill(content_type="text/html; charset=utf-8", body=page)

    def _arrived(self, frame: Any):
        if frame != self.page.main_frame:
            return
        url = frame.url
        if url != ANSWER and not any(url.startswith(o + "/") for o in SHOPS):
            return
        self.visited.append(url)
        if tokens(search_terms(url) or ""):
            self.searched.append(url.split("/search?", 1)[0])

    def reset(self, *, seed: int) -> tuple[dict, dict]:
        if hasattr(self, "context"):
            self.context.close()
        self.grader = catalog31.Grader(self.root, self.answers)
        self.context = self.browser.new_context(
            offline=True, service_workers="block", viewport={"width": 1050, "height": 930}
        )
        self.context.route("**/*", self._route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(3000)
        self.visited: list[str] = []
        self.searched: list[str] = []
        self.page.on("framenavigated", self._arrived)
        self.page.goto(SHOPS[0] + "/")
        self.done = False
        self.result = self.grader.step(self.page)
        return self._observe(), {}

    def audit(self) -> dict:
        searched_all = set(self.searched) == set(SHOPS)
        visited_answers = bool(self.answers) and set(self.answers).issubset(self.visited)
        success = bool(
            self.done
            and self.result["success"]
            and self.result["score"] >= 1 - 1e-6
            and not self.result["wrong"]
            and searched_all
            and visited_answers
        )
        return {
            **self.result,
            "grader_success": self.result["success"],
            "visited": self.visited.copy(),
            "searched": self.searched.copy(),
            "searched_all": searched_all,
            "visited_answers": visited_answers,
            "success": success,
        }

    def _observe(self, error: str = "") -> dict:
        tree = self.page.evaluate(READ)
        self.live = {n["bid"]: n.pop("selector") for n in tree if n["bid"]}
        for n in tree:
            n.pop("selector", None)
        extra = {
            n["bid"]: {"bbox": n["bbox"], "visibility": 1.0, "clickable": True}
            for n in tree
            if n["bid"]
        }
        png = self.page.screenshot(animations="disabled", caret="hide")
        try:
            np = importlib.import_module("numpy")
            image = importlib.import_module("PIL.Image")
        except ImportError:
            screenshot = png
        else:
            screenshot = np.asarray(image.open(io.BytesIO(png)).convert("RGB"))
        return dict(
            goal=self.goal,
            axtree_object=tree,
            extra_element_properties=extra,
            screenshot=screenshot,
            last_action_error=error,
        )

    def step(self, command: str) -> tuple[dict, float, bool, bool, dict]:
        if self.done:
            raise ValueError("no active episode")
        op, key, value = decode(command, self.live)
        el = self.page.locator(self.live[key])
        error = ""
        try:
            if op in {"hover", "click", "focus", "dblclick"}:
                getattr(el, op)()
            elif op == "fill":
                el.fill(value)
            elif op == "press":
                el.press(value)
            else:
                error = "control_action_failed"
            self.page.wait_for_load_state("domcontentloaded")
        except self.action_error:
            error = "control_action_failed"
        self.result = self.grader.step(self.page)
        self.done = bool(self.result["done"])
        reward = int(self.audit()["success"])
        return (
            self._observe(error),
            float(reward),
            self.done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": reward}},
        )


def make(root: Path, task: str):
    return Mall(root, task), todo29.flatten
