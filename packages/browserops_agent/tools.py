"""Narrow domain tools backed by guarded Playwright navigation, never model URLs."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from pydantic import TypeAdapter

from browserops_browser import BrowserAction, ControlledBrowserSession
from browserops_browser.policy import normalize_origin

from .contracts import (
    CustomerRow,
    FindCustomers,
    FindTickets,
    GetCustomer,
    Observe,
    Screenshot,
    TicketRow,
    ToolAction,
)


class ToolExecutionError(RuntimeError):
    """A domain read did not produce a complete, valid observation."""


class ReadOnlyToolRegistry:
    def __init__(self, session: ControlledBrowserSession, origin: str) -> None:
        normalized = normalize_origin(origin)
        if normalized not in session.allowed_origins:
            raise ValueError("tool origin must be allowed by the browser session")
        self.session = session
        self.origin = normalized

    async def _read_json(
        self, path: str, query: dict[str, str | int], *, allow_not_found: bool = False
    ) -> tuple[int, dict[str, object]]:
        suffix = "?" + urlencode(query) if query else ""
        response = await self.session.execute(
            BrowserAction(type="navigate", url=self.origin + path + suffix)
        )
        status = response.get("http_status")
        if status == 404 and allow_not_found:
            return 404, {}
        if type(status) is not int or not 200 <= status < 300:
            raise ToolExecutionError("domain lookup returned unsuccessful HTTP status")
        result = await self.session.execute(BrowserAction(type="read_text", selector="body"))
        if result.get("truncated"):
            raise ToolExecutionError("domain response exceeds text limit")
        try:
            payload = json.loads(str(result["text"]))
        except (ValueError, KeyError) as exc:
            raise ToolExecutionError("domain response is not JSON") from exc
        if not isinstance(payload, dict):
            raise ToolExecutionError("domain response must be a JSON object")
        return status, payload

    async def execute(self, action: ToolAction) -> dict[str, object]:
        if isinstance(action, GetCustomer):
            status, payload = await self._read_json(
                f"/crm/customers/{action.customer_id}", {}, allow_not_found=True
            )
            if status == 404:
                return {"rows": [], "as_of": None}
            if payload.get("customer") is None:
                raise ToolExecutionError("successful lookup did not contain a customer")
            customer = CustomerRow.model_validate(payload.get("customer"))
            return {"rows": [customer.model_dump(mode="json")], "as_of": None}
        if isinstance(action, FindCustomers):
            query: dict[str, str | int] = {}
            if action.priority is not None:
                query["priority"] = action.priority
            if action.inactive_days is not None:
                query["inactive_days"] = action.inactive_days
            _, payload = await self._read_json("/crm/customers", query)
            rows = TypeAdapter(list[CustomerRow]).validate_python(payload.get("items"))
            if (
                type(payload.get("count")) is not int
                or payload.get("count") != len(rows)
                or not isinstance(payload.get("as_of"), str)
            ):
                raise ToolExecutionError("incomplete customer result")
            return {
                "rows": [row.model_dump(mode="json") for row in rows],
                "as_of": payload["as_of"],
            }
        if isinstance(action, FindTickets):
            query = {}
            if action.customer_id is not None:
                query["customer_id"] = action.customer_id
            if action.status is not None:
                query["status"] = action.status
            _, payload = await self._read_json("/tickets", query)
            tickets = TypeAdapter(list[TicketRow]).validate_python(payload.get("items"))
            if type(payload.get("count")) is not int or payload.get("count") != len(tickets):
                raise ToolExecutionError("incomplete ticket result")
            return {"rows": [row.model_dump(mode="json") for row in tickets], "as_of": None}
        if isinstance(action, Observe):
            return await self.session.execute(BrowserAction(type="observe"))
        if isinstance(action, Screenshot):
            return await self.session.execute(BrowserAction(type="screenshot"))
        raise ToolExecutionError("unregistered tool")
