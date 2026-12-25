"""WDC Products entity retrieval on four isolated, simulated storefronts.

Build with `python -m evals.miniwob.wdc38 SOURCE_ZIP OUTPUT_DIRECTORY`.
Training rows, internal row IDs, match labels and evaluator state stay off the page.
Four virtual stores serve hash partitions of the original offers.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from contextlib import ExitStack
from html import escape
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from zipfile import ZipFile

from playwright.sync_api import Page, Route, sync_playwright

from evals.miniwob import native32, native33, native35, native37, run

HOME = "https://webdatacommons.org/largescaleproductcorpus/wdc-products/index.html"
SOURCE = (
    "https://data.dws.informatik.uni-mannheim.de/largescaleproductcorpus/"
    "data/wdc-products/80multi.zip"
)
ZIP_SHA = "5385e2491e82c7f6c208d8eac7ec777a4a44180769f3a339c99803ff2b068981"
SPLIT = "wdcproductsmulti80cc20rnd100un_gs.json.gz"
MEMBER_SHA = "3ea79159d852d4b190c048323e2b490cbaba84a06a01cdaecd99e9fb75f52514"
SHOPS = native32.SHOPS
FRONT = native32.FRONTEND + "/"
PAGE = 8
PANEL_SHA = "cb2465612ff3868e05ae1421285690461ca41641d47a1d922ccd5970d1b2032f"
ORIGINS = {site: k for k, site in SHOPS.items()}


def _digest(data: bytes):
    return hashlib.sha256(data).hexdigest()


def _encode(data) -> bytes:
    return (json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode()


def _key(scope: str, offer: int):
    return _digest(f"BrowserOps/R38/WDC/{scope}/{offer}".encode())


def _shop(offer: int):
    return 1 + int(_key("store", offer), 16) % 4


def _url(offer: int):
    return SHOPS[_shop(offer)] + "/product/" + _key("url", offer)[:24]


def _clean(value):
    text = re.sub(r"(?:https?://|www\.)\S+", "", value or "", flags=re.I)
    return " ".join(text.split())


def _products(rows):
    """Project the visible catalogue without consulting cluster or match fields."""
    catalogue = {}
    for row in rows:
        title = _clean(row["title"])
        brand = _clean(row.get("brand"))
        body = _clean(row.get("description"))
        url = _url(row["id"])
        if url in catalogue or not title:
            raise ValueError("bad WDC offer")
        catalogue[url] = dict(title=title[:240], description=(f"{brand} {body}").strip()[:350])
    return catalogue


def _sample(rows):
    """One reference per store, distinct clusters, each spanning two sellers."""
    pairs = defaultdict(list)
    for row in rows:
        if row["label"] != row["cluster_id"] or row["unseen"] is not True:
            raise ValueError("wrong WDC partition")
        pairs[row["label"]].append(row["id"])
    by_store = defaultdict(list)
    eligible = 0
    for pair in pairs.values():
        if len(pair) != 2 or len(set(pair)) != 2:
            raise ValueError("expected two distinct offers per entity")
        a, b = pair
        if _shop(a) == _shop(b):
            continue
        eligible += 1
        by_store[_shop(a)].append((a, b))
        by_store[_shop(b)].append((b, a))
    tasks, gold, used = [], {}, set()
    for shop in SHOPS:
        choices = [p for p in by_store[shop] if not used.intersection(p)]
        if not choices:
            raise ValueError("insufficient disjoint cross-store pairs")
        ref, match = min(choices, key=lambda p: _key("reference", p[0]))
        used.update((ref, match))
        goal = (
            f"<task>Open this reference offer {_url(ref)} and search all four shops. "
            "Find all offers in the other shops for the same product and exact variant. "
            "Exclude the reference itself and offers from its shop. "
            "Exclude related products and other variants. "
            "Names can differ across sellers. Return every matching product URL.</task>"
        )
        uid = f"w{shop:02d}"
        tasks.append(dict(id=uid, family="wdc", goal=goal))
        gold[uid] = [_url(match)]
    return tasks, gold, eligible


def _rows(archive, name):
    return [json.loads(line) for line in gzip.decompress(archive.read(name)).splitlines()]


def build(source: Path, out: Path):
    raw = source.read_bytes()
    if _digest(raw) != ZIP_SHA:
        raise ValueError("unexpected WDC archive")
    with ZipFile(BytesIO(raw)) as archive:
        if _digest(archive.read(SPLIT)) != MEMBER_SHA:
            raise ValueError("unexpected WDC test split")
        rows = _rows(archive, SPLIT)
        labels = {r["cluster_id"] for r in rows}
        if len(rows) != 1000 or len(labels) != 500:
            raise ValueError("unexpected test size")
        for subset in ("train", "valid"):
            name = f"wdcproductsmulti80cc20rnd000un_{subset}_large.json.gz"
            if labels.intersection(r["cluster_id"] for r in _rows(archive, name)):
                raise ValueError("test entities overlap development set")
    products = _products(rows)
    tasks, gold, eligible = _sample(rows)
    data = {"catalog.json": products, "tasks.json": tasks, "gold.json": gold}
    files = {key: _encode(obj) for key, obj in data.items()}
    note = f"""# BrowserOps R38 · WDC Products

