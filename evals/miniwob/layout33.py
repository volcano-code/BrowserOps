"""Synthetic layout transfer after the UI policy freeze. No external site or model access."""

from __future__ import annotations

import io
import random
from contextlib import contextmanager
from dataclasses import dataclass
from html import escape
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qsl

from PIL import Image
from playwright.sync_api import Error, sync_playwright

from evals.miniwob import cross30, run, todo29, uirun33

BASE = "https://workshop.test/"
CASES: list[dict] = [
    dict(task=task, seed=3301, group="prefilled" if i < 2 else "recovery")
    for i, task in enumerate(("studio-seating", "press-proof", "garden-label", "courier-desk"))
]

# A real DOM input event from any first valid nonempty edit triggers the stale
# draft. Neither the field's intended value nor any grader information enters JS.
REFRESH = """document.addEventListener('input', e => {
  const note = document.querySelector('p[role=status]');
  if (!note || note.textContent || !e.target.matches('input[type=text]') ||
      !e.target.value.trim() || !e.target.checkValidity()) return;
  const replacement = e.target.cloneNode();
  replacement.value = note.dataset.clear ? '' : e.target.defaultValue;
  e.target.replaceWith(replacement);
  note.textContent = 'A newer draft was loaded. Your last text edit was lost. Enter it again.';
});"""

READ = """() => Array.from(document.querySelectorAll("h1,p,a,input,button,select"), el => {
    const {x,y,width,height}=el.getBoundingClientRect();
    const role={H1:'heading',P:'StaticText',A:'link',INPUT:'textbox',
                BUTTON:'button',SELECT:'combobox'};
    return {bid:el.dataset.bid||'',role:el.type==='checkbox'?'checkbox':role[el.tagName],
            number:el.type==='number',notice:el.getAttribute('role')==='status',
            name:el.ariaLabel||el.innerText, value:el.value, selected:false,
            choices:el.options ? [...el.options].map(o=>o.text) : [],
            bbox:[x,y,width,height], checked:el.checked,focused:document.activeElement===el};
}).filter(r=>r.bbox[2] && r.bbox[3] && (r.name || r.bid))"""


def flatten(tree, **_):
    lines = []
    for row in tree:
        line = todo29.flatten([row])
        lines.append(line.replace("] textbox ", "] spinbutton ", 1) if row["number"] else line)
        for choice in row["choices"]:
            lines.append(
                f"option {choice!r}" + (", selected=True" if choice == row["value"] else "")
            )
    return "\n".join(lines)


@dataclass(frozen=True)
class Spec:
    goal: str
    pages: dict[str, str]
    expected: dict[str, str]
    route: str = ""
    recovery: bool = False


def field(key, name, value, kind="text"):
    return (
        f'<label>{name}<input data-bid="{key}" aria-label="{name}" name="{name}" '
        f'type="{kind}" value="{escape(value)}"></label>'
    )


def editor(title, fields, button, tone):
    return cross30.document(
        title,
        "<style>input[type=checkbox]{width:22px;height:22px;margin:0} "
        "select{width:180px;font:inherit} p[role=status]{color:#99311c} "
        "button[value=cancel]{background:#455b67}</style>"
        f'<form method=post action="/receipt">{fields}'
        '<div style="display:flex;gap:16px"><button data-bid=80 name=action value=cancel>'
        "Discard</button><button data-bid=81 name=action value=commit>"
        f"{button}</button></div></form>",
        tone,
    )


def scenario(task: str, seed: int) -> Spec:
    rng = random.Random(f"{seed}-{task}")
    if task == "studio-seating":
        count = str(rng.randint(31, 58))
        goal = (
            f"Set afternoon seats to {count}, keep the morning count as it is "
            "and save the schedule."
        )
        body = (
            "<style>.row{display:flex;gap:20px}.row label{display:block;}"
            ".row input{display:block;margin:10px 0;width:205px;}</style><div class=row>"
            + field(11, "Morning seats", "22", "number")
            + field(17, "Afternoon seats", "24", "number")
            + "</div>"
        )
        return Spec(
            goal,
            {"": editor("Studio schedule", body, "Save", 0)},
            {"Morning seats": "22", "Afternoon seats": count},
        )
    if task == "press-proof":
        mark = f"Edition {rng.randint(8, 29)}"
        binding = rng.choice(["Cloth", "Stapled"])
        goal = f'Publish the proof with footer "{mark}" and {binding} binding. Keep the heading.'
        body = (
            field(22, "Heading", "Spring")
            + "<label>Binding<select data-bid=23 name=Binding aria-label=Binding>"
            "<option>Wire</option><option>Stapled</option><option>Cloth</option></select></label>"
            + field(26, "Footer", "First copy")
        )
        return Spec(
            goal,
            {"": editor("Proofing bench", body, "Publish proof", 1)},
            {"Heading": "Spring", "Footer": mark, "Binding": binding},
        )
    if task == "garden-label":
        alias = f"Fern {rng.randint(110, 399)}"
        goal = f'Use "{alias}" as the plant label and confirm it.'
        body = (
            '<p role="status" data-clear="true"></p><fieldset><legend>Display card</legend>'
            + field(30, "Plant label", "New plant")
            + "</fieldset>"
        )
        return Spec(
            goal,
            {"": editor("Greenhouse", body, "Confirm", 2)},
            {"Plant label": alias},
            recovery=True,
        )
    if task == "courier-desk":
        tag = f"Box {rng.randint(501, 799)}"
        orders = ["Maple lane", "Maple quay", "Meadow lane"]
        route = rng.choice(orders)
        goal = f'Open "{route}". Set the crate tag to "{tag}", enable Cushioning and dispatch.'
        pages = {}
        links = []
        for i, name in enumerate(orders, 1):
            path = f"order-{i}"
            links.append(cross30.link(i, name, "/" + path))
            body = (
                field(43, "Crate tag", "Unmarked")
                + """<label>Cushioning<input
            type=checkbox name=Cushioning aria-label=Cushioning data-bid=45></label>
            <p role="status"></p>"""
            )
            pages[path] = editor(name, body, "Dispatch", 1)
        pages[""] = cross30.document("Outgoing crates", "".join(links), 0)
        return Spec(
            goal,
            pages,
            {"Crate tag": tag, "Cushioning": "on"},
            f"order-{orders.index(route) + 1}",
            True,
        )
    raise ValueError("unknown layout")


