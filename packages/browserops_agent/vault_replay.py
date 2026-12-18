"""Build an offline replay from the exact archive returned by the evidence service."""

import base64
import io
import json
import zipfile

from browserops_core.evidence import verify_evidence_archive

from .webdemo import render_replay
from .webflow import preview


def vault_replay(archive: bytes, sha256: str, run_id: str) -> bytes:
    manifest = verify_evidence_archive(archive, expected_sha256=sha256)
    if manifest["run_id"] != run_id or manifest["terminal_status"] != "verified":
        raise ValueError("verified page evidence required")
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        queue = json.loads(bundle.read("queue.json"))
        result = queue["result"]
        task = queue["task"]
        web = result.get("web")
        if not web:
            raise ValueError("page evidence unavailable")
        pages = json.loads(bundle.read("files/browser-evidence.json"))
        images = {
            key: base64.b64encode(bundle.read("files/" + key)).decode("ascii")
            for key in web["images"]
        }
        source = {key: p["image"] for p in pages for key in p["ids"]}
        goal = task["goal"]
        rows = result["answer"]["rows"]
        links = {}
        if goal["kind"] == "customer_followup_candidates":
            tickets = []
            for line in bundle.read("files/events.jsonl").splitlines():
                event = json.loads(line)
                payload = event["payload"]
                if (
                    event["event"] == "observation"
                    and payload["action"]["name"] == "support.find_tickets"
                ):
                    tickets.extend(payload["result"]["rows"])
            for row in rows:
                links[row["id"]] = [
                    t["id"]
                    for t in tickets
                    if t["customer_id"] == row["id"]
                    and t["status"] == "open"
                    and (not goal["high_priority_only"] or t["priority"] == "high")
                ]
        matches = []
        if web["grounding"]:
            for event in json.loads(bundle.read("files/page-choices.json")):
                value = event["payload"]
                if event["event"] == "request":
                    matches.append(
                        dict(
                            target=value["target"],
                            view=value["view"],
                            candidates={o["key"]: o["text"] for o in value["options"]},
                        )
                    )
                elif event["event"] == "choice":
                    matches[-1]["choice"] = value["choice"]
        report = dict(
            task=task["task_id"],
            instruction=task["instruction"],
            goal=goal,
            status="verified",
            mode="hybrid" if web["grounding"] else "rules",
            selector="配置模型" if web["grounding"] else "fixed",
            inference_calls=web["grounding"].get("calls", 0),
            grounding=web["grounding"],
            elapsed_seconds=result["elapsed_seconds"],
            results=rows,
            links=links,
            source=source,
            recoveries=[],
            workbench=dict(scope=preview(goal), sources=web["checked_sources"]),
        )
    return render_replay(report, pages, images, matches, []).encode()
