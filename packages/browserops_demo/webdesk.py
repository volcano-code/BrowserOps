"""Standalone HTML-only CRM for the synthetic browser benchmark. No application API."""

import math
import os
from contextlib import asynccontextmanager
from html import escape
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse

from .store import DemoStore

PAGE_SIZE = 10
LABELS = {
    "customers": {
        "id": "客户编号",
        "name": "客户名称",
        "priority": "客户优先级",
        "last_contact": "上次联系",
        "owner": "负责人",
        "status": "客户状态",
        "email": "联系邮箱",
    },
    "tickets": {
        "id": "工单编号",
        "customer_id": "客户编号",
        "title": "问题摘要",
        "priority": "工单优先级",
        "status": "工单状态",
        "created_at": "创建日期",
    },
}
NAMES = {
    "": "全部",
    "high": "高",
    "medium": "中",
    "low": "低",
    "normal": "普通",
    "open": "未结",
    "closed": "已结",
    "active": "活跃",
    "inactive": "不活跃",
}
CSS = (Path(__file__).parent / "static" / "webdesk.css").read_text(encoding="utf8")


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = DemoStore(os.environ["BROWSEROPS_DEMO_DB_PATH"])
    app.state.store = store
    try:
        yield
    finally:
        store.close()


app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None)


@app.get("/health")
def health():
    return {"ok": True}


def select(label: str, name: str, value: str, choices: list[str]) -> str:
    options = "".join(
        f'<option value="{key}" {"selected" if key == value else ""}>{NAMES[key]}</option>'
        for key in ["", *choices]
    )
    return f'<label>{label}<select name="{name}">{options}</select></label>'


def cell(field: str, value: str) -> str:
    if field in {"priority", "status"}:
        return f'<td><span class="{escape(value)}">{NAMES[value]}</span></td>'
    return f'<td class="{field}">{escape(value)}</td>'


@app.get("/desk/{layout}/{view}", response_class=HTMLResponse)
def desk(
    layout: Literal[
        "classic", "shifted", "gap", "transient", "adaptive", "drift", "mixed", "semantic"
    ],
    view: Literal["customers", "tickets"],
    customer: str = Query("", pattern=r"^(CUST-[0-9]{4})?$"),
    priority: Literal["", "high", "medium", "low"] = "",
    days: str = Query("", pattern=r"^([0-9]{1,3})?$"),
    status: Literal["", "closed", "open"] = "",
    large: bool = False,
    detail: bool = False,
    reload_page: bool = False,
    page: int = Query(1, ge=1, le=100),
):
    return render_desk(
        app.state.store, layout, view, customer, priority, days, status, large, detail,
        reload_page, page,
    )


def render_desk(
    store: DemoStore, layout: str, view: str, customer: str, priority: str, days: str,
    status: str, large: bool, detail: bool, reload_page: bool, page: int,
) -> str:
    """Render one authorized store without changing the standalone app state."""
    is_crm = view == "customers"
    title = "客户名录" if is_crm else "工单记录"
    filters = (
        f'<label>客户编号<input name="customer" value="{customer}" placeholder="全部客户"></label>'
    )
    if is_crm:
        rows = store.list_customers(priority or None, int(days) if days else None)
        if customer:
            rows = [row for row in rows if row["id"] == customer]
        filters += select("客户优先级", "priority", priority, ["high", "medium", "low"])
        filters += f'''<label>未联系天数下限<input name="days" type="number" min="0" max="365"
                       value="{days}" placeholder="不限"></label>'''
        params = {"customer": customer, "priority": priority, "days": days}
    else:
        rows = store.list_tickets(status or None, customer or None)
        filters += select("工单状态", "status", status, ["open", "closed"])
        params = {"customer": customer, "status": status}

    root = f"/desk/{layout}"
    path = f"{root}/{view}"
    page_size = 25 if large else PAGE_SIZE
    if large:
        params["large"] = "1"
    pages = max(1, math.ceil(len(rows) / page_size))
    start = (page - 1) * page_size
    columns = list(LABELS[view])
    detail_link = ""
    if not is_crm and rows and not detail:
        columns = [k for k in columns if k not in {"created_at", "title"}]
        query = escape(
            urlencode({**params, "page": page, "detail": 1, "reload_page": int(reload_page)})
        )
        detail_link = f'<a href="{path}?{query}">查看本页工单详情</a>'
    if layout == "shifted":
        columns = columns[1:3] + columns[:1] + columns[3:][::-1]
    heads = "".join(f'<th scope="col">{LABELS[view][k]}</th>' for k in columns)
    if layout == "semantic":
        heads = heads.replace("客户编号", "客户代码")
        detail_link = detail_link.replace("查看本页工单详情", "展开此页明细")
    body = "".join(
        "<tr>" + "".join(cell(k, row[k]) for k in columns) + "</tr>"
        for row in rows[start : start + page_size]
    )
    interrupted = (layout == "transient" and is_crm) or (layout == "mixed" and not is_crm)
    if interrupted and page == 2 and not reload_page:
        query = escape(urlencode({**params, "page": page, "reload_page": 1}))
        return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <title>本页加载中断</title><style>{CSS}</style>
        <main><h1>{title}</h1><p role="alert">本页加载中断，尚未读取第 {page} 页。</p>
        <a href="{path}?{query}">重新加载本页</a></main></html>"""
    pager = ""
    restore = ""
    if layout in {"drift", "mixed"} and is_crm and page > 1:
        restore = f'<button name="page" value="{page}">按条件重查本页</button>'
    if (layout == "adaptive" or (layout == "mixed" and not is_crm)) and (
        not large and page == 1 and pages > 1
    ):
        query = escape(urlencode({**params, "large": 1}))
        pager = f'<a href="{path}?{query}">每页 25 条</a>'

    for target, label in [
        (page - 1, "上一页"),
        (page + 1, "继续浏览" if layout == "shifted" else "下一页"),
    ]:
        if 1 <= target <= pages and not (layout == "gap" and page == 2 and target == 3):
            # A simulated pagination defect forgets the filters on the second page.
            drift = layout in {"drift", "mixed"} and is_crm and page == 1 and target == 2
            query = escape(urlencode({"page": target} if drift else {**params, "page": target}))
            pager += f'<a href="{path}?{query}">{label}</a>'
    tabs = "".join(
        f'<a href="{root}/{key}" aria-current="{"page" if view == key else "false"}">{text}</a>'
        for key, text in [("customers", "客户名录"), ("tickets", "工单记录")]
    )
    empty = "" if rows else "<p>没有符合条件的记录。可调整条件后重新筛选。</p>"
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} · BrowserOps</title><style>{CSS}</style>
<header><nav><b><i></i>BrowserOps</b>{tabs}<small>合成工作区</small></nav></header>
<main><section><h1>{title}</h1><div>数据截至 <time>{store.as_of_date}</time></div></section>
<form method="get" action="{path}">{filters}
<button>应用筛选</button>{restore}<a href="{path}">重置</a></form>
<div class="grid"><table aria-label="{title}"><thead><tr>{heads}</tr></thead>
<tbody>{body}</tbody></table>{empty}</div>
<footer><span role="status">第 {page} / {pages} 页 · 共 {len(rows)} 条</span>
{detail_link}{pager}</footer>
</main></html>'''
