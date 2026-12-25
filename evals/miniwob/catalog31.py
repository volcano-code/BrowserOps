"""WebMall read-only data and scoring adapter for an offline, re-rendered shop UI.

Pin the upstream WebMall data and its BrowserGym submodule independently.
The search side receives only load(). The independent host keeps task labels,
official checkpoint state and the additional strict submission check.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import html
import io
import json
import logging
import re
import unicodedata
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from playwright.sync_api import Page

COMMIT = "2697d35cdfcfedcf1ade89b7ad86722db8daa8a7"
BROWSERGYM = "1aaef63d737308144f13b32e37ab5dbc3688d070"
PREFIX = "Browsergym/browsergym/webmall/src/browsergym/webmall/"
FRONTEND = "https://answer.test"
SHOPS = {"1": "E-Store Athletes", "2": "TechTalk", "3": "CamelCases", "4": "Hardware Cafe"}
CSV_HASHES = (
    "0de565d5fd1cbbce02d5ef28065b7e3202f3edda50c0a8a51abe253150687d6e",
    "b59b967c10522b1babdc76aa4d27831910bf1cdf1a6e495b96c42cb08bf3971b",
    "e2bc21f222752745b6682d394b6a53cf8be58e1ae79abf45009bfff24237330e",
    "8153de8cc117af5f0de25a4df0d04af54a5f94b68fdfff335e182d90f2f3d8c8",
)
MANIFEST = {
    **{f"product_data/webmall_{i}.csv": sha for i, sha in enumerate(CSV_HASHES, 1)},
    "docker_all/index.html": "93eb6e8e8313f12f6b5f9949612c59a9ed6cc81de1c3e4bf6508cdfd36e474b6",
    PREFIX + "task_sets.json": "e1d7af45db32293a0c508317ec756c845c6724105189ac96eca8223db49146ce",
    PREFIX + "checkpoints.py": "8d36a60d6733d4b52fc1a91177c673d1441047001a3976fb5a9f3261cf1eeef9",
    PREFIX + "evaluator.py": "999783fbfcffdc776742251d255b0c2e3cbc7e73cf7660f918c06fa6a6726d52",
}


def _read(root: Path, name: str) -> str:
    path = root / name
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"unexpected WebMall link: {name}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != MANIFEST[name]:
        raise ValueError(f"WebMall content mismatch: {name}")
    return data.decode("utf-8")


def frontend(root: Path) -> str:
    return _read(root, "docker_all/index.html")


def _item(shop: str, row: dict[str, str]) -> dict[str, str]:
    name = html.unescape(row["Name"])
    ascii_name = unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode()
    slug = re.sub("[^a-z0-9]+", "-", ascii_name).strip("-")
    price = (row["Sale price"] or row["Regular price"]).replace(",", ".")
    return {
        "name": name,
        "url": f"https://shop{shop}.test/product/{slug}",
        "price": format(Decimal(price), ".2f") if price else "",
    }


def load(root: Path) -> dict[str, list[dict[str, str]]]:
    """Derive URLs from product names alone, including items without prices."""
    catalogs = {}
    for shop in SHOPS:
        data = _read(root, f"product_data/webmall_{shop}.csv")
        items = [_item(shop, row) for row in csv.DictReader(io.StringIO(data, newline=""))]
        if len({r["url"] for r in items}) != len(items):
            raise ValueError("ambiguous shop product URLs")
        catalogs[shop] = items
    return catalogs


def _expand(value: str) -> str:
    for i, label in SHOPS.items():
        value = value.replace("{{URL_" + i + "}}", f"https://shop{i}.test")
        value = value.replace(f"Shop{i}", label)
    return value.replace("{{URL_5}}", FRONTEND).replace("\\n", "\n")


def tasks(root: Path) -> dict[str, dict[str, Any]]:
    """Load only official string tasks whose reference URLs exist in this UI."""
    data = json.loads(_read(root, PREFIX + "task_sets.json"))
    urls = {item["url"] for shop in load(root).values() for item in shop}
    result = {}
    for group in data:
        for row in group["tasks"]:
            answer = row["correct_answer"]
            if answer["type"] != "string":
                continue
            answers = [_expand(a).rstrip("/") for a in answer["answers"]]
            if not answers or not set(answers).issubset(urls):
                continue
            task = _expand(row["task"])
            result[row["id"]] = {
                "goal": _expand(row["instruction"]) + task,
                "task": task.removeprefix("<task>").removesuffix("</task>").strip(),
                "answers": answers,
            }
    return result


def _upstream(root: Path) -> SimpleNamespace:
    """Use the pinned upstream code without importing AgentLab or the cart stack.

    Execute only verified in-memory source bytes. Keep the string and URL
    evaluators, URL pattern, controller and frontend lookup unchanged. Supply
    only the local test frontend, without touching the process environment.
    """
    checkpoints = _read(root, PREFIX + "checkpoints.py")
    evaluator = _read(root, PREFIX + "evaluator.py")
    scope: dict[str, Any] = {
        "__name__": __name__,
        "os": SimpleNamespace(getenv={"FRONTEND_URL": FRONTEND}.get),
        "Page": Page,
        "logger": logging.getLogger(__name__),
        "re": re,
        "print": lambda *args: None,
        "PATH_TO_DOT_ENV_FILE": None,
    }
    exec(compile(checkpoints, "checkpoints.py", "exec", dont_inherit=True), scope)
    names = {"Evaluator", "EvaluatorComb", "StringEvaluator", "URLEvaluator", "read_frontend_url"}
    module = ast.parse(evaluator)
    module.body = [
        node
        for node in module.body
        if (isinstance(node, (ast.ClassDef, ast.FunctionDef)) and node.name in names)
        or (isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "URL_RE")
    ]
    exec(compile(module, "evaluator.py", "exec", dont_inherit=True), scope)
    return SimpleNamespace(**scope)


def _exact(text: str, answers: set[str]) -> bool:
    """Allow the upstream example's optional OfferN labels, no extras or duplicates."""
    tokens = [
        re.sub(r"^Offer\s*\d+\s*:\s*", "", part.strip(), flags=re.I).removesuffix("/")
        for part in text.split("###")
    ]
    return len(tokens) == len(answers) and set(tokens) == answers


class Grader:
    """Run at reset and after each browser step. Keep all grading signals private."""

    def __init__(self, root: Path, answers: list[str]) -> None:
        if not answers or len(set(answers)) != len(answers):
            raise ValueError("expected unique WebMall answers")
        self.answers = set(answers)
        self.seen: set[str] = set()
        official = _upstream(root)
        self.checklist = official.Checklist(
            {"correct_answer": {"type": "string", "answers": answers}}
        )
        self.evaluator = official.EvaluatorComb(
            [official.StringEvaluator(), official.URLEvaluator()]
        )

    def step(self, page: Page) -> dict[str, Any]:
        if self.evaluator.done:
            raise ValueError("WebMall submission already scored")
        url = page.url.rstrip("/")
        if url in self.answers:
            self.seen.add(url)
        _, _, wrong = self.evaluator.score({}, page, self.checklist)
        submitted = ""
        if self.evaluator.done:
            submitted = (page.locator("#submittedResult").text_content() or "").strip()
        return {
            "score": self.checklist.total_score(),
            "wrong": sorted(wrong),
            "submitted": submitted,
            "done": self.evaluator.done,
            "visited_count": len(self.seen),
            "success": self.evaluator.done
            and self.checklist.all_completed()
            and self.seen == self.answers
            and not wrong
            and _exact(submitted, self.answers),
        }
