"""Deterministic CRM and support-ticket fixtures for BrowserOps."""

from __future__ import annotations

from datetime import date, timedelta

DATASET_AS_OF = date(2026, 11, 30)

CUSTOMERS: list[dict[str, object]] = [
    {
        "id": f"CUST-{i:04d}",
        "name": f"Customer {i:04d}",
        "email": f"customer{i:04d}@example.test",
        "priority": "high" if i % 5 == 0 else ("medium" if i % 2 == 0 else "low"),
        "status": "active" if i % 7 else "inactive",
        "owner": f"sales-{(i % 4) + 1}",
        "last_contact": (DATASET_AS_OF - timedelta(days=(i * 3) % 75)).isoformat(),
    }
    for i in range(1, 101)
]

TICKETS: list[dict[str, object]] = [
    {
        "id": f"TKT-{i:04d}",
        "customer_id": f"CUST-{((i - 1) % 100) + 1:04d}",
        "title": f"Support request {i:04d}",
        "priority": "high" if i % 6 == 0 else "normal",
        "status": "closed" if i % 3 == 0 else "open",
        "created_at": (DATASET_AS_OF - timedelta(days=i)).isoformat(),
    }
    for i in range(1, 61)
]