class Pixels(bytes):
    """Expose RGB bytes to both the PIL frame encoder and the shape-only UI sensor."""

    shape: tuple[int, int, int]

    @property
    def __array_interface__(self):
        return {"shape": self.shape, "typestr": "|u1", "version": 3}


class Layout:
    def __init__(self, task):
        self.task = task
        self.driver = sync_playwright().start()
        try:
            self.browser = self.driver.chromium.launch(
                executable_path=run.chromium().get("executable_path")
            )
        except BaseException:
            self.driver.stop()
            raise

    def close(self):
        try:
            self.browser.close()
        finally:
            self.driver.stop()

    def route(self, route):
        request = route.request
        if not request.is_navigation_request() or not request.url.startswith(BASE):
            return route.abort()
        path = request.url[len(BASE) :]
        if request.method == "GET" and path in self.spec.pages:
            self.visits.append(path)
            body = self.spec.pages[path]
        elif request.method == "POST" and path == "receipt":
            self.posts.append(parse_qsl(request.post_data or "", keep_blank_values=True))
            body = cross30.document("Request received", "", 2)
        else:
            return route.abort()
        route.fulfill(content_type="text/html; charset=utf-8", body=body)

    def reset(self, *, seed):
        if hasattr(self, "context"):
            self.context.close()
        self.spec = scenario(self.task, seed)
        self.visits: list[str] = []
        self.posts: list[list[tuple[str, str]]] = []
        self.lost = False
        self.context = self.browser.new_context(
            offline=True, service_workers="block", viewport={"width": 800, "height": 620}
        )
        self.context.route("**/*", self.route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(2500)
        self.page.add_init_script(REFRESH)
        self.page.goto(BASE)
        return self.observe(), {}

    def observe(self, error=""):
        rows = self.page.evaluate(READ)
        self.live = {r["bid"]: r for r in rows if r["bid"]}
        self.lost |= any(r["notice"] and r["name"] for r in rows)
        png = self.page.screenshot(animations="disabled", caret="hide")
        with Image.open(io.BytesIO(png)) as image:
            pixels = Pixels(image.convert("RGB").tobytes())
            pixels.shape = (image.height, image.width, 3)
        return dict(
            goal=self.spec.goal,
            axtree_object=rows,
            extra_element_properties={
                k: dict(bbox=r["bbox"], visibility=1.0) for k, r in self.live.items()
            },
            screenshot=pixels,
            last_action_error=error,
        )

    def step(self, cmd):
        if self.posts:
            raise ValueError("episode finished")
        op, bid, arg = todo29.decode(cmd, self.live)
        element = self.page.locator(f'[data-bid="{bid}"]')
        role = self.live[bid]["role"]
        error = ""
        try:
            if op == "fill" and role == "textbox":
                element.fill(arg)
            elif op == "select_option" and arg in self.live[bid]["choices"]:
                element.select_option(label=arg)
            elif op == "press":
                element.press(arg)
            elif op in {"click", "hover", "focus", "dblclick"}:
                getattr(element, op)()
            else:
                error = "invalid_control"
        except Error:
            error = "control_action_failed"
        obs = self.observe(error)
        done = bool(self.posts)
        raw = (1 if self.success() else -1) if done else 0
        return obs, float(raw == 1), done, False, dict(task_info=dict(RAW_REWARD_GLOBAL=raw))

    def success(self):
        path = [""] + ([self.spec.route] if self.spec.route else [])
        expected = {**self.spec.expected, "action": "commit"}
        return (
            self.visits == path
            and self.page.url == BASE + "receipt"
            and len(self.posts) == 1
            and sorted(self.posts[0]) == sorted(expected.items())
            and self.lost == self.spec.recovery
        )


@contextmanager
def _adapter():
    # Only rebind the runner's two module references for this isolated process.
    env = SimpleNamespace(environment=lambda url, task: (Layout(task), flatten))
    with (
        patch.object(uirun33, "run29", env),
        patch.object(uirun33, "run", SimpleNamespace(html_url=lambda root: BASE)),
    ):
        yield


def execute(folder: Path, case: dict, arm: str, ask):
    if case not in CASES:
        raise ValueError("unregistered layout")
    with _adapter():
        return uirun33.execute(folder, Path("."), case, arm, ask)


def replay(row: dict, arm: str):
    if not any(all(row[k] == v for k, v in case.items()) for case in CASES):
        raise ValueError("unregistered layout")
    with _adapter():
        return uirun33.replay(Path("."), row, arm)
