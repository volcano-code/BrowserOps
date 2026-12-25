"""Read-only Playwright tools for the original four local WebMall shops.

The policy gets the goal and visible offers. The caller keeps the audit and
trace outside the prompt. No catalogue, grader or generated URL feeds search.
"""

from __future__ import annotations

import hashlib
import re
from contextlib import ExitStack, suppress
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

from playwright.sync_api import Error, Page, Route, sync_playwright

from evals.miniwob import catalog31, run

SHOPS = {i: f"http://localhost:{18080 + i}" for i in range(1, 5)}
FRONTEND = "http://localhost:18085"
LINK = 'a[href*="/product/"]:visible'
PRODUCT = re.compile(r"/product/[\w.%~-]+/?")
SEARCH_PARAMS = {"s", "post_type", "product_cat", "category", "dgwt_wcas", "type_aws"}
CSP = (
    "default-src 'self' 'unsafe-inline' data:; connect-src 'none'; frame-src 'none'; "
    "object-src 'none'; form-action 'self'; base-uri 'self'"
)


def local(text: str) -> str:
    for i, site in SHOPS.items():
        text = text.replace(f"https://shop{i}.test", site)
    return text.replace(catalog31.FRONTEND, FRONTEND)


def allowed(url: str, kind: str) -> bool:
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin == FRONTEND:
        return kind == "document" and parts.path == "/" and not parts.query
    if origin not in SHOPS.values() or "\\" in url:
        return False
    if kind == "document":
        if PRODUCT.fullmatch(parts.path):
            return not parts.query
        params = parse_qs(parts.query, keep_blank_values=True)
        return parts.path == "/" and (
            not parts.query or (len(params.get("s", [])) == 1 and params.keys() <= SEARCH_PARAMS)
        )
    return (
        kind in {"image", "script", "stylesheet", "font"}
        and parts.path.startswith(("/wp-content/", "/wp-includes/"))
        and parts.path.lower().endswith(
            (
                ".css",
                ".js",
                ".mjs",
                ".woff2",
                ".woff",
                ".ttf",
                ".jpeg",
                ".jpg",
                ".png",
                ".webp",
                ".svg",
                ".gif",
                ".avif",
            )
        )
        and parse_qs(parts.query, keep_blank_values=True).keys() <= {"ver", "version", "v"}
    )


def amount(text: str) -> str:
    """Normalize one displayed price. Reject price ranges and conflicting values."""
    raw = re.sub(r"\s+", "", text).strip("€$£")
    if not re.fullmatch(r"\d+(?:[.,]\d{3})*(?:[.,]\d{2})?", raw):
        return ""
    cents = re.search(r"[.,](\d{2})$", raw)
    integer = raw[:-3] if cents else raw
    return re.sub(r"[.,]", "", integer) + "." + (cents[1] if cents else "00")


# Respect the document's order, not the reference product list. Only current
# prices count (WooCommerce uses <del> for the original and <ins> for sales).
READ = """detail => {
    const shown = e => e && e.getClientRects().length &&
        getComputedStyle(e).visibility === 'visible';
    const find = (e, css) => [...e.querySelectorAll(css)].find(shown);
    const text = e => (e?.innerText || '').replace(/\\s+/g, ' ').trim();
    function price(element) {
        const p = find(element, '.price,.wc-block-components-product-price');
        if (!p) return '';
        const sale = find(p, 'ins') || p;
        const amounts = [...sale.querySelectorAll('.amount')].filter(el =>
            shown(el) && !el.closest('del'));
        return amounts.length === 1 ? text(amounts[0]) : text(sale);
    }
    if (detail) {
        const heading = find(document, '.product_title, h1.entry-title, .wp-block-post-title')
            || find(document, '.page-title') || find(document, 'main h1');
        const summary = find(document,'.summary,.entry-summary')
            || find(document,'main') || document;
        return [{url:location.href, title:text(heading), price:price(summary)}];
    }
    const items = [];
    for (const a of document.querySelectorAll('a[href*="/product/"]')) {
        if (!shown(a) || a.closest('aside,footer,nav,header,.related,.upsells')) continue;
        const card = a.closest('li.product,div.product,article,.wc-block-grid__product,'+
            '.wc-block-product,li.type-product,.product-item') || a.parentElement;
        const heading = find(card, '.woocommerce-loop-product__title,.wp-block-post-title,h2,h3');
        const title = text(heading) || text(a) || find(a,'img')?.alt;
        if (title) items.push({url:a.href,title,price:price(card)});
    }
    return items;
}"""


def offers(page: Page, shop: int) -> list[dict[str, str]]:
    detail = bool(PRODUCT.fullmatch(urlsplit(page.url).path))
    items = {}
    for row in page.evaluate(READ, detail):
        url = row["url"].rstrip("/")
        if url.startswith(SHOPS[shop] + "/product/") and allowed(url, "document") and row["title"]:
            items.setdefault(url, dict(title=row["title"], price=amount(row["price"]), url=url))
    return list(items.values())[:6]


