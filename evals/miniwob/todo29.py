"""Playwright TodoMVC offline adapter for eight upstream end-to-end scenarios.

Site: https://demo.playwright.dev/todomvc/ (unaltered, pinned byte-for-byte).
Tasks: https://github.com/microsoft/playwright-python/tree/8c29501ba6a16364189f8e0148eeef1e7aa443d8/examples/todomvc/mvctests
Fetch once with python -m evals.miniwob.todo29 DIR. Set BROWSEROPS_TODO_ROOT=DIR
before running. Only the CLI downloader uses network access. The browser uses
a fresh offline context with a static route over the five verified app files.

The controller must perform the upstream three-entry fixture too. The actual
tests are reference material, not executed as agent code. The host checks the
rendered list and persisted state at ordered checkpoints. One fixed instance
per scenario. No random variants, external accounts or MiniWoB rewards.
"""

from __future__ import annotations

import argparse
import ast
import base64
import hashlib
import importlib
import io
import os
from pathlib import Path
from typing import Any

import httpx

from evals.miniwob import run

SITE = "https://demo.playwright.dev/todomvc/"
COMMIT = "8c29501ba6a16364189f8e0148eeef1e7aa443d8"
ASSETS = {
    "index.html": "d84724f9a3b5de3a6cf87b79d3efda1156663e964bba4e43f18b3755fee2ff36",
    "base.css": "5c67ddc771b558bc07b58695c9c4b7f663d2ba813edb4810341799c47ba0822d",
    "index.css": "d7ebcb5a6adfe097c9c355e9a2548eacf000e3c70b061346b5550617dfacc3fe",
    "js/director.js": "14865b5da5286e38fee44584f0eaa228f16e66d34829e1d53ab593c61fe98cac",
    "js/bundle.js": "0e639b342c23262b71c7f41d353aa7d16a69ea0563ceeda1ab7f04beb870b07b",
}
REFERENCES = {
    "utils.py": "4cf98863b65bcf063667c80e90a63b0096b65b56c0415a069c7df7e4f0911a57",
    "test_routing.py": "3c624e471b031143c0793e1965500449f839a8e71a0101515197d23247260f7c",
    "test_clear_completed_button.py": (
        "58493c73bfed1b7091035a4d25d24a3a8080dbda46864bc36bd1b94bbf4aeb1c"
    ),
    "test_editing.py": "1034988cf275b8ead7bf9ac6bdb9bee5eb7458e95be2b3082aaa1dc673993fa4",
    "test_mark_all_as_completed.py": (
        "4f4daa245c0be668f5ae8a1ef62bad90907fc5ff48a9266cf602e3e0f6a8106c"
    ),
}
MANIFEST = {**ASSETS, **{"tests/" + name: sha for name, sha in REFERENCES.items()}}


def fetch(directory: Path) -> None:
    """Fetch static site and reference tests. Never replace different files."""
    with httpx.Client(timeout=30, follow_redirects=True) as client:
        for name, sha in MANIFEST.items():
            path = directory / name
            if path.exists():
                if hashlib.sha256(path.read_bytes()).hexdigest() != sha:
                    raise ValueError(f"unexpected file {path}")
                continue
            if name in ASSETS:
                data = client.get(SITE + name).raise_for_status().content
            else:
                url = "https://api.github.com/repos/microsoft/playwright-python/contents/"
                url += "examples/todomvc/mvctests/" + path.name
                result = client.get(url, params={"ref": COMMIT}).raise_for_status().json()
                data = base64.b64decode(result["content"])
            if hashlib.sha256(data).hexdigest() != sha:
                raise ValueError(f"web resource changed: {name}")
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as f:
                f.write(data)


