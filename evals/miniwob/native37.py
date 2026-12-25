"""Inspect any observed search card by its store, listing number and visible position."""

from __future__ import annotations

from evals.miniwob import host36, native33


def slot(listing: int, position: int) -> int:
    """Keep 0..LIMIT-1 as the current-page API for frozen earlier policies."""
    if (
        type(listing) is not int
        or listing < 1
        or type(position) is not int
        or not 0 <= position < native33.LIMIT
    ):
        raise ValueError("invalid observed card")
    return listing * native33.LIMIT + position


class Session(host36.Session):
    """Only recorded search results can be revisited. No URL comes from the planner."""

    _slot: int | None = None

    def _record(self, action: str, **data):
        if action == "inspect" and self._slot is not None:
            data["index"] = self._slot
        super()._record(action, **data)

    def inspect(self, shop: int, index: int) -> dict[str, str]:
        if type(shop) is not int or type(index) is not int or shop not in self._results:
            raise ValueError("invalid inspection")
        if index < native33.LIMIT:
            return super().inspect(shop, index)
        listing, position = divmod(index, native33.LIMIT)
        pages = [
            r for r in self.trace if r["action"] in ("search", "next_page") and r["shop"] == shop
        ]
        if listing > len(pages) or position >= len(pages[listing - 1]["items"]):
            raise ValueError("unseen card")
        saved = self._results[shop]
        source = pages[listing - 1]
        self._results[shop] = source["url"], source["items"]
        self._slot = index
        try:
            # Original tool performs the return navigation, checks the observed href
            # is still a visible link, clicks and verifies the resulting detail URL.
            return super().inspect(shop, position)
        finally:
            self._slot = None
            self._results[shop] = saved