class Grader(catalog31.Grader):
    def __init__(self, root: Path, answers: list[str]):
        self.answers = set(answers)
        if not answers or len(self.answers) != len(answers):
            raise ValueError("invalid solution set")
        self.seen = set()
        official = catalog31._upstream(root)
        # The isolated evaluator's environment is private to this instance.
        official.os.getenv = {"FRONTEND_URL": FRONTEND}.get
        self.checklist = official.Checklist(
            {"correct_answer": {"type": "string", "answers": answers}}
        )
        self.evaluator = official.EvaluatorComb(
            [official.StringEvaluator(), official.URLEvaluator()]
        )


class Session:
    """One original WebMall string task. Index offers in each shop from zero."""

    def __init__(self, root: Path, task: str, *, evidence: Path | None = None):
        spec = catalog31.tasks(root)[task]
        self.goal = local(spec["goal"])
        self._grader = Grader(root, [local(a) for a in spec["answers"]])
        self._form = catalog31.frontend(root).encode()
        self._evidence = evidence
        self._stack = ExitStack()
        self._results: dict[int, tuple[str, list[dict[str, str]]]] = {}
        self._metrics: dict = {}
        self.trace: list[dict] = []
        self._searched: list[str] = []
        self._visited: list[str] = []

    def __enter__(self):
        try:
            if self.trace:
                raise ValueError("session cannot be reused")
            if self._evidence:
                self._evidence.mkdir(parents=True, exist_ok=True)
            pw = self._stack.enter_context(sync_playwright())
            browser = pw.chromium.launch(
                executable_path=run.chromium().get("executable_path"),
                args=[
                    "--no-proxy-server",
                    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE localhost",
                ],
            )
            self._stack.callback(browser.close)
            ctx = browser.new_context(
                service_workers="block", viewport={"width": 1330, "height": 880}
            )
            self._stack.callback(ctx.close)
            ctx.route("**/*", self._route)
            self._page = ctx.new_page()
            self._page.set_default_timeout(12000)
            self._goto(FRONTEND + "/", "start")
            return self
        except BaseException:
            self._stack.close()
            raise

    def __exit__(self, *_):
        self._stack.close()

    def _route(self, route: Route):
        req = route.request
        if req.method != "GET" or not allowed(req.url, req.resource_type):
            return route.abort()
        # Check redirect targets before the browser follows them. Do not
        # allow a local page to import remote resources or submit POSTs.
        try:
            response = route.fetch(max_redirects=0, timeout=11000)
        except Error:
            return route.abort()
        try:
            if 300 <= response.status < 400:
                target = urljoin(req.url, response.headers.get("location", ""))
                if not allowed(target, req.resource_type):
                    return route.abort()
            if req.url == FRONTEND + "/" and response.body() != self._form:
                return route.abort()
            # WordPress injects speculationrules. Stop the browser prefetching
            # products outside guarded clicks. Keep the pinned answer script.
            policy = CSP if req.url == FRONTEND + "/" else CSP + "; script-src 'self'"
            headers = {**response.headers, "content-security-policy": policy}
            route.fulfill(response=response, headers=headers)
        finally:
            with suppress(Error):  # outstanding asset when its tab closes
                response.dispose()

    def _record(self, action: str, **data):
        url = self._page.url
        if not allowed(url, "document"):
            raise ValueError("unexpected document")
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

    def _goto(self, url: str, action: str, **data):
        if self._metrics.get("done"):
            raise ValueError("already submitted")
        response = self._page.goto(url, wait_until="domcontentloaded")
        if not response or not response.ok or self._page.url != url:
            raise ValueError("unexpected WebMall response")
        self._record(action, **data)

    def search(self, shop: int, query: str) -> list[dict[str, str]]:
        if type(shop) is not int or shop not in SHOPS:
            raise ValueError("invalid store")
        if not query.strip() or not query.isprintable() or len(query) > 160:
            raise ValueError("invalid query")
        site = SHOPS[shop]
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
            or (not PRODUCT.fullmatch(parts.path) and parse_qs(parts.query).get("s") != [query])
        ):
            raise ValueError("search was not completed")
        items = offers(self._page, shop)
        self._searched.append(site)
        self._results[shop] = url, items
        self._record("search", shop=shop, query=query, items=items)
        return [r.copy() for r in items]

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
            links = self._page.locator(LINK)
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

    def submit(self, urls: list[str]) -> dict:
        if any(
            not allowed(url, "document") or not PRODUCT.fullmatch(urlsplit(url).path)
            for url in urls
        ):
            raise ValueError("non-product answer")
        self._goto(FRONTEND + "/", "open_answer")
        text = "###".join(urls) or "Done"
        self._page.locator("#finalInput").fill(text)
        self._record("fill_answer", text=text)
        self._page.locator("#submitBtn").click()
        self._record("submit")
        if self._metrics["submitted"] != text:
            raise ValueError("submission readback failed")
        return self.audit()

    def audit(self) -> dict:
        searched_all = set(self._searched) == set(SHOPS.values())
        return {
            **self._metrics,
            "visited": self._visited.copy(),
            "searched": self._searched.copy(),
            "searched_all": searched_all,
            "visited_answers": self._grader.seen == self._grader.answers,
            "grader_success": self._metrics["success"],
            "success": self._metrics["success"] and searched_all,
        }
