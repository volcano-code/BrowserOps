"""R31 follow-up. Never overwrite the four primary WebMall arms."""

from evals.miniwob import panels31

REGRESSION = panels31.cases("mall31")
NEW = [
    {"task": "Webmall_Find_Specific_Product_Task8", "seed": 0, "group": "Specific_Product"},
    {"task": "Webmall_Find_Cheapest_Offer_Task5", "seed": 0, "group": "Cheapest_Offer"},
]
CASES = {"review31": REGRESSION, "external31": NEW}
ARMS = {"review31": ("research31",), "external31": ("plan31", "research31")}
