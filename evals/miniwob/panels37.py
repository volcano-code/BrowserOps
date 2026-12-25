"""Pre-register separate WebMall regression and external ESCI comparisons."""

from evals.miniwob import panels36

ENGINE = "local"
MODEL = panels36.panels35.MODEL
DIGEST = "500a1f067a9f782620b40bee6f7b0c89e17ae61f686b92c24933e4ca4b2b8b41"
LARGE = "deepseek-r1:32b"
R1 = "edba8017331d15236e57480eb45406c0d721db77a4cdcf234df500fc2ad3960c"
OLD = "focus36"
NEW = "hybrid37"
ARMS = (OLD, NEW, "sparse37", "single37", "rule37")
CASES = {name: panels36.CASES[name] for name in ("specific", "vague")}
ACTION_LIMIT = panels36.ACTION_LIMIT
CALL_LIMIT = panels36.CALL_LIMIT
EXTERNAL = ("first", NEW, "sparse37", "single37", "all37")
TEST = "35c0410476beec5ba18d9f5d7e1985a5bb7abe0a08ccb170e9e340d77444458c"
LABELS = "d6568a800e8e85788a6210d78f5c41c2f652dc55a704f70f0a844334adf836de"
PAGES = 5
SIZE = 8
TOP = 5
LARGE_CASES = 12


def registry():
    return [
        (name, arm, i, case.copy())
        for name, rows in CASES.items()
        for i, case in enumerate(rows, 1)
        for arm in ARMS
    ]
