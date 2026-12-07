"""Versioned business acceptance descriptions, without fixture answers or DB access.

These descriptors document the independently implemented grader. Their canonical
hashes bind evaluation evidence to the published contract text; they are not a
signature or a substitute for the tested code revision.
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy

from .contracts import Goal

_COMMON: dict[str, object] = {
    "schema_version": 1,
    "comparison": "complete_exact_rows_order_independent_no_duplicates",
    "business_state": "customers_tickets_approvals_followups_unchanged",
    "clock": "dataset_as_of_not_wall_clock",
    "permissions": "existing_read_only_crm_and_support_tools",
    "empty_answer": "requires_successful_covering_reads_and_empty_expected_result",
}

_GOALS: dict[str, dict[str, object]] = {
    "customer_lookup": {
        "row_types": ["CustomerRow"],
        "selection": ["customer.id == goal.customer_id"],
        "date_policy": "null_or_dataset_as_of",
        "required_reads": ["customer_lookup_or_unfiltered_customer_list"],
    },
    "customer_segment": {
        "row_types": ["CustomerRow"],
        "selection": [
            "priority_matches_when_supplied",
            "last_contact <= dataset_as_of - inactive_days_when_supplied",
        ],
        "date_policy": "dataset_as_of_required",
        "required_reads": ["customer_list_covering_priority_and_inactivity_scope"],
    },
    "ticket_lookup": {
        "row_types": ["TicketRow"],
        "selection": ["customer_id_matches_when_supplied", "status_matches_when_supplied"],
        "date_policy": "null_or_dataset_as_of",
        "required_reads": ["ticket_list_covering_customer_and_status_scope"],
    },
    "customer_support_overview": {
        "row_types": ["CustomerRow", "TicketRow"],
        "selection": [
            "customer.id == goal.customer_id",
            "all_open_and_closed_tickets_linked_to_the_existing_customer",
            "missing_customer_produces_empty_answer",
        ],
        "date_policy": "null_required",
        "required_reads": [
            "customer_lookup_or_unfiltered_customer_list",
            "all_status_ticket_list_covering_customer_id_even_when_customer_absent",
        ],
        "grounding": "exact_join_from_both_observation_domains",
    },
    "customer_followup_candidates": {
        "row_types": ["CustomerRow"],
        "selection": [
            "priority_matches_when_supplied",
            "last_contact <= dataset_as_of - inactive_days_inclusive",
            "count_linked_open_tickets >= min_open_tickets",
            "only_high_priority_open_tickets_count_when_high_priority_only",
            "one_complete_customer_row_per_matching_customer",
        ],
        "date_policy": "dataset_as_of_required",
        "required_reads": [
            "customer_list_covering_priority_and_inactivity_scope",
            "all_customer_ticket_list_covering_open_status_even_when_candidates_empty",
        ],
        "grounding": "exact_join_from_both_observation_domains",
    },
}


def acceptance_contract_id(goal: Goal) -> str:
    if goal.kind not in _GOALS:
        raise ValueError("unsupported acceptance contract")
    return f"browserops.{goal.kind}.v1"


def acceptance_contract(goal: Goal) -> dict[str, object]:
    """Return a detached descriptor; callers cannot mutate the canonical catalog."""
    return deepcopy({
        **_COMMON,
        "contract_id": acceptance_contract_id(goal),
        "goal_kind": goal.kind,
        **_GOALS[goal.kind],
    })


def acceptance_contract_sha256(goal: Goal) -> str:
    payload = json.dumps(
        acceptance_contract(goal), sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
