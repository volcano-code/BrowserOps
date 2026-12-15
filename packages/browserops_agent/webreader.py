"""Read a trusted local fixture through visible controls and rendered table cells only."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Never

from playwright.async_api import Error, Page, Route

from .contracts import CustomerRow, FindCustomers, FindTickets, GetCustomer, TicketRow, ToolAction
from .tools import ToolExecutionError

# Page semantics are deliberately independent of the server implementation.
FIELDS = {
    "客户编号": "id",
    "客户名称": "name",
    "客户优先级": "priority",
    "负责人": "owner",
    "客户状态": "status",
    "联系邮箱": "email",
    "上次联系": "last_contact",
    "工单编号": "id",
    "工单优先级": "priority",
    "工单状态": "status",
    "问题摘要": "title",
    "创建日期": "created_at",
}
TEXT = {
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
VALUES = {v: k for k, v in TEXT.items()}


def parse_rows(headers: list[str], cells: list[str], tickets: bool) -> list[dict]:
    schema = TicketRow if tickets else CustomerRow
    fields = ["customer_id" if tickets and h == "客户编号" else FIELDS.get(h, "") for h in headers]
    if sorted(fields) != sorted(schema.model_fields) or len(cells) % len(fields):
        raise ValueError("unrecognized table")
    rows = []
    for index in range(0, len(cells), len(fields)):
        row = dict(zip(fields, cells[index : index + len(fields)], strict=True))
        for key in ("priority", "status"):
            row[key] = VALUES[row[key]]
        rows.append(schema.model_validate(row).model_dump(mode="json"))
    return rows


class PageReader:
    """A fixed control policy for a local HTML benchmark, never an arbitrary URL tool."""

    def __init__(
        self, page: Page, origin: str, layout: str, directory: Path, *, recover: bool = False
    ):
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin):
            raise ValueError("local demo required")
        if layout not in ("classic", "shifted", "gap", "transient"):
            raise ValueError("unsupported layout")
        self.recover = recover
        self.recoveries: list[dict] = []
        self.stage = "start"
        self.page = page
        self.root = f"{origin}/desk/{layout}"
        self.directory = directory
        self.blocked_requests: list[dict[str, str]] = []
        self.pages: list[dict] = []
        self.records: dict[str, dict] = {}
        self.failure: str | None = None

    @property
    def session(self) -> PageReader:
        return self

    def evidence_json(self) -> str:
        return json.dumps(self.pages, ensure_ascii=False)

    async def route(self, route: Route) -> None:
        request = route.request
        if (
            request.method == "GET"
            and request.resource_type == "document"
            and request.url.split("?")[0] in (self.root + "/customers", self.root + "/tickets")
        ):
            await route.continue_()
        else:
            self.blocked_requests.append({"method": request.method, "reason": "outside_desk"})
            await route.abort()

    def stop(self, code: str) -> Never:
        self.failure = code
        raise ToolExecutionError(code)

    async def execute(self, action: ToolAction) -> dict[str, object]:
        if not isinstance(action, (GetCustomer, FindCustomers, FindTickets)):
            self.stop("unsupported_read")
        try:
            return await self.read(action)
        except Error:
            self.stop(f"{self.stage}_failed")
        except (ValueError, KeyError):
            self.stop("unexpected_page_data")

    async def read(self, action: GetCustomer | FindCustomers | FindTickets) -> dict[str, object]:
        page = self.page
        tickets = isinstance(action, FindTickets)
        view = "tickets" if tickets else "customers"
        title = "工单记录" if tickets else "客户名录"
        self.stage = "open_desk"
        await page.goto(f"{self.root}/{view}")
        self.stage = "filters"
        customer = "" if isinstance(action, FindCustomers) else action.customer_id or ""
        field = page.get_by_role("textbox", name="客户编号")
        await field.fill(customer)
        if isinstance(action, FindTickets):
            choice = page.get_by_role("combobox", name="工单状态")
            option = TEXT[action.status or ""]
            days = ""
        else:
            choice = page.get_by_role("combobox", name="客户优先级")
            option = TEXT[action.priority or ""] if isinstance(action, FindCustomers) else "全部"
            days = (
                str(action.inactive_days)
                if isinstance(action, FindCustomers) and action.inactive_days is not None
                else ""
            )
            await page.get_by_role("spinbutton", name="未联系天数下限").fill(days)
        await choice.select_option(label=option)
        async with page.expect_navigation():
            await page.get_by_role("button", name="应用筛选").click()
        seen: dict[str, dict] = {}
        baseline = None
        for expected in range(1, 51):
            self.stage = "check_load"
            if await page.get_by_role("alert").count():
                retry = page.get_by_role("link", name="重新加载本页")
                failure_image = f"{view}-{expected:02d}-interrupted.png"
                await page.screenshot(path=self.directory / failure_image, full_page=True)
                if not self.recover or self.recoveries or await retry.count() != 1:
                    self.stop("page_interrupted")
                self.recoveries.append({"page": expected, "view": view, "image": failure_image})
                async with page.expect_navigation():
                    await retry.click()
                if await page.get_by_role("alert").count():
                    self.stop("recovery_exhausted")
            details = page.get_by_role("link", name="查看本页工单详情")
            opened = tickets and await details.count() == 1
            if opened:
                self.stage = "details"
                async with page.expect_navigation():
                    await details.click()
            self.stage = "screenshot"
            image = f"{view}-{expected:02d}.png"
            await page.screenshot(path=self.directory / image, full_page=True)
            self.stage = "metadata"
            stamp = date.fromisoformat(await page.locator("time:visible").inner_text()).isoformat()
            summary = await page.get_by_role("status").inner_text()
            match = re.fullmatch(r"第 (\d+) / (\d+) 页 · 共 (\d+) 条", summary)
            if not match:
                self.stop("unreadable_pagination")
            current, last, total = map(int, match.groups())
            if current != expected or not current <= last <= 50 or total > 200:
                self.stop("unexpected_page")
            if baseline is not None and baseline != (stamp, last, total):
                self.stop("changed_page_totals")
            baseline = (stamp, last, total)
            if (
                await field.input_value() != customer
                or await choice.locator("option:checked").text_content() != option
                or (not tickets and await page.get_by_role("spinbutton").input_value() != days)
            ):
                self.stop("filters_changed")
            self.stage = "table"
            table = page.get_by_role("table", name=title)
            headings = await table.get_by_role("columnheader").all_inner_texts()
            cells = await table.get_by_role("cell").all_inner_texts()
            rows = parse_rows(headings, cells, tickets)
            if not rows and (total or last != 1):
                self.stop("empty_incomplete_page")
            for row in rows:
                if row["id"] in seen:
                    self.stop("repeated_record")
                seen[row["id"]] = row
            self.pages.append(
                {
                    "view": view,
                    "page": current,
                    "last": last,
                    "total": total,
                    "date": stamp,
                    "image": image,
                    "ids": [r["id"] for r in rows],
                    "fields": headings,
                    "opened_details": opened,
                    "filter": action.model_dump(mode="json"),
                }
            )
            self.stage = "pagination"
            more = page.get_by_role("link", name=re.compile("^(下一页|继续浏览)$"))
            if current == last:
                if len(seen) != total or await more.count():
                    self.stop("incomplete_coverage")
                self.records.update(seen)
                return {
                    "rows": list(seen.values()),
                    "as_of": stamp if isinstance(action, FindCustomers) else None,
                }
            if await more.count() != 1:
                self.stop("missing_next_page")
            async with page.expect_navigation():
                await more.click()
        self.stop("page_budget")
