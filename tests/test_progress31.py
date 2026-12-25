from evals.miniwob import planner31, screen31
from evals.miniwob import progress31 as ui


def policy():
    return ui.Progress(planner31.Memory(True), True)


def test_distinguish_same_named_role_and_preserve_expansion():
    page = """[7] tab 'Article', expanded=True
[8] tab 'Submit', expanded=False
[9] button 'Submit'"""
    assert policy().scope(page, "Expand an article and submit.") == {"click": ["9"]}
    assert "8" in policy().scope(page, "Choose the Submit tab.")["click"]
    assert "7" in policy().scope(page, "Close article")["click"]


def test_name_uses_descendant_before_next_control():
    page = """[3] generic, clickable
[4] image ''
StaticText 'About'
[5] generic, clickable
[6] link 'Contact'"""
    assert ui.names(page)["3"] == "generic About"
    assert "Contact" not in ui.names(page)["5"]


def test_unconfirmed_date_blocks_commit():
    engine = policy()
    page = "[3] textbox 'Date', readonly=True, clickable\n[4] button 'Confirm'"
    request = "Choose 03/08/2017 and confirm"
    assert "4" not in engine.scope(page, request)["click"]
    assert "4" in engine.scope(page + "\nStaticText '03/08/2017'", request)["click"]
    assert ui.literals("sample 02/30/2026") == []


def test_supplemental_ui_panel():
    assert len(screen31.cases("ui_repair")) == 8
    assert len(screen31.cases("ui_new")) == 4
