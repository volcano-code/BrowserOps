"""Fixed R33 registry. Identify holdouts by upstream IDs without reading their answers."""

from evals.miniwob import held31, panels31, panels32

OLD = "hybrid32"
NEW = "plan33"
ARMS = (OLD, NEW, "no_plan33", "no_replan33")
UI = ("grounded32", "surface33")
ACTION_LIMIT = 60
CALL_LIMIT = 14
PAGES = 2
LOCAL = panels32.SMALL
CLOUD = "deepseek-flash"


def shop(family, index):
    return dict(task=f"Webmall_{family}_Task{index}", group=family, seed=0)


SPECIFIC = "Find_Specific_Product"
CHEAPEST = "Find_Cheapest_Offer"
CASES = {
    "review": [shop(SPECIFIC, 6), shop(CHEAPEST, 2), shop(CHEAPEST, 6)],
    "fresh": [shop(SPECIFIC, 3), shop(CHEAPEST, 7), shop(SPECIFIC, 9), shop(CHEAPEST, 8)],
    "transfer": [
        shop("Products_Fulfilling_Specific_Requirements", 1),
        shop("Cheapest_Offer_Specific_Requirements", 2),
    ],
    "repair": [
        dict(task=task, seed=seed, group="repair")
        for task, seed in (
            ("use-colorwheel", 3295),
            ("use-colorwheel", 3296),
            ("email-inbox-nl-turk", 3292),
            ("resize-textarea", 3201),
        )
    ],
}


def validate():
    previous = {
        r["task"] for r in panels31.cases("mall31") + held31.NEW + panels32.cases("external")
    } | {shop(SPECIFIC, 7)["task"]}  # Adapter smoke in R32.
    unseen = [r["task"] for name in ("fresh", "transfer") for r in CASES[name]]
    if len(set(unseen)) != 6 or previous.intersection(unseen):
        raise ValueError("reused holdout")


def cases(panel):
    validate()
    return [c.copy() for c in CASES[panel]]


def arms(panel):
    return UI if panel == "repair" else ARMS