def assets(directory: Path) -> dict[str, bytes]:
    site = {}
    for name, sha in MANIFEST.items():
        path = directory / name
        if path.is_symlink() or not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError(f"unexpected link: {name}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != sha:
            raise ValueError(f"TodoMVC content mismatch: {name}")
        if name in ASSETS:
            site[SITE + ("" if name == "index.html" else name)] = data
    return site


# Descriptions of upstream test steps, including the create_default_todos fixture.
ITEMS = ("buy some cheese", "feed the cat", "book a doctors appointment")
EDIT = "buy some sausages"
PREFIX = (
    "Add these todos in order: " + ", ".join(f'"{x}"' for x in ITEMS) + ". Press Enter after each. "
)
MARK = f'Mark "{ITEMS[1]}" as completed. '
GOALS = {
    # test_routing.py: display active, completed, and all items, respectively.
    "todo-active": MARK + "Show the Active view.",
    "todo-completed": MARK + "Show the Completed view.",
    "todo-all": MARK + "Visit Active, then Completed, then return to All.",
    # test_clear_completed_button.py: clear completed items when clicked.
    "todo-clear": MARK + 'Click "Clear completed".',
    # test_editing.py: save edits on blur, cancel edits on Escape.
    "todo-edit": f'Double-click "{ITEMS[1]}" to edit it. Replace its text with "{EDIT}". '
    "Press Tab to save by leaving the field.",
    "todo-cancel": f'Double-click "{ITEMS[1]}" to edit it. Press Escape to cancel editing.',
    # test_mark_all_as_completed.py: mark all, and update the bulk checkbox.
    "todo-bulk": 'Click "Mark all as complete".',
    "todo-recheck": 'Click "Mark all as complete". '
    f'Uncheck "{ITEMS[0]}". Check "{ITEMS[0]}" again.',
}
TASKS = tuple(GOALS)
KEYS = {"Enter", "Escape", "Tab", "ArrowDown", "ArrowUp", "PageDown", "PageUp", "End", "Home"}


def decode(command: str, live: dict) -> tuple[str, str, str]:
    """Allow only canonical single commands on visible elements. Never evaluate input."""
    if not isinstance(command, str) or len(command) > 512:
        raise ValueError("invalid command")
    try:
        node = ast.parse(command, mode="eval").body
    except (SyntaxError, RecursionError) as exc:
        raise ValueError("invalid command") from exc
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.keywords:
        raise ValueError("expected a single tool call")
    action = node.func.id
    if action not in {"click", "focus", "fill", "select_option", "dblclick", "press", "hover"}:
        raise ValueError("unknown command")
    nargs = 2 if action in {"fill", "select_option", "press"} else 1
    args = [x.value for x in node.args if isinstance(x, ast.Constant) and type(x.value) is str]
    if len(args) != len(node.args) or len(args) != nargs or args[0] not in live:
        raise ValueError("invalid arguments")
    if command != f"{action}({', '.join(map(repr, args))})":
        raise ValueError("noncanonical action")
    value = args[1] if nargs == 2 else ""
    if len(value) > 160 or not value.isprintable() or (action == "press" and value not in KEYS):
        raise ValueError("invalid key or value")
    return action, args[0], value


# Project visible DOM into BrowserGym-style control rows. Pair each toggle with
# its adjacent rendered label. No storage, test identifiers or DOM mutation.
OBSERVE = """() => {
    const rows = [];
    function add(id, role, selector, name, check) {
        const e = document.querySelector(selector);
        if (!e || !e.getClientRects().length) return;
        const {x,y,width,height} = e.getBoundingClientRect();
        rows.push({bid: id ? String(id) : '', role, selector,
            name: name ?? e.innerText, bbox:[x,y,width,height],
            checked: (check || e).checked, focused:e===document.activeElement,
            selected:e.classList.contains('selected'), value:e.value});
    }
    add(0,'heading','.header h1');
    add(1,'textbox','.new-todo',document.querySelector('.new-todo').placeholder);
    add(2,'checkbox','.toggle-all + label',null,document.querySelector('.toggle-all'));
    document.querySelectorAll('.todo-list li').forEach((li,i)=>{
        const s = '.todo-list li:nth-child('+(i+1)+') ';
        const id = 3 + 4*i;
        add(id,'checkbox',s+'.toggle',li.querySelector('label').innerText);
        add(id+1,'label',s+'label');
        add(id+2,'textbox',s+'.edit',li.querySelector('.edit').ariaLabel);
        add(id+3,'button',s+'.destroy',li.querySelector('.destroy').ariaLabel);
    });
    add(0,'StaticText','.todo-count');
    document.querySelectorAll('.filters a').forEach((a,i)=>{
        add(90+i,'link','.filters li:nth-child('+(i+1)+') a');
    });
    add(93,'button','.clear-completed');
    add(0,'StaticText','.info p:first-child');
    return rows;
}"""


def flatten(tree: list[dict], **_: Any) -> str:
    lines = []
    for control in tree:
        role, bid = control["role"], control["bid"]
        line = f"{role} {control['name']!r}"
        if bid:
            line = f"[{bid}] " + line
            if role == "textbox" and control["value"]:
                line += f" value={control['value']!r}"
            line += ", clickable"
            if control["focused"]:
                line += ", focused"
            if role == "checkbox":
                line += f", checked='{str(control['checked']).lower()}'"
            if control["selected"]:
                line += ", selected=True"
        lines.append(line)
    return "\n".join(lines)


# Host-only oracle. Check rendered order, underlying titles and completion
# flags, class state, selected filter and location. Random app UUIDs are ignored.
GRADE = """() => {
    const rows = [...document.querySelectorAll('.todo-list li')];
    return {
        stored: JSON.parse(localStorage.getItem('react-todos') || '[]')
            .map(x => [x.title, x.completed]),
        rows:rows.map(li => [li.querySelector('label').textContent,
                            li.classList.contains('completed')]),
        edit:rows.findIndex(li => li.classList.contains('editing')),
        value:document.querySelector('.editing .edit')?.value,
        filter:document.querySelector('.filters a.selected')?.innerText,
        hash:location.hash, all:document.querySelector('.toggle-all')?.checked
    }
}"""


def matches(state: dict, names=ITEMS, checked=(), view="All", edit=-1) -> bool:
    stored = [[x, i in checked] for i, x in enumerate(names)]
    shown = [item for item in stored if view == "All" or item[1] == (view == "Completed")]
    return (
        state["stored"] == stored
        and state["rows"] == shown
        and state.get("filter") == view
        and state["hash"] == ("#/" if view == "All" else "#/" + view.lower())
        and state.get("all") == all(flag for _, flag in stored)
        and state["edit"] == edit
    )


def checkpoint(
    task: str, phase: int, state: dict, op: str, key: str, value: str
) -> tuple[int, bool]:
    """Ordered assertions prevent credit for the right view with the wrong history."""
    stay = (phase, False)
    advance = (phase + 1, False)
    if phase == 0:
        return advance if matches(state) else stay
    if task in {"todo-bulk", "todo-recheck"}:
        if phase == 1:
            if (op, key) != ("click", "2") or not matches(state, checked=(0, 1, 2)):
                return stay
            return phase + 1, task == "todo-bulk"
        if phase == 2:
            return advance if matches(state, checked=(1, 2)) else stay
        return phase, key == "3" and matches(state, checked=(0, 1, 2))
    if task in {"todo-edit", "todo-cancel"}:
        if phase == 1:
            return advance if op == "dblclick" and matches(state, edit=1) else stay
        if task == "todo-cancel":
            return phase, (op, key, value) == ("press", "9", "Escape") and matches(state)
        if phase == 2:
            return advance if matches(state, edit=1) and state.get("value") == EDIT else stay
        saved = matches(state, names=(ITEMS[0], EDIT, ITEMS[2]))
        return phase, saved and (op, key, value) == ("press", "9", "Tab")
    if phase == 1:
        return advance if matches(state, checked=(1,)) else stay
    if task == "todo-clear":
        return phase, (op, key) == ("click", "93") and matches(state, names=(ITEMS[0], ITEMS[2]))
    views = {
        "todo-active": ["Active"],
        "todo-completed": ["Completed"],
        "todo-all": ["Active", "Completed", "All"],
    }[task]
    if matches(state, checked=(1,), view=views[phase - 2]):
        return phase + 1, phase - 1 == len(views)
    return stay


class Todo:
    def __init__(self, task: str):
        if task not in TASKS:
            raise ValueError("unknown TodoMVC scenario")
        if not os.environ.get("BROWSEROPS_TODO_ROOT"):
            raise ValueError("set BROWSEROPS_TODO_ROOT to the pinned TodoMVC snapshot")
        self.site = assets(Path(os.environ["BROWSEROPS_TODO_ROOT"]))
        self.task = task
        self.done = True
        pw = importlib.import_module("playwright.sync_api")
        self.action_error = pw.Error
        self.driver = pw.sync_playwright().start()
        try:
            self.browser = self.driver.chromium.launch(**run.chromium())
        except BaseException:
            self.driver.stop()
            raise

    def close(self) -> None:
        try:
            self.browser.close()
        finally:
            self.driver.stop()

    def _serve(self, route: Any) -> None:
        url = route.request.url
        if route.request.method != "GET" or url not in self.site:
            route.abort()
            return
        kind = (
            "text/javascript"
            if url.endswith(".js")
            else ("text/css" if url.endswith(".css") else "text/html")
        )
        route.fulfill(content_type=kind, body=self.site[url])

    def reset(self, *, seed: int) -> tuple[dict, dict]:
        if hasattr(self, "page"):
            self.page.close()
        self.phase, self.done = 0, False
        self.page = self.browser.new_page(
            offline=True, service_workers="block", viewport={"width": 780, "height": 700}
        )
        self.page.set_default_timeout(2500)
        self.page.route("**/*", self._serve)
        self.page.goto(SITE)
        self.page.wait_for_selector(".new-todo")
        return self._observe(), {}

    def _observe(self, error: str = "") -> dict:
        tree = self.page.evaluate(OBSERVE)
        self.live = {x["bid"]: x.pop("selector") for x in tree if x["bid"]}
        for node in tree:
            node.pop("selector", None)
        extra = {
            x["bid"]: {"bbox": x["bbox"], "clickable": True, "visibility": 1.0}
            for x in tree
            if x["bid"]
        }
        png = self.page.screenshot(animations="disabled", caret="hide")
        try:
            image = importlib.import_module("PIL.Image")
            numpy = importlib.import_module("numpy")
        except ImportError:
            screenshot = png
        else:
            screenshot = numpy.asarray(image.open(io.BytesIO(png)).convert("RGB"))
        return {
            "goal": PREFIX + GOALS[self.task],
            "axtree_object": tree,
            "extra_element_properties": extra,
            "screenshot": screenshot,
            "last_action_error": error,
        }

    def step(self, command: str) -> tuple[dict, float, bool, bool, dict]:
        if self.done:
            raise ValueError("no active episode")
        op, key, value = decode(command, self.live)
        locator = self.page.locator(self.live[key])
        error = ""
        try:
            if op in {"click", "focus", "dblclick", "hover"}:
                getattr(locator, op)()
            elif op == "fill":
                locator.fill(value)
            elif op == "press":
                locator.press(value)
            else:
                raise ValueError("no select element")
            # Wait until the asynchronous hash router has rendered its new filter.
            self.page.wait_for_function("""() => {
                const a = document.querySelector('.filters .selected');
                return !a || a.hash === location.hash;
            }""")
        except (self.action_error, ValueError):
            error = "control_action_failed"
        if not error:
            state = self.page.evaluate(GRADE)
            self.phase, self.done = checkpoint(self.task, self.phase, state, op, key, value)
        reward = int(self.done)
        return (
            self._observe(error),
            float(reward),
            self.done,
            False,
            {"task_info": {"RAW_REWARD_GLOBAL": reward}},
        )


def make(task: str, seed: int = 0):
    return Todo(task), flatten


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    fetch(args.directory)
    assets(args.directory)
