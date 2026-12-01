"""Deterministic CI provider, explicitly not an LLM or a language benchmark.

It plans from the typed goal and copies results from browser observations. It
contains no fixture row values, database access, or expected grader answers.
"""

from __future__ import annotations

import json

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
        if domain_reads:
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
        else:
            action = {
                "name": "support.find_tickets", "customer_id": task.goal.customer_id,
                "status": task.goal.status,
            }
        return ModelReply(
            content=json.dumps({"action": action}, ensure_ascii=False),
            model="fixture-no-llm",
            usage=ModelUsage(input_tokens=0, output_tokens=0, cost_usd=0.0),
        )
