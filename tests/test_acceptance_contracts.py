"""Published contract descriptors and execution provenance stay reviewable."""

import json
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from browserops_agent.acceptance import (
    acceptance_contract,
    acceptance_contract_id,
    acceptance_contract_sha256,
)
from browserops_agent.contracts import Goal

EXAMPLES = [
    {"kind": "customer_lookup", "customer_id": "CUST-0005"},
    {"kind": "customer_segment"},
    {"kind": "ticket_lookup"},
    {"kind": "customer_support_overview", "customer_id": "CUST-0005"},
    {"kind": "customer_followup_candidates"},
]


def test_published_contract_catalog_matches_runtime_descriptors() -> None:
    published = json.loads(Path("evals/opsbench/acceptance.v1.json").read_text())
    assert published["schema_version"] == 1
    actual = []
    for payload in EXAMPLES:
        goal = TypeAdapter(Goal).validate_python(payload)
        actual.append({
            "contract": acceptance_contract(goal),
            "sha256": acceptance_contract_sha256(goal),
        })
    assert published["contracts"] == actual
    assert len({item["contract"]["contract_id"] for item in actual}) == 5


@pytest.mark.parametrize("payload", EXAMPLES)
def test_contract_is_detached_and_does_not_contain_expected_fixture_rows(payload) -> None:
    goal = TypeAdapter(Goal).validate_python(payload)
    digest = acceptance_contract_sha256(goal)
    descriptor = acceptance_contract(goal)
    assert descriptor["contract_id"] == acceptance_contract_id(goal)
    assert "CUST-0005" not in json.dumps(descriptor)
    descriptor["selection"].append("mutated_by_caller")
    assert acceptance_contract_sha256(goal) == digest
    assert "mutated_by_caller" not in acceptance_contract(goal)["selection"]
