"""WebMall R33 browsing invariants, independent of local store contents."""

import hashlib
import os
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import pytest

from evals.miniwob import catalog31
from evals.miniwob import native33 as n


@pytest.mark.parametrize(
    "price,expected",
    [
        ("€ 1.009,50", "1009.50"),
        ("1,099.00 EUR", "1099.00"),
        ("123", "123.00"),
        ("2\u202f700,03 €", "2700.03"),
        ("0,01€", "0.01"),
        ("$90", ""),
        ("7.90 - 12.90", ""),
        ("3,000,10 €", ""),
        ("€ 10 30", ""),
        ("From 23.00 EUR", ""),
    ],
)
def test_euro_amount(price, expected):
    assert n.amount(price) == expected


@pytest.mark.parametrize(
    "candidate,allowed",
    [
        ("/page/2/?s=Blue+Pen&post_type=product", True),
        ("/page/2/?post_type=product&s=Blue%20Pen", True),
        ("/?s=Blue+Pen&paged=2&post_type=product", True),
        ("/?post_type=product&s=Blue+Pen&product-page=2", True),
        ("/page/2/?s=Green+Pen&post_type=product", False),
        ("/page/2/?s=Blue+Pen&post_type=product&add-to-cart=1", False),
        ("/page/2/?s=Blue+Pen&s=Blue+Pen&post_type=product", False),
        ("/page/2/?s=Blue+Pen", False),
        ("/page/2/?s=Blue+Pen&post_type=product&paged=2", False),
        ("/page/3/?s=Blue+Pen&post_type=product", False),
        ("/page/0/?s=Blue+Pen&post_type=product", False),
        ("/checkout/?s=Blue+Pen&post_type=product", False),
    ],
)
def test_strict_pagination(candidate, allowed):
    current = n.SHOPS[1] + "/?s=Blue+Pen&post_type=product"
    assert n.consecutive(current, n.SHOPS[1] + candidate) == allowed
    assert not n.consecutive(current, n.SHOPS[2] + candidate)
    assert not n.consecutive(current, "https://example.invalid" + candidate)


def cards(start, stop):
    return "".join(
        f'<article><a href="/product/id{i}/"><h4>Item {i}</h4></a>'
        '<span class="price"><del><span class="amount">€9.99</span></del>'
        '<ins><span class="amount">8,79 EUR</span></ins></span></article>'
        for i in range(start, stop)
    )


@pytest.fixture
def fixtures(monkeypatch):
    path = os.environ.get("BROWSEROPS_WEBMALL_ROOT")
    if not path:
        pytest.skip("set BROWSEROPS_WEBMALL_ROOT to the pinned upstream checkout")
    root = Path(path)
    form = catalog31.frontend(root)
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            url = urlsplit(self.path)
            if self.headers["Host"] == urlsplit(n.base.FRONTEND).netloc:
                html = form
            elif url.path == "/page/2/":
                html = cards(31, 32)
            elif url.path.startswith("/product/"):
                i = url.path.strip("/").split("id")[1]
                html = (
                    f'<main><h1 class="product_title">Item {i}</h1>'
                    '<div class="price"><del>€9.99</del><ins>8,79 EUR</ins></div>'
                    '<p itemprop="description" hidden>hidden</p>'
                    '<div class="woocommerce-product-details__short-description">'
                    f"Visible {'x' * 400}</div></main>"
                )
            elif url.query:
                html = (
                    '<article hidden><a href="/product/id-hidden/">secret</a></article>'
                    + cards(1, 21)
                    + '<a href="/page/2/?s=wrong">Wrong query</a>'
                    + '<a href="/page/2/?s=test&add-to-cart=1">Not a search</a>'
                    + '<a href="/page/2/?s=test">More</a>'
                )
            else:
                html = '<form action="/"><input type="search" name="s"></form>'
            data = html.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass

    sites = {}
    with ExitStack() as stack:
        for i in range(1, 6):
            server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
            sites[i] = f"http://localhost:{server.server_port}"
            thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            stack.callback(thread.join)
            stack.callback(server.shutdown)
        monkeypatch.setattr(n.base, "FRONTEND", sites.pop(5))
        monkeypatch.setattr(n.base, "SHOPS", sites)
        spec = {"goal": "Test fixture", "answers": ["https://shop1.test/product/id31"]}
        monkeypatch.setattr(catalog31, "tasks", lambda _: {"demo": spec})
        yield root, hits


@pytest.mark.browser
def test_next_page_then_inspect_and_grade(fixtures, tmp_path):
    root, hits = fixtures
    with n.Session(root, "demo", evidence=tmp_path) as session:
        with pytest.raises(ValueError, match="no next page"):
            session.next_page(1)
        for i in (4, 3, 2, 1):
            rows = session.search(i, "test")
            assert len(rows) == n.LIMIT == 18
            assert session.trace[-1]["has_next"]
            assert rows[0]["title"] == "Item 1"
            assert rows[-1]["price"] == "8.79"
        rows[0]["url"] = "https://example.invalid/"
        item = session.inspect(1, 0)
        assert item["title"] == "Item 1"
        assert item["description"].startswith("Visible ")
        assert len(item["description"]) == 350
        assert item["price"] == "8.79"
        latest = session.next_page(1)
        assert len(latest) == 1 and latest[0]["title"] == "Item 31"
        assert session.trace[-2]["action"] == "return_results"
        frame = session.trace[-1]
        assert frame["items"] == latest
        assert frame["action"] == "next_page" and frame["query"] == "test"
        assert not frame["has_next"]
        assert hits.count("/page/2/?s=test") == 1
        assert not any("wrong" in url or "add-to-cart" in url for url in hits)
        with pytest.raises(ValueError, match="no next page"):
            session.next_page(1)
        with pytest.raises(ValueError, match="invalid result index"):
            session.inspect(1, 1)
        detail = session.inspect(1, 0)
        assert detail["url"] == latest[0]["url"]
        assert session.submit([detail["url"]])["success"]
        with pytest.raises(ValueError):
            session.next_page(2)
        for frame in session.trace:
            png = (tmp_path / (frame["image"] + ".png")).read_bytes()
            assert hashlib.sha256(png).hexdigest() == frame["image"]
