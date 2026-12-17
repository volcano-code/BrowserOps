"""Evaluation-only loopback site. Transform the rendered CRM, never the agent."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import timedelta
from html import escape
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from browserops_agent.demo import DemoSandbox
from browserops_demo import webdesk
from browserops_demo.data import DATASET_AS_OF
from browserops_demo.store import DemoStore


class BenchServer(DemoSandbox):
    _application = "evals.webbench.site:app"

    def __enter__(self) -> BenchServer:
        super().__enter__()  # refuses pre-existing databases
        try:
            _seed(self.database_path, self.directory.name)
            return self
        except BaseException:
            self.close()
            raise


def _seed(path: Path, split: str) -> None:
    """Replace only a new benchmark server's synthetic contents before accepting traffic."""
    base = {"dev": 2100, "heldout": 4100, "transfer": 6100, "journey": 8100}[split]
    customers = []
    tickets = []
    for i in range(1, 37):
        cid = f"CUST-{base + i:04}"
        customers.append(
            (
                cid,
                f"客户 {base + i}",
                f"team{base + i}@example.test",
                ("low", "medium", "high")[i % 3],
                "active" if i % 4 else "inactive",
                f"desk-{(i + 2) % 5}",
                (DATASET_AS_OF - timedelta(days=(17 * i + 3) % 73)).isoformat(),
            )
        )
        if split == "journey":
            # Different account age, priority and 0–3 tickets per customer.
            customers[-1] = (
                *customers[-1][:3],
                ("medium", "low", "high")[(i * i + i // 3) % 3],
                *customers[-1][4:6],
                (DATASET_AS_OF - timedelta(days=(i * 31 + 11) % 87)).isoformat(),
            )
            for j in range((7 * i + 1) % 4):
                tickets.append(
                    (
                        f"TKT-{base + 4 * i + j:04}",
                        cid,
                        f"服务复核 {i}-{j + 1}",
                        "high" if (i + j) % 3 else "normal",
                        "closed" if (i + 2 * j) % 5 == 0 else "open",
                        (DATASET_AS_OF - timedelta(days=i + j)).isoformat(),
                    )
                )
            continue
        if i <= 24:
            tickets.append(
                (
                    f"TKT-{base + i:04}",
                    cid,
                    f"资料复查 {i}",
                    "high" if i % 2 else "normal",
                    "closed" if i % 5 == 2 else "open",
                    (DATASET_AS_OF - timedelta(days=i)).isoformat(),
                )
            )
        if i in (1, 3, 5, 6, 7, 9, 15, 20):
            tickets.append(
                (
                    f"TKT-{base + 40 + i:04}",
                    cid,
                    f"账单咨询 {i}",
                    "high",
                    "open",
                    (DATASET_AS_OF - timedelta(days=2 * i)).isoformat(),
                )
            )
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("DELETE FROM tickets")
            db.execute("DELETE FROM customers")
            db.executemany("INSERT INTO customers VALUES (?,?,?,?,?,?,?)", customers)
            db.executemany("INSERT INTO tickets VALUES (?,?,?,?,?,?)", tickets)
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    path = Path(os.environ["BROWSEROPS_DEMO_DB_PATH"])
    if (
        path.parent.name not in ("dev", "heldout", "transfer", "journey")
        or os.environ.get("BROWSEROPS_AUTH_MODE") != "demo"
    ):
        raise ValueError("requires a fresh benchmark fixture")
    store = DemoStore(path)
    webdesk.app.state.store = store
    app.state.fired = set()
    try:
        yield
    finally:
        store.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/health")
def health():
    return {"ready": True}


def permute(html: str) -> str:
    def rotate(match):
        cells = re.findall(r"<t[hd]\b.*?</t[hd]>", match[1])
        return "<tr>" + "".join(cells[::2] + cells[1::2]) + "</tr>"

    html = re.sub("<tr>(.*?)</tr>", rotate, html)
    return re.sub(
        r"<tbody>(.*?)</tbody>",
        lambda m: "<tbody>" + "".join(reversed(re.findall("<tr>.*?</tr>", m[1]))) + "</tbody>",
        html,
    )


@app.get("/desk/{layout}/{view}", response_class=HTMLResponse)
async def render(
    request: Request, layout: Literal["classic", "shifted"], view: Literal["tickets", "customers"]
):
    variant = request.headers["x-layout"]
    ident = request.headers["x-run"]
    path = request.url.path
    params = dict(request.query_params)
    submitted = bool(params)
    first = (
        submitted and ident not in app.state.fired and (variant != "drift" or view == "customers")
    )
    if first:
        app.state.fired.add(ident)

    def page_at(q):
        return webdesk.desk(
            layout,
            view,
            q.get("customer", ""),
            q.get("priority", ""),
            q.get("days", ""),
            q.get("status", ""),
            False,
            q.get("detail") == "1",
            q.get("reload_page") == "1",
            int(q.get("page", 1)),
        )

    html = page_at(params)
    changed = False
    if submitted:
        if variant == "transfer":
            html = transfer(html, json.loads(request.headers["x-presentation"]))
        elif variant == "columns":
            html = permute(html)
        elif variant == "head":
            html = html.replace(">客户编号</th>", ">客户代码</th>")
        elif variant == "detail":
            html = html.replace("查看本页工单详情", "展开此页明细")
        elif variant == "load" and first:
            url = escape(path + "?" + urlencode({**params, "reload_page": 1}))
            html = f'''<!doctype html><meta charset="utf-8"><style>{webdesk.CSS}</style>
            <main><p role="alert">未收到完整的列表，请重新读取。</p>
            <a href="{url}">重新加载本页</a></main>'''
        elif variant == "drift" and first and view == "customers":
            html = page_at({}).replace(
                "</form>", '<button name="page" value="1">按条件重查本页</button></form>'
            )
        elif variant == "gap" and view == "customers":
            html = re.sub(r'<a href="[^"]+">下一页</a>', "", html)
        changed = html != page_at(params)
    return HTMLResponse(html, headers={"x-changed": "1" if changed else "0"})


def transfer(html: str, substitutions: dict[str, str]) -> str:
    """Vary only the fixture presentation. Never insert markup from the test data."""
    html = permute(html)
    for label, value in substitutions.items():
        if label == "duplicate":
            continue
        for end in ("th", "a"):
            html = html.replace(f">{escape(label)}</{end}>", f">{escape(value)}</{end}>")
    if "duplicate" in substitutions:
        html = html.replace("</footer>", '<a href="?page=1">更多选项</a></footer>')
    # Keep an unrelated, visible link in the candidate set even on single-page views.
    return html.replace("</footer>", '<a href="?page=1">返回起始页</a></footer>')
