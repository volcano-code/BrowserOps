"""Reference answers from SQL. No reader, planner or production grading logic."""

import sqlite3
from collections import Counter
from pathlib import Path

from browserops_agent.trace import canonical_json
from browserops_demo.data import DATASET_AS_OF


def reference(path: Path, g: dict) -> list[dict]:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    args = {
        "as_of": DATASET_AS_OF.isoformat(),
        "priority": None,
        "inactive_days": 0,
        "customer_id": None,
        "status": None,
        **g,
    }
    args["inactive_days"] = args["inactive_days"] or 0

    def query(sql):
        return [dict(row) for row in db.execute(sql, args)]

    try:
        ticket_sql = """SELECT * FROM tickets
           WHERE (:customer_id IS NULL OR customer_id=:customer_id)
             AND (:status IS NULL OR status=:status)"""
        kind = g["kind"]
        if kind == "ticket_lookup":
            return query(ticket_sql)
        if kind in {"customer_lookup", "customer_support_overview"}:
            customer = query("SELECT * FROM customers WHERE id=:customer_id")
            return customer + query(ticket_sql) if kind == "customer_support_overview" else customer
        sql = """SELECT c.* FROM customers c
             WHERE (:priority IS NULL OR c.priority=:priority)
               AND julianday(:as_of)-julianday(c.last_contact)>=:inactive_days"""
        if kind == "customer_followup_candidates":
            sql += """ AND (SELECT COUNT(*) FROM tickets t WHERE t.customer_id=c.id
                 AND t.status='open' AND (NOT :high_priority_only OR t.priority='high'))
                 >=:min_open_tickets"""
        elif kind != "customer_segment":
            raise ValueError("unexpected task")
        return query(sql)
    finally:
        db.close()


def classify(
    *,
    stop: bool,
    changed: bool,
    reference_rows: list[dict],
    observed: list[dict],
    verified: bool,
    issue: str | None,
    clean: bool,
) -> str:
    if not clean:
        return "integrity_failure"
    if stop:
        if verified or observed:
            return "wrong_completion"
        if changed and issue == "missing_next_page":
            return "correct_stop"
        return "other_failure"
    if not verified:
        return "failed"
    if Counter(map(canonical_json, observed)) != Counter(map(canonical_json, reference_rows)):
        return "wrong_completion"
    return "verified"
