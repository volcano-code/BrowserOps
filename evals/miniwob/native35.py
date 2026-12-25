"""Read only explicit product links in the task, never site text or generated URLs."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from evals.miniwob import native32, native33, panels35, research31, run33


def references(goal: str) -> list[str]:
    result = []
    for value in re.findall(r"https?://[^\s<>\"']+", research31.brief(goal)):
        url = value.rstrip(".,;!)]").rstrip("/")
        parts = urlsplit(url)
        if (
            url != f"http://{parts.netloc}{parts.path}"
            or f"http://{parts.netloc}" not in native32.SHOPS.values()
            or not re.fullmatch(r"/product/[a-zA-Z0-9_-][a-zA-Z0-9._~-]*", parts.path)
            or not native32.allowed(url, "document")
        ):
            continue
        if url not in result:
            result.append(url)
    return result


class Session(native33.Session):
    def reference(self, url):
        if (
            url not in references(self.goal)[:2]
            or self._metrics.get("done")
            or any(r["action"] == "reference" and r["item"]["url"] == url for r in self.trace)
        ):
            raise ValueError("expected an unread task product")
        shop = next(i for i, origin in native32.SHOPS.items() if url.startswith(origin + "/"))
        response = self._page.goto(url + "/", wait_until="domcontentloaded")
        if not response or not response.ok or self._page.url.rstrip("/") != url:
            raise ValueError("reference page did not match request")
        items = native33.offers(self._page, shop)
        if len(items) != 1 or items[0]["url"] != url:
            raise ValueError("no visible reference product")
        item = items[0]
        self._record("reference", shop=shop, item=item)
        return item.copy()


class Browser(run33.Browser):
    def reference(self, url):
        if self.used + 1 > panels35.ACTION_LIMIT:
            raise ValueError("insufficient action budget")
        op = dict(op="reference", args=[url], start=len(self.session.trace))
        self.ops.append(op)
        result = self.session.reference(url)
        op["end"] = len(self.session.trace)
        return result
