"""Offline, synthetic R30 transfers across three isolated HTTPS sites.

Each case runs in a fresh Chromium context. Real navigations and native form
POSTs are fulfilled by a local allowlist; no server, DNS entry or credentials
are needed. Only the current rendered page and the human request are exposed
to the policy. The host alone keeps the fixed reference, POST bodies and
per-origin storage checks. Use make(task), reset(seed=...), step(command),
audit() and close(). These scenarios carry no public benchmark scores.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import random
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from evals.miniwob import run, todo29

# The baseline and candidate must share the exact command parser and AX adapter.
ADAPTER = "900f49ed00b7b3acbceb9bae589e0f0cd4d81690d58fa9a3f54bbcd7955ce7f8"
if hashlib.sha256(Path(todo29.__file__).read_bytes()).hexdigest() != ADAPTER:
    raise ValueError("Unexpected cross-site adapter version")

ORIGINS = ("https://harbor-files.test", "https://juniper-desk.test", "https://vale-log.test")
SOURCE, SERVICE, ARCHIVE = ORIGINS
TASKS = ("cross-dispatch", "cross-training")
CASES: list[dict] = [
    dict(task=task, seed=seed, group="cross_site") for seed in (3001, 3002, 3003) for task in TASKS
]
METHODS = ("GET", "GET", "GET", "POST", "GET", "POST")
KEY = "workspace"
STYLE = """
body{margin:0;font:18px system-ui;background:#eff3f6;color:#133246}
main{margin:44px auto;width:565px;padding:30px;background:white;border-top:5px solid var(--tone)}
h1{font-size:25px;margin:0 0 20px} p{margin:12px 0}
a,button{color:white;background:var(--tone);display:block;padding:10px 14px;
font:inherit;border:0;border-radius:5px;margin-top:16px;text-decoration:none}
input{font:inherit;border:1px solid #647980;padding:7px;width:260px}
label{display:grid;grid-template-columns:150px 1fr;align-items:center;margin:12px 0}
"""
READ = """() => Array.from(document.querySelectorAll("h1,p,a,input,button"), el => {
    const {x,y,width,height} = el.getBoundingClientRect();
    const role = {H1:"heading",P:"StaticText",A:"link",INPUT:"textbox",BUTTON:"button"};
    return {name:el.ariaLabel || el.innerText, bid:el.dataset.bid || "",
            role:el.type==="checkbox"?"checkbox":role[el.tagName],
            value:el.value, selected:false, bbox:[x,y,width,height],
            checked:el.checked, focused:document.activeElement===el};
})"""


@dataclass(frozen=True)
class Spec:
    goal: str
    title: str
    records: dict[str, dict[str, str]]
    service_fields: tuple[str, ...]
    archive_fields: tuple[str, ...]
    receipt: dict[str, str]
    service_label: str
    archive_label: str
    option: str

    @property
    def expected(self) -> list[dict[str, str]]:
        source = self.records[self.title]
        evidence = {**source, **self.receipt}
        service = {k: source[k] for k in self.service_fields}
        if self.option:
            service[self.option] = "on"
        return [
            service,
            {k: evidence[k] for k in self.archive_fields},
        ]

    @property
    def urls(self) -> list[str]:
        detail = list(self.records).index(self.title)
        return [
            SOURCE + "/",
            SOURCE + f"/records/{detail}",
            SERVICE + "/",
            SERVICE + "/receipt",
            ARCHIVE + "/",
            ARCHIVE + "/done",
        ]


def workflow(task: str, seed: int) -> Spec:
    if task not in TASKS:
        raise ValueError("unknown cross-site task")
    rng = random.Random(f"{task}/{seed}")
    if task == TASKS[0]:
        titles = ["Maple Works", "Maple Wharf", "Granite Works"]
        fields = ["Parcel", "Dock"]
        archive = ["Parcel", "Receipt"]
        receipt = ["Receipt"]
        service_label, archive_label, option = "Request pickup", "Log dispatch", ""
    else:
        titles = ["Cedar Workshop", "Cedar Seminar", "Elm Seminar"]
        fields = ["Course", "Room", "Badge"]
        archive = ["Badge", "Booking", "Seat"]
        receipt = ["Booking", "Seat"]
        service_label, archive_label, option = "Book course", "File booking", "Onsite"
    rng.shuffle(titles)
    numbers = iter(rng.sample(range(100, 1000), 20))
    records = {name: {k: f"{k[0]}{next(numbers)}" for k in [*fields, "Office"]} for name in titles}
    proof = {k: f"{k[0]}{next(numbers)}" for k in receipt}
    names = ", ".join(fields)
    rng.shuffle(fields)
    rng.shuffle(archive)
    target = titles[(seed - 1) % 3]
    choice = f"Check {option}. " if option else ""
    goal = (
        f'Open "{target}" at Harbor Files. Remember {names}. '
        f'Follow "{service_label}" and fill the matching fields with the original values. '
        f"{choice}Click Submit. Remember {', '.join(receipt)} on the receipt. "
        f'Follow "{archive_label}" and copy {", ".join(archive)} into the matching fields. '
        "Click Save."
    )
    return Spec(
        goal,
        target,
        records,
        tuple(fields),
        tuple(archive),
        proof,
        service_label,
        archive_label,
        option,
    )


def document(title: str, body: str, site: int) -> str:
    tone = ("#1d5a88", "#7a435f", "#0e6a59")[site]
    return (
        "<!doctype html><html lang=en><meta charset=utf-8>"
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'\">"
        f"<style>{STYLE}</style><main style='--tone:{tone}'><h1>{escape(title)}</h1>"
        f"{body}</main></html>"
    )


def link(bid: int, name: str, target: str) -> str:
    return f'<a data-bid="{bid}" href="{escape(target)}">{escape(name)}</a>'


def lines(mapping: dict[str, str]) -> str:
    return "".join(f"<p>{escape(k)}: {escape(v)}</p>" for k, v in mapping.items())


def form(start: int, fields: tuple[str, ...], url: str, button: str, option: str = "") -> str:
    parts = [f'<form method="post" action="{escape(url)}" autocomplete="off">']
    for i, key in enumerate(fields, start):
        name = escape(key)
        parts.append(
            f'<label>{name}<input type=text name="{name}" aria-label="{name}" '
            f'data-bid="{i}"></label>'
        )
    next_bid = start + len(fields)
    if option:
        name = escape(option)
        parts.append(
            f'<label>{name}<input type=checkbox name="{name}" aria-label="{name}" '
            f'data-bid="{next_bid}"></label>'
        )
        next_bid += 1
    parts.append(f'<button type="submit" data-bid="{next_bid}">{button}</button></form>')
    return "".join(parts)


def documents(spec: Spec) -> dict[tuple[str, str], str]:
    index = []
    site = {}
    for i, (title, record) in enumerate(spec.records.items()):
        url = SOURCE + f"/records/{i}"
        index.append(link(i + 1, title, url))
        site["GET", url] = document(
            title, lines(record) + link(12, spec.service_label, SERVICE + "/"), 0
        )
    site["GET", SOURCE + "/"] = document("Harbor Files", "".join(index), 0)
    site["GET", SERVICE + "/"] = document(
        "Juniper Desk", form(20, spec.service_fields, "/receipt", "Submit", spec.option), 1
    )
    site["POST", SERVICE + "/receipt"] = document(
        "Juniper receipt", lines(spec.receipt) + link(30, spec.archive_label, ARCHIVE + "/"), 1
    )
    site["GET", ARCHIVE + "/"] = document(
        "Vale Log", form(40, spec.archive_fields, "/done", "Save"), 2
    )
    site["POST", ARCHIVE + "/done"] = document("Submission received", "", 2)
    return site


class CrossSite:
    def __init__(self, task: str):
        if task not in TASKS:
            raise ValueError("unknown cross-site task")
        self.task = task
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
        key = req.method, req.url
        if not req.is_navigation_request() or key not in self.site:
            route.abort()
            return
        self.requests.append(key)
        if req.method == "POST":
            pairs = parse_qsl(req.post_data or "", keep_blank_values=True)
            self.unique &= len(dict(pairs)) == len(pairs)
            self.posts.append(dict(pairs))
        route.fulfill(content_type="text/html; charset=utf-8", body=self.site[key])

    def _arrival(self, tree: list[dict]):
        url = self.page.url
        if self.urls and self.urls[-1] == url:
            return
        self.urls.append(url)
        origin = self.page.evaluate("location.origin")
        if origin not in ORIGINS:
            raise ValueError("unexpected browser origin")
        # The same storage key persists on same-site transitions and must be absent
        # upon entry to each new origin. These host checks are invisible to the agent.
        prior = self.page.evaluate("(k) => localStorage.getItem(k)", KEY)
        self.isolated &= prior == (origin if origin in self.origins else None)
        if not self.origins or self.origins[-1] != origin:
            self.origins.append(origin)
        self.page.evaluate("(k) => localStorage.setItem(k,location.origin)", KEY)
        detail = [item["name"] for item in tree if item["role"] == "StaticText"]
        if url.startswith(SOURCE + "/records/"):
            self.source_seen = tree[0]["name"] == self.spec.title and detail == [
                f"{k}: {v}" for k, v in self.spec.records[self.spec.title].items()
            ]
        if url == SERVICE + "/receipt":
            self.receipt_seen = detail == [f"{k}: {v}" for k, v in self.spec.receipt.items()]

    def audit(self) -> dict:
        fields = [
            {k: len(self.posts) > i and self.posts[i].get(k) == v for k, v in ref.items()}
            for i, ref in enumerate(self.spec.expected)
        ]
        order = (
            self.urls == self.spec.urls
            and self.origins == list(ORIGINS)
            and self.requests == list(zip(METHODS, self.spec.urls, strict=True))
        )
        complete = (
            order
            and self.isolated
            and self.unique
            and self.source_seen
            and self.receipt_seen
            and self.posts == self.spec.expected
        )
        return dict(
            origins=self.origins.copy(),
            documents=len(self.urls),
            ordered=order,
            source_match=self.source_seen,
            receipt_match=self.receipt_seen,
            storage_isolated=self.isolated,
            submitted=[dict(p) for p in self.posts],
            correct=fields,
            success=complete,
        )

    def _observe(self, error: str = "") -> dict:
        tree = self.page.evaluate(READ)
        self._arrival(tree)
        self.live = {item["bid"]: item for item in tree if item["bid"]}
        extra = {
            k: dict(bbox=v["bbox"], visibility=1.0, clickable=True) for k, v in self.live.items()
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
            goal=self.spec.goal,
            axtree_object=tree,
            extra_element_properties=extra,
            screenshot=screenshot,
            last_action_error=error,
        )

    def reset(self, *, seed: int) -> tuple[dict, dict]:
        if hasattr(self, "context"):
            self.context.close()
        self.spec = workflow(self.task, seed)
        self.site = documents(self.spec)
        self.context = self.browser.new_context(
            offline=True, service_workers="block", viewport={"width": 760, "height": 540}
        )
        self.page = self.context.new_page()
        self.page.set_default_timeout(3000)
        self.context.route("**/*", self._route)
        self.done = self.source_seen = self.receipt_seen = False
        self.isolated = self.unique = True
        self.urls: list[str] = []
        self.origins: list[str] = []
        self.requests: list[tuple[str, str]] = []
        self.posts: list[dict[str, str]] = []
        self.page.goto(SOURCE + "/")
        return self._observe(), {}

    def step(self, command: str) -> tuple[dict, float, bool, bool, dict]:
        if self.done:
            raise ValueError("no active episode")
        op, bid, arg = todo29.decode(command, self.live)
        element = self.page.locator(f'[data-bid="{bid}"]')
        error = ""
        role = self.live[bid]["role"]
        try:
            if op == "fill" and role == "textbox":
                element.fill(arg)
            elif op == "press":
                element.press(arg)
            elif op in {"focus", "hover", "click", "dblclick"}:
                getattr(element, op)()
            else:
                error = "control_action_failed"
        except self.action_error:
            error = "control_action_failed"
        obs = self._observe(error)
        self.done = self.urls[-1] == ARCHIVE + "/done"
        raw = (1 if self.audit()["success"] else -1) if self.done else 0
        return obs, float(raw == 1), self.done, False, {"task_info": {"RAW_REWARD_GLOBAL": raw}}


def make(task: str):
    return CrossSite(task), todo29.flatten
