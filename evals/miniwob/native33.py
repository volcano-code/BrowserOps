"""Original WebMall shops with bounded catalogue pages and visible detail excerpts.

Listings are scoped to the most recent search or page in a given shop. A page
turn must use an actual same-shop link observed on that listing, not an inferred
URL. The original host grader observes every navigation including page turns.
"""

from __future__ import annotations

import hashlib
import re
from contextlib import suppress
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, Page, Route

from evals.miniwob import native32 as base

SHOPS = base.SHOPS
FRONTEND = base.FRONTEND
local = base.local
LIMIT = 18
PAGED = re.compile(r"/page/([1-9]\d{0,3})/?")
PAGES = {"paged", "product-page"}


def page_number(url: str) -> int:
    """Return zero for anything outside the read-only search surface."""
    parts = urlsplit(url)
    if (
        f"{parts.scheme}://{parts.netloc}" not in base.SHOPS.values()
        or parts.fragment
        or "\\" in url
    ):
        return 0
    args = parse_qs(parts.query, keep_blank_values=True)
    if (
        not args.get("s", [""])[0].strip()
        or any(len(v) != 1 for v in args.values())
        or not args.keys() <= base.SEARCH_PARAMS | PAGES
    ):
        return 0
    numbers = args.keys() & PAGES
    if match := PAGED.fullmatch(parts.path):
        return 0 if numbers else int(match[1])
    if parts.path != "/" or len(numbers) > 1:
        return 0
    if not numbers:
        return 1
    value = args[next(iter(numbers))][0]
    return int(value) if re.fullmatch(r"[1-9]\d{0,3}", value) else 0


def consecutive(current: str, href: str) -> bool:
    """Pagination must preserve the search, filters, and store exactly."""
    n = page_number(current)
    if not n or page_number(href) != n + 1:
        return False

    def signature(url):
        parts = urlsplit(url)
        args = parse_qs(parts.query, keep_blank_values=True)
        return parts.netloc, {k: v for k, v in args.items() if k not in PAGES}

    return signature(current) == signature(href)


def amount(text: str) -> str:
    """Read a single storefront amount, rejecting mixed currencies and ranges."""
    text = re.sub(r"\s+", " ", text).strip()
    value = re.sub(r"^(?:€|EUR)\s*|\s*(?:€|EUR)$", "", text, flags=re.I)
    if not re.fullmatch(
        r"(?:\d+|\d{1,3}(?: \d{3})+)(?:[,.]\d{2})?"
        r"|\d{1,3}(?:,\d{3})+(?:\.\d{2})?"
        r"|\d{1,3}(?:\.\d{3})+(?:,\d{2})?",
        value,
    ):
        return ""
    return base.amount(value)


# Use the native, rendered titles and amounts on both block and classic
# themes. Never read hidden fields, data attributes or script state.
READ = r"""detail => {
    const shown = e => e && e.getClientRects().length &&
        getComputedStyle(e).visibility === 'visible' &&
        !e.closest('del,s,[hidden],.screen-reader-text');
    const find = (e, css) => [...e.querySelectorAll(css)].find(shown);
    const text = e => (e?.innerText || '').replace(/\s+/g, ' ').trim();
    function price(card) {
        const block = find(card, '.price,.wc-block-components-product-price,'+
            '.wp-block-woocommerce-product-price,[itemprop="price"]');
        const scope = find(block || card, 'ins') || block || card;
        const amounts = [...scope.querySelectorAll('.amount')].filter(shown);
        const values = [...new Set(amounts.map(el => text(find(el, 'bdi') || el)))];
        if (values.length) return values.length === 1 ? values[0] : '';
        return block ? text(scope) : '';
    }
    if (detail) {
        const summary = find(document,'.summary,.entry-summary')
            || find(document,'main') || document;
        const heading = find(summary, '.product_title,.wp-block-post-title,h1.entry-title')
            || find(document, '.product_title, h1.entry-title, .wp-block-post-title')
            || find(document, '.page-title') || find(document, 'main h1');
        const details = find(document, '.woocommerce-Tabs-panel--description')
            || find(document, '.woocommerce-product-details__short-description,'+
                '.wp-block-post-excerpt,.wp-block-post-content,[itemprop="description"]');
        return [{url:location.href,title:text(heading),price:price(summary),
            description:text(details).replace(/^Description\s+/i,'')}];
    }
    const rows = [];
    for (const a of document.querySelectorAll('a[href*="/product/"]')) {
        if (!shown(a) || a.closest('aside,footer,nav,header,.related,.upsells')) continue;
        const card = a.closest('li.product,div.product,article,.wc-block-grid__product,'+
            '.wc-block-product,li.type-product,.product-item,[itemtype$="/Product"]')
            || a.parentElement;
        const heading = find(card,'.woocommerce-loop-product__title,.wp-block-post-title,'+
            '[itemprop="name"],h2,h3,h4');
        const title = text(heading) || text(a) || find(a,'img')?.alt;
        if (title) rows.push({url:a.href,title,price:price(card)});
    }
    return rows;
}"""


def offers(page: Page, shop: int) -> list[dict[str, str]]:
    detail = bool(base.PRODUCT.fullmatch(urlsplit(page.url).path))
    items = {}
    for row in page.evaluate(READ, detail):
        url = row["url"].rstrip("/")
        if (
            row["title"]
            and url.startswith(base.SHOPS[shop] + "/product/")
            and not urlsplit(url).fragment
            and base.allowed(url, "document")
        ):
            item = dict(title=row["title"], price=amount(row["price"]), url=url)
            if detail:
                item["description"] = row.get("description", "")[:350]
            items.setdefault(url, item)
        if len(items) == LIMIT:
            break
    return list(items.values())


