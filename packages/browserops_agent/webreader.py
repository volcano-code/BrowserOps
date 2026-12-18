"""Read a trusted local fixture through visible controls and rendered table cells only."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Never

from playwright.async_api import Error, Locator, Page, Route

from browserops_browser import ControlledBrowserSession

from .contracts import CustomerRow, FindCustomers, FindTickets, GetCustomer, TicketRow, ToolAction
from .grounding import Grounder
from .tools import ToolExecutionError
from .webreact import PagePlanner

LAYOUTS = ("classic", "shifted", "gap", "transient", "drift", "adaptive", "mixed", "semantic")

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
        self,
        page: Page,
        origin: str,
        layout: str,
        directory: Path,
        *,
        recover: bool = False,
        planner: PagePlanner | None = None,
        grounder: Grounder | None = None,
        controlled: ControlledBrowserSession | None = None,
    ):
        if controlled is not None:
            if controlled.page is not page or origin not in controlled.allowed_origins:
                raise ValueError("page outside the authorized browser session")
        elif not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin):
            raise ValueError("local demo required")
        if layout not in LAYOUTS:
            raise ValueError("unsupported layout")
        self.grounder = grounder
        self.planner = planner
        self.recover = recover
        self.recoveries: list[dict] = []
        self.stage = "start"
        self.page = page
        self.root = f"{origin}/desk/{layout}"
        self.directory = directory
        self.blocked_requests: list[dict[str, str]] = (
            controlled.blocked_requests if controlled else []
        )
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

        async def apply_filter(button: str) -> None:
            await field.fill(customer)
            if not tickets:
                await page.get_by_role("spinbutton", name="未联系天数下限").fill(days)
            await choice.select_option(label=option)
            async with page.expect_navigation():
                await page.get_by_role("button", name=button, exact=True).click()

        async def filters() -> dict:
            return {
                "customer": await field.input_value(),
                "option": await choice.locator("option:checked").text_content(),
                "days": "" if tickets else await page.get_by_role("spinbutton").input_value(),
            }

        target = {"customer": customer, "option": option, "days": days}
        await apply_filter("应用筛选")
        planner = self.planner
        seen: dict[str, dict] = {}
        baseline = None
        for expected in range(1, 51):
            self.stage = "check_load"
            state = {
                "view": view,
                "page": expected,
                "covered_pages": expected - 1,
                "covered_rows": len(seen),
                "target": target,
            }
            if baseline:
                state.update(expected_pages=baseline[1], expected_rows=baseline[2])
            await self._handle_load(state)
            actual = await filters()
            if actual != target:
                await self._request_restore(state, actual)
                await apply_filter("按条件重查本页")
                if await filters() != target:
                    self.stop("recovery_exhausted")

            state["filters"] = target
            await self._choose_size(state)
            if await filters() != target:
                self.stop("filters_changed")

            more, opened = await self._details(state)
            self.stage = "screenshot"
            image = f"{view}-{expected:02d}.png"
            await page.screenshot(path=self.directory / image, full_page=True)
            self.stage = "metadata"
            stamp = date.fromisoformat(await page.locator("time:visible").inner_text()).isoformat()
            summary = await page.get_by_role("status").inner_text()
            current, last, total = self._pagination(summary)
            if current != expected or not current <= last <= 50 or total > 200:
                self.stop("unexpected_page")
            if baseline is not None and baseline != (stamp, last, total):
                self.stop("changed_page_totals")
            baseline = (stamp, last, total)
            if await filters() != target:
                self.stop("filters_changed")
            self.stage = "table"
            table = page.get_by_role("table", name=title)
            headings = await table.get_by_role("columnheader").all_inner_texts()
            cells = await table.get_by_role("cell").all_inner_texts()
            resolved = headings
            if self.grounder:
                expected_fields = (
                    ["工单编号", "客户编号", "问题摘要", "工单优先级", "工单状态", "创建日期"]
                    if tickets
                    else [
                        "客户编号",
                        "客户名称",
                        "客户优先级",
                        "上次联系",
                        "负责人",
                        "客户状态",
                        "联系邮箱",
                    ]
                )
                resolved = await self.grounder.headers(view, table, headings, expected_fields)
            rows = parse_rows(resolved, cells, tickets)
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
                    "resolved_fields": resolved,
                    "opened_details": opened,
                    "filter": action.model_dump(mode="json"),
                }
            )
            self.stage = "pagination"
            if self.grounder and current < last and not await more.count():
                links = page.locator("footer").get_by_role("link")
                if await links.count():
                    more = await self.grounder.control(page, view, "next")
            await self._confirm_progress(state, more, current, last, total, seen)
            if current == last:
                if len(seen) != total or await more.count():
                    self.stop("incomplete_coverage")
                if planner:
                    planner.completed[view] = len(seen)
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

    async def _handle_load(self, state: dict) -> None:
        page, planner = self.page, self.planner
        view, expected = state["view"], state["page"]
        if await page.get_by_role("alert").count():
            retry = page.get_by_role("link", name="重新加载本页")
            failure_image = f"{view}-{expected:02d}-interrupted.png"
            await page.screenshot(path=self.directory / failure_image, full_page=True)
            if await retry.count() != 1 or any(
                r.get("reason", "interrupted") == "interrupted" for r in self.recoveries
            ):
                self.stop("recovery_exhausted")
            if planner:
                decision = await planner.choose(
                    {
                        **state,
                        "problem": "load_interrupted",
                        "controls": {"stop": "停止", "reload": "重新加载本页"},
                    }
                )
                if decision == "stop":
                    self.stop("page_interrupted")
            elif not self.recover:
                self.stop("page_interrupted")
            self.recoveries.append(
                {
                    "page": expected,
                    "view": view,
                    "image": failure_image,
                    "reason": "interrupted",
                }
            )
            async with page.expect_navigation():
                await retry.click()
            if await page.get_by_role("alert").count():
                self.stop("recovery_exhausted")

    async def _request_restore(self, state: dict, actual: dict) -> None:
        page, planner = self.page, self.planner
        view, expected = state["view"], state["page"]
        restore = page.get_by_role("button", name="按条件重查本页")
        if (
            (not planner and not self.recover)
            or await restore.count() != 1
            or any(r.get("reason") == "filters" for r in self.recoveries)
        ):
            self.stop("filters_changed")
        failure_image = f"{view}-{expected:02d}-filters.png"
        await page.screenshot(path=self.directory / failure_image, full_page=True)
        if planner:
            decision = await planner.choose(
                {
                    **state,
                    "filters": actual,
                    "problem": "filter_drift",
                    "controls": {"restore": "按条件重查本页", "stop": "停止"},
                }
            )
            if decision == "stop":
                self.stop("filters_changed")
        self.recoveries.append(
            {"page": expected, "view": view, "reason": "filters", "image": failure_image}
        )

    async def _choose_size(self, state: dict) -> None:
        page, planner = self.page, self.planner
        expected = state["page"]
        expand = page.get_by_role("link", name="每页 25 条")
        if (planner or self.recover) and expected == 1 and await expand.count() == 1:
            choice_size = "expand"
            if planner:
                choice_size = await planner.choose(
                    {
                        **state,
                        "summary": await page.get_by_role("status").inner_text(),
                        "controls": {"read": "读取当前页", "expand": "每页 25 条", "stop": "停止"},
                    }
                )
            if choice_size == "stop":
                self.stop("planner_stopped")
            if choice_size == "expand":
                async with page.expect_navigation():
                    await expand.click()

    async def _details(self, state: dict) -> tuple[Locator, bool]:
        page, planner = self.page, self.planner
        tickets = state["view"] == "tickets"
        details = page.get_by_role("link", name="查看本页工单详情")
        more = page.get_by_role("link", name=re.compile("^(下一页|继续浏览)$"))
        if self.grounder and tickets and not await details.count():
            table = page.get_by_role("table", name="工单记录")
            if (
                await table.get_by_role("columnheader").count() < 6
                and await table.get_by_role("cell").count()
            ):
                details = await self.grounder.control(page, "tickets", "details")
        opened = tickets and await details.count() == 1
        if opened:
            if planner:
                controls = {"details": await details.inner_text(), "stop": "停止"}
                if await more.count() == 1:
                    controls["next"] = await more.inner_text()
                decision = await planner.choose(
                    {
                        **state,
                        "missing": ["问题摘要", "创建日期"],
                        "summary": await page.get_by_role("status").inner_text(),
                        "controls": controls,
                    },
                    reject={"next": "Detail fields still missing. Cannot skip this page."},
                )
                if decision == "stop":
                    self.stop("planner_stopped")
            self.stage = "details"
            async with page.expect_navigation():
                await details.click()
        return more, opened

    async def _confirm_progress(
        self, state: dict, more: Locator, current: int, last: int, total: int, seen: dict
    ) -> None:
        planner = self.planner
        if planner:
            controls = {"stop": "停止"}
            if current == last and len(seen) == total and not await more.count():
                controls["finish_read"] = "确认本表完整"
            elif current < last and await more.count() == 1:
                controls["next"] = await more.inner_text()
            decision = await planner.choose(
                {
                    **state,
                    "covered_rows": len(seen),
                    "covered_pages": current,
                    "total": total,
                    "last": last,
                    "missing": [],
                    "controls": controls,
                }
            )
            if decision == "stop":
                self.stop(
                    "missing_next_page"
                    if current < last and not await more.count()
                    else "planner_stopped"
                )

    def _pagination(self, summary: str) -> tuple[int, int, int]:
        match = re.fullmatch(r"第 (\d+) / (\d+) 页 · 共 (\d+) 条", summary)
        if match is None:
            self.stop("unreadable_pagination")
        return int(match[1]), int(match[2]), int(match[3])