[WDC Products]({HOME}) · [80multi.zip]({SOURCE}) · [paper](https://arxiv.org/abs/2301.09521)

Source credit to Ralph Peeters, Christian Bizer and the Web Data Commons team at
the University of Mannheim. Local evaluation material only. The project code
licence does not cover third-party data. The download page does not identify
a specific redistribution licence for the test offers. Check with the source
before redistributing any product text.

The 80% corner-case, 100% unseen test split contains 500 two-offer clusters.
Cluster IDs were checked against the large development subsets. All 1,000 test
offers remain searchable. Source IDs are independently hashed into a store and
an opaque URL. No original vendor URLs are provided in this split. Each shop
contributes one reference by lowest salted SHA-256 of its eligible offer IDs,
in shop order, without reusing a cluster. Eligible pairs span different stores.
Gold comes from entity membership, never from string similarity or model output.

The four storefronts and the query instructions were created for this study.
The benchmark supplies entity matches, not a browser agent test or an official
score. Source names and descriptions may be noisy. Text is whitespace-normalized,
external URLs stripped, titles limited to 240 characters and brand plus description
to 350. No prices are used across mixed currencies. Shop search ranks lexical
matches by title and description, eight results per page. Chromium fulfills all
documents from memory while offline. No real vendor site is contacted.
"""
    files["NOTICE.md"] = note.encode()
    meta = dict(
        source=SOURCE,
        benchmark=HOME,
        sha256=ZIP_SHA,
        test=SPLIT,
        member_sha256=MEMBER_SHA,
        offers=len(rows),
        entities=len(labels),
        cross_store_pairs=eligible,
        per_page=PAGE,
        offers_per_shop={str(k): sum(_shop(r["id"]) == k for r in rows) for k in SHOPS},
        development_overlap=0,
        files={k: _digest(v) for k, v in files.items()},
    )
    files["manifest.json"] = _encode(meta)
    if _digest(files["manifest.json"]) != PANEL_SHA:
        raise ValueError("WDC panel generation drifted")
    out.mkdir(parents=True, exist_ok=True)
    for name, data_bytes in files.items():
        path = out / name
        if not path.exists():
            path.write_bytes(data_bytes)
        elif path.read_bytes() != data_bytes:
            raise ValueError("refuse to overwrite changed WDC inputs")
    return meta


def _manifest(path: Path):
    data = (path / "manifest.json").read_bytes()
    if _digest(data) != PANEL_SHA:
        raise ValueError("unrecognized WDC panel")
    return json.loads(data)


def _read(path, manifest, name):
    contents = (path / name).read_bytes()
    if _digest(contents) != manifest["files"][name]:
        raise ValueError("WDC file changed")
    return contents


def load(path: Path):
    """Check the split and the separately sealed catalogue, prompts and gold."""
    manifest = _manifest(path)
    if manifest["sha256"] != ZIP_SHA or manifest["member_sha256"] != MEMBER_SHA:
        raise ValueError("wrong WDC source")
    for key in ("catalog.json", "NOTICE.md"):
        _read(path, manifest, key)
    return (
        json.loads(_read(path, manifest, "tasks.json")),
        json.loads(_read(path, manifest, "gold.json")),
    )


def _tokens(text):
    return set(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).casefold()))


class Storefront:
    """Search and product pages only see the projected store catalogue."""

    def __init__(self, catalogue):
        self.catalogue = catalogue
        self.docs = defaultdict(dict)
        self.df = defaultdict(Counter)
        for url, offer in catalogue.items():
            parts = urlsplit(url)
            site = f"{parts.scheme}://{parts.netloc}"
            if (
                site not in ORIGINS
                or not re.fullmatch(r"/product/[0-9a-f]{24}", parts.path)
                or parts.query
                or parts.fragment
                or set(offer) != {"title", "description"}
            ):
                raise ValueError("unexpected WDC listing")
            head, details = _tokens(offer["title"]), _tokens(offer["description"])
            self.docs[site][url] = (head, details)
            self.df[site].update(head | details)

    def results(self, site, query):
        terms = sorted(_tokens(query))
        docs = self.docs[site]
        counts = self.df[site]
        # Independent, deterministic OR search over the seller's public fields.
        weights = {k: math.log((1 + len(docs)) / (1 + counts[k])) + 1 for k in terms}
        hits = []
        for url, (title, body) in docs.items():
            score = math.fsum(
                weight * (4 if term in title else 1 if term in body else 0)
                for term, weight in weights.items()
            )
            if score > 0:
                hits.append((-score, url))
        return [url for _, url in sorted(hits)]

    def render(self, url):
        parts = urlsplit(url)
        site = f"{parts.scheme}://{parts.netloc}"
        if site not in ORIGINS or parts.fragment:
            return ""
        header = f"<header><strong>Store {ORIGINS[site]}</strong> · Product directory</header>"
        if parts.path.startswith("/product/"):
            record = self.catalogue.get(url.rstrip("/"))
            if not record or parts.query:
                return ""
            return (
                header
                + '<main><h1 class="product_title">'
                + escape(record["title"])
                + "</h1>"
                + '<div class="woocommerce-Tabs-panel--description">'
                + escape(record["description"])
                + "</div></main>"
            )
        if parts.path != "/":
            return ""
        form = (
            '<form action="/" method="get"><input name="s" aria-label="Search">'
            "<button>Search</button></form>"
        )
        if not parts.query:
            return header + form
        args = parse_qs(parts.query, keep_blank_values=True)
        page = native33.page_number(url)
        if not page or not set(args) <= {"s", "paged"}:
            return ""
        term = args["s"][0]
        found = self.results(site, term)
        start = (page - 1) * PAGE
        cards = []
        for href in found[start : start + PAGE]:
            title = escape(self.catalogue[href]["title"])
            cards.append(f'<article class="product"><a href="{href}/">{title}</a></article>')
        if start + PAGE < len(found):
            suffix = escape(urlencode({"s": term, "paged": page + 1}))
            cards.append(f'<a href="/?{suffix}">Next page</a>')
        return header + form + f"<h1>Results for {escape(term)}</h1>" + "".join(cards)


_FORM = """
<h1>Submit product links</h1>
<input id="finalInput" aria-label="Final answer">
<button id="submitBtn">Submit</button><output id="submittedResult"></output>
<script>
document.getElementById('submitBtn').onclick = () => {
    document.getElementById('submittedResult').textContent =
      document.getElementById('finalInput').value;
};
</script>"""
_STYLE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Product search</title>
<style>body{font:17px system-ui;color:#10273d;max-width:880px;margin:4rem auto}
header,article{padding:1rem 0;border-bottom:1px solid #dae0eb} a{color:#12698d}
input{width:70%;padding:.65rem} button{padding:.65rem} form{margin-top:1em}</style><body>"""


class _Grader(native32.Grader):
    """Exact URL scoring for this adaptation, independent of the store renderer."""

    def __init__(self, answers):
        self.answers = set(answers)
        self.seen = set()
        if len(answers) != 1:
            raise ValueError("expected one WDC counterpart")

    def step(self, page: Page):
        url = page.url.rstrip("/")
        if url in self.answers:
            self.seen.add(url)
        submitted = ""
        if page.url == FRONT:
            submitted = page.locator("#submittedResult").text_content() or ""
        urls = [] if submitted in ("", "Done") else submitted.split("###")
        return dict(
            score=(0.8 * len(set(urls) & self.answers) + 0.2 * len(self.seen)) / len(self.answers),
            wrong=sorted(set(urls) - self.answers),
            submitted=submitted,
            done=bool(submitted),
            visited_count=len(self.seen),
            success=self.seen == self.answers and sorted(urls) == sorted(self.answers),
        )


def _catalogue(path):
    return json.loads(_read(path, _manifest(path), "catalog.json"))


class Session(native37.Session):
    """Run the normal native browser tools with offline, in-memory routes only."""

    def __init__(self, path: Path, task: dict, answers: list):
        tasks, gold = load(path)
        if task not in tasks or answers != gold[task["id"]]:
            raise ValueError("unbound WDC case")
        catalogue = _catalogue(path)
        self.goal = task["goal"]
        refs = native35.references(self.goal)
        if (
            len(refs) != 1
            or refs[0] not in catalogue
            or any(
                u not in catalogue or urlsplit(u).netloc == urlsplit(refs[0]).netloc
                for u in answers
            )
        ):
            raise ValueError("expected a cross-store reference task")
        self.storefront = Storefront(catalogue)
        self._grader = _Grader(answers)
        self._evidence = None
        self._stack = ExitStack()
        self._results = {}
        self._metrics = {}
        self.trace = []
        self._searched = []
        self._visited = []
        self._next = {}
        self._queries = {}
        self._pages = set()

    def __enter__(self):
        if self.trace:
            raise ValueError("session cannot be reused")
        try:
            pw = self._stack.enter_context(sync_playwright())
            browser = pw.chromium.launch(executable_path=run.chromium().get("executable_path"))
            self._stack.callback(browser.close)
            ctx = browser.new_context(
                offline=True, service_workers="block", viewport={"width": 1330, "height": 880}
            )
            self._stack.callback(ctx.close)
            ctx.route("**/*", self._route)
            self._page = ctx.new_page()
            self._page.set_default_timeout(6000)
            self._goto(FRONT, "start")
            return self
        except BaseException:
            self._stack.close()
            raise

    def _route(self, route: Route):
        req = route.request
        if req.method != "GET" or req.resource_type != "document":
            return route.abort()
        body = _FORM if req.url == FRONT else self.storefront.render(req.url)
        if not body:
            return route.abort()
        csp = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"
        if req.url == FRONT:
            csp += "; script-src 'unsafe-inline'"
        route.fulfill(
            status=200,
            content_type="text/html; charset=utf-8",
            headers={"content-security-policy": csp},
            body=_STYLE + body + "</body></html>",
        )

    def submit(self, urls: list[str]):
        opened = {f["item"]["url"] for f in self.trace if f["action"] == "inspect"}
        if len(set(urls)) != len(urls) or not set(urls) <= opened:
            raise ValueError("submission not grounded in distinct detail visits")
        return super().submit(urls)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("destination", type=Path)
    args = cli.parse_args()
    print(json.dumps(build(args.source, args.destination), indent=2))


if __name__ == "__main__":
    main()
