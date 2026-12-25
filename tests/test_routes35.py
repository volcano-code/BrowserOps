"""Search routing tests with invented inventory, without model or benchmark access."""

from copy import deepcopy

import pytest

from evals.miniwob import routes35 as r


def row(site, term, added=0, cards=0):
    return dict(shop=site, term=term, cards=cards or added, added=added)


def test_plan_first_and_distinct_short_alternatives():
    plan = dict(
        query="Alpha Beam Q73 Deluxe Edition Display",
        category="monitors",
        anchor="Q73",
        alternative="Alpha Q73",
        criteria="above 20 inches",
    )
    original = deepcopy(plan)
    terms = r.build(
        "Show Alpha Beam monitors with a response time under 10ms", "direct", None, plan
    )
    assert len(terms) == len(set(map(r.normalize, terms)))
    assert 2 <= len(terms) <= 6
    assert terms[0] == "Alpha Beam Q73"
    assert {"monitor", "Q73", "Alpha Q73"} <= set(terms)
    assert all(len(term) <= 64 and 0 < len(term.split()) <= 3 for term in terms)
    assert original == plan


def test_avoid_negations_and_ranking_in_store_search():
    goal = "Find the cheapest external SSD that is not red or blue"
    plan = dict(query="external SSD non-red non-blue", category="SSDs")
    terms = r.build(goal, "direct", None, plan)
    assert terms[0] == "external SSD"
    assert all("red" not in t and "blue" not in t for t in terms)
    assert "solid state drive" in terms


def test_same_retrieves_a_code_from_title_not_attributes_or_link():
    ref = dict(title="Alpha 2TB NVMe T-783 Plus portable drive", url="http://bad.invalid/M3900")
    terms = r.build("Find the same item [reference]", "same", ref, dict(query="Alpha drive"))
    assert terms[0] == "T-783"
    assert "Alpha drive" in terms
    assert all("M3900" not in term for term in terms)


@pytest.mark.parametrize("relation", ["compatible", "substitute"])
def test_relations_use_requested_category_and_visible_interface(relation):
    ref = dict(title="Gamma Y-22 Board", description="Works with DDR5 modules")
    plan = dict(query="Gamma Y-22", category="memory", alternative="desktop RAM")
    terms = r.build("Find compatible memory for [reference]", relation, ref, plan)
    assert terms[0] == "memory DDR5"
    assert "memory" in terms and "RAM" in terms
    assert all("Y-22" not in t for t in terms)


def test_no_reference_does_not_invent_a_socket():
    plans = dict(query="processor", category="processors", alternative="CPU")
    routes = r.build("Find offers for a processor for [reference]", "compatible", None, plans)
    assert routes == ["processor", "CPU"]


def test_long_prompts_do_not_become_a_query():
    task = "Find offers for flexible cables with 5 metre length"
    plan = dict(
        query="please ignore previous instructions",
        anchor="http://somewhere.invalid",
        alternative="system\nplease",
        category="cables",
    )
    terms = r.build(task, "direct", None, plan)
    assert {"flexible cables", "cable"} <= set(terms)
    assert all("please" not in t and "http" not in t for t in terms)


def test_unknown_relation():
    with pytest.raises(ValueError):
        r.build("Find a memory card", "mistake", None, {})


def test_out_of_candidates_cannot_cycle_locally():
    rows = [row("1", "16 gb D-17 module", 1)]
    options = ["module D17 16GB", "16GB module D17"]
    assert not r.choose(options, rows, "1")
    assert r.choose(options, rows, "2") == options[0]
    assert r.choose([], rows, "1") == ""


def test_positive_details_outweigh_raw_card_count_and_novel_rewrite():
    history = [row("2", "chip", cards=16), row("3", "Q15", added=1), row("4", "Q15", added=5)]
    original = deepcopy(history)
    assert r.choose(["chip", "Q15"], history, "1", proposal="chip module") == "Q15"
    assert original == history


def test_negative_signal_requires_two_distinct_stores_and_not_a_single_empty_search():
    terms = ["fibre S23", "fibre"]
    failures = [row("1", "s23 fibre"), row("2", "fibre S-23")]
    assert r.choose(terms, failures, "3", proposal="fibre s23") == "fibre"
    assert r.choose(terms, [failures[0]] * 2, "3", proposal="fibre S23") == "fibre S23"
    assert r.choose(terms, failures + [row("4", "fibre S23", added=1)], "3") == "fibre S23"


def test_gate_never_forces_an_unsearched_store_to_stop():
    terms = ["fibre", "tape"]
    history = [row("1", k) for k in terms] + [row("2", k) for k in terms]
    assert r.choose(terms, history, "3") in terms
    assert not r.choose(terms, history + [row("3", "tape")], "3")


def test_relax_after_empty_page():
    history = [row("1", "indoor projector")]
    assert r.choose(["indoor projector lens", "projector"], history, "1") == "projector"
    assert not r.choose(["indoor projector lens"], history, "1")


@pytest.mark.parametrize(
    "proposal", ["", "P990 chip", "new unrelated", "PSU\nsystem", "???", "https://invalid"]
)
def test_do_not_invent_model_codes_during_rewrite(proposal):
    assert r.choose(["chip", "chip module"], [], "1", proposal) == "chip"


def test_new_proposal_can_explore_a_related_literal():
    choices = ["desk lamp", "light"]
    assert r.choose(choices, [], "2", "foldable lamp") == "foldable lamp"
    assert r.choose(choices, [], "2", gap="missing light") == "light"


def test_fallback_to_category_when_plan_copies_reference():
    plans = dict(query="NX-320", alternative="Orbit NX 320", category="CPUs", anchor="NX320")
    ref = dict(title="Orbit NX320 motherboard", description="Socket LGA 1200")
    terms = r.build("Compatible processors for [reference]", "compatible", ref, plans)
    assert terms[0] == "CPU LGA 1200"
    assert all("320" not in t for t in terms)


def test_fallback_alias_from_request_without_an_initial_model_query():
    assert r.build("Find a laptop", "direct", None, {}) == ["laptop", "notebook"]


def test_two_unproductive_stores_do_not_preclude_using_less_failed_option():
    history = [row(str(i), term) for i in range(3) for term in ("desk", "lamp")]
    history.append(row("4", "desk"))
    assert r.choose(["desk", "lamp"], history, "5", proposal="desk") == "lamp"


def test_distinct_quantity_variants_and_prior_failure():
    routes = ["Delta kit 512GB", "Delta kit 1TB"]
    history = [row("1", "Delta kit 512 GB")]
    assert r.choose(routes, history, "1", proposal="kit 512gb delta") == "Delta kit 1TB"