class Session(base.Session):
    def __init__(self, root: Path, task: str, *, evidence: Path | None = None):
        super().__init__(root, task, evidence=evidence)
        self._next: dict[int, str] = {}
        self._queries: dict[int, str] = {}
        self._pages: set[str] = set()

    def _route(self, route: Route):
        req = route.request
        if req.url not in self._pages:
            return super()._route(route)
        if req.resource_type != "document" or req.method != "GET":
            return route.abort()
        try:
            response = route.fetch(max_redirects=0, timeout=11000)
        except Error:
            return route.abort()
        try:
            if response.status != 200:
                return route.abort()
            headers = {
                **response.headers,
                "content-security-policy": base.CSP + "; script-src 'self'",
            }
            route.fulfill(response=response, headers=headers)
        finally:
            with suppress(Error):
                response.dispose()

    def _record(self, action: str, **data):
        if self._page.url not in self._pages:
            return super()._record(action, **data)
        # Keep the R32 guard unchanged for all other documents. Only pages
        # previously bound by the actual pagination link can take this path.
        url = self._page.url
        self._metrics = self._grader.step(self._page)
        if not self._visited or self._visited[-1] != url:
            self._visited.append(url)
        row = dict(action=action, url=url, **data)
        if self._evidence:
            png = self._page.screenshot(animations="disabled", caret="hide")
            digest = hashlib.sha256(png).hexdigest()
            (self._evidence / (digest + ".png")).write_bytes(png)
            row["image"] = digest
        self.trace.append(row)

    def _pagination(self):
        return self._page.locator("a[href]:visible").evaluate_all("links=>links.map(a=>a.href)")

    def _listing(self, shop: int, query: str, action: str) -> list[dict[str, str]]:
        url = self._page.url
        rows = offers(self._page, shop)
        turn = next((href for href in self._pagination() if consecutive(url, href)), "")
        self._next[shop] = turn
        self._queries[shop] = query
        self._results[shop] = url, rows
        self._record(action, shop=shop, query=query, items=rows, has_next=bool(turn))
        return [row.copy() for row in rows]

    def search(self, shop: int, query: str) -> list[dict[str, str]]:
        if type(shop) is not int or shop not in base.SHOPS:
            raise ValueError("invalid store")
        if not query.strip() or not query.isprintable() or len(query) > 160:
            raise ValueError("invalid query")
        site = base.SHOPS[shop]
        self._goto(site + "/", "open_shop", shop=shop)
        field = self._page.locator(
            'form:has(input[name="post_type"][value="product"]) input[name="s"]:visible'
        ).first
        if not field.count():
            field = self._page.locator('form input[name="s"]:visible').first
        field.fill(query)
        if field.input_value() != query:
            raise ValueError("search input changed")
        self._record("fill_search", shop=shop, query=query)
        with self._page.expect_navigation(wait_until="domcontentloaded") as nav:
            field.press("Enter")
        url = self._page.url
        parts = urlsplit(url)
        if (
            not nav.value
            or not nav.value.ok
            or not url.startswith(site + "/")
            or (
                not base.PRODUCT.fullmatch(parts.path) and parse_qs(parts.query).get("s") != [query]
            )
        ):
            raise ValueError("search was not completed")
        self._searched.append(site)
        return self._listing(shop, query, "search")

    def next_page(self, shop: int) -> list[dict[str, str]]:
        if self._metrics.get("done") or type(shop) is not int or not self._next.get(shop):
            raise ValueError("no next page")
        listing = self._results[shop][0]
        if self._page.url != listing:
            self._goto(listing, "return_results", shop=shop)
        target = self._next[shop]
        links = self._pagination()
        if target not in links or not consecutive(self._page.url, target):
            raise ValueError("pagination link changed")
        self._pages.add(target)
        with self._page.expect_navigation(wait_until="domcontentloaded") as nav:
            self._page.locator("a[href]:visible").nth(links.index(target)).click()
        if not nav.value or not nav.value.ok or self._page.url != target:
            raise ValueError("unexpected next page")
        return self._listing(shop, self._queries[shop], "next_page")

    def inspect(self, shop: int, index: int) -> dict[str, str]:
        if self._metrics.get("done") or type(shop) is not int or shop not in self._results:
            raise ValueError("no active search")
        listing, items = self._results[shop]
        if type(index) is not int or not 0 <= index < len(items):
            raise ValueError("invalid result index")
        if self._page.url != listing:
            self._goto(listing, "return_results", shop=shop)
        expected = items[index]["url"]
        if self._page.url.rstrip("/") != expected:
            links = self._page.locator(base.LINK)
            urls = links.evaluate_all("anchors=>anchors.map(a=>a.href.replace(/\\/$/,''))")
            if expected not in urls:
                raise ValueError("result disappeared")
            with self._page.expect_navigation(wait_until="domcontentloaded") as nav:
                links.nth(urls.index(expected)).click()
            if not nav.value or not nav.value.ok or self._page.url.rstrip("/") != expected:
                raise ValueError("product URL changed")
        detail = offers(self._page, shop)
        if len(detail) != 1 or detail[0]["url"] != expected:
            raise ValueError("product details unavailable")
        self._record("inspect", shop=shop, index=index, item=detail[0])
        return detail[0].copy()
