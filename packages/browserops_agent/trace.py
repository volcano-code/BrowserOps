"""Append-only local run journal with verifiable ordering and payload hashes.

Hashes detect accidental changes and enable replay inspection, not authenticity
against an attacker who can rewrite the entire journal. No signing is claimed.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path


def canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


class RunJournal:
    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "events.jsonl"
        self.path.touch(exist_ok=False)
        self.sequence = 0
        self.last_sha256 = "0" * 64

    def append(self, event_type: str, payload: object) -> None:
        event = {
            "sequence": self.sequence + 1,
            "timestamp": datetime.now(UTC).isoformat(),
            "event": event_type,
            "payload": payload,
            "previous_sha256": self.last_sha256,
        }
        digest = hashlib.sha256(canonical_json(event).encode()).hexdigest()
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(canonical_json({**event, "sha256": digest}) + "\n")
            stream.flush()
        self.sequence += 1
        self.last_sha256 = digest


def verify_journal(path: Path) -> list[dict[str, object]]:
    previous = "0" * 64
    events = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("journal event must be an object")
            digest = event.pop("sha256", None)
            expected = hashlib.sha256(canonical_json(event).encode()).hexdigest()
            if (
                digest != expected
                or event.get("sequence") != number
                or event.get("previous_sha256") != previous
            ):
                raise ValueError(f"journal integrity check failed at event {number}")
            previous = expected
            events.append({**event, "sha256": digest})
    if not events or events[0].get("event") != "run_started":
        raise ValueError("journal does not contain a run start")
    if events[-1].get("event") != "run_finished":
        raise ValueError("journal is incomplete: missing terminal event")
    return events


def write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
    temporary.replace(path)
