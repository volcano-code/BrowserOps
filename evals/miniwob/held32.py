"""Secondary results stay separate from the original unseen-template study."""

from evals.miniwob import panels32

SCREENS = "grounded32"
REPAIR = panels32.cases("unseen")
SEEDS = [{**row, "seed": row["seed"] + 90} for row in REPAIR]
ARMS = {"repair": (SCREENS,), "seeds": (panels32.MAIN, SCREENS)}
CASES = {"repair": REPAIR, "seeds": SEEDS}
