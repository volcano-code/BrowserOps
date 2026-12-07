"""Deterministic CI provider, explicitly not an LLM or a language benchmark.

It plans from the typed goal and copies results from browser observations. It
contains no fixture row values, database access, or expected grader answers.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, timedelta

from .contracts import AgentTask
from .gateway import ModelReply, ModelRequest, ModelUsage


class FixtureGateway:
    async def complete(self, request: ModelRequest) -> ModelReply:
        task_payload = next(
            message["content"].split("\n", 1)[1]
            for message in request.messages
            if message["content"].startswith("TRUSTED_TASK_JSON\n")
        )
        task = AgentTask.model_validate_json(task_payload)
        observations = [
            json.loads(message["content"].split("\n", 1)[1])
            for message in request.messages
            if message["content"].startswith("UNTRUSTED_TOOL_DATA_JSON\n")
        ]
        domain_reads = [
            item for item in observations
            if item["action"]["name"].startswith(("crm.", "support."))
        ]
        if task.goal.kind in {"customer_support_overview", "customer_followup_candidates"}:
            action = self._joined_action(task, observations, domain_reads)
        elif domain_reads:
            if not any(item["action"]["name"] == "browser.screenshot" for item in observations):
                action = {"name": "browser.screenshot"}
            else:
                action = {"name": "finish", "answer": domain_reads[-1]["result"]}
        elif task.goal.kind == "customer_lookup":
            action = {"name": "crm.get_customer", "customer_id": task.goal.customer_id}
        elif task.goal.kind == "customer_segment":
            action = {
                "name": "crm.find_customers", "priority": task.goal.priority,
                "inactive_days": task.goal.inactive_days,
            }
        elif task.goal.kind == "ticket_lookup":
            action = {
                "name": "support.find_tickets", "customer_id": task.goal.customer_id,
                "status": task.goal.status,
            }
        else:
            raise ValueError("unsupported fixture goal")
        return ModelReply(
            content=json.dumps({"action": action}, ensure_ascii=False),
            model="fixture-no-llm",
            usage=ModelUsage(input_tokens=0, output_tokens=0, cost_usd=0.0),
        )

    @staticmethod
    def _joined_action(
        task: AgentTask,
        observations: list[dict],
        domain_reads: list[dict],
    ) -> dict:
        """Plan two domain reads, then join only their observed business records."""
        goal = task.goal
        customers = next(
            (item["result"] for item in domain_reads if item["action"]["name"].startswith("crm.")),
            None,
        )
        tickets = next(
            (
                item["result"] for item in domain_reads
                if item["action"]["name"] == "support.find_tickets"
            ),
            None,
        )
        if goal.kind == "customer_support_overview":
            if customers is None:
                return {"name": "crm.get_customer", "customer_id": goal.customer_id}
            if tickets is None:
                return {
                    "name": "support.find_tickets", "customer_id": goal.customer_id,
                    "status": None,
                }
            rows = [row for row in customers["rows"] if row["id"] == goal.customer_id]
            answer = {
                "rows": rows + [
                    row for row in tickets["rows"] if row["customer_id"] == goal.customer_id
                ] if rows else [],
                "as_of": None,
            }
        elif goal.kind == "customer_followup_candidates":
            if customers is None:
                return {
                    "name": "crm.find_customers", "priority": goal.priority,
                    "inactive_days": goal.inactive_days,
                }
            if tickets is None:
                return {"name": "support.find_tickets", "customer_id": None, "status": "open"}
            counts = Counter(
                row["customer_id"] for row in tickets["rows"]
                if row["status"] == "open" and (
                    not goal.high_priority_only or row["priority"] == "high"
                )
            )
            cutoff = date.fromisoformat(customers["as_of"]) - timedelta(days=goal.inactive_days)
            answer = {
                "rows": [
                    row for row in customers["rows"]
                    if (goal.priority is None or row["priority"] == goal.priority)
                    and date.fromisoformat(row["last_contact"]) <= cutoff
                    and counts[row["id"]] >= goal.min_open_tickets
                ],
                "as_of": customers["as_of"],
            }
        else:
            raise ValueError("unsupported joined fixture goal")
        if not any(item["action"]["name"] == "browser.screenshot" for item in observations):
            return {"name": "browser.screenshot"}
        return {"name": "finish", "answer": answer}
