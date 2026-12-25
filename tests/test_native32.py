"""Exercise real Chromium with controlled HTTP responses and the pinned evaluator."""

import hashlib
import os
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from evals.miniwob import catalog31
from evals.miniwob import native32 as n


@pytest.mark.parametrize(
    "display,expected",
    [
        ("€239.99", "239.99"),
        ("2.345,50 €", "2345.50"),
        ("1 234,56\xa0€", "1234.56"),
        ("€1,045.09", "1045.09"),
        ("€0", "0.00"),
        ("899.00 – 990.00", ""),
        ("€239.99 €169.99", ""),
        ("", ""),
    ],
)
def test_amount(display, expected):
    assert n.amount(display) == expected


@pytest.mark.parametrize(
    "url,ok",
    [
        (n.SHOPS[1] + "/", True),
        (n.SHOPS[3] + "/product/example-slug/", True),
        (n.SHOPS[4] + "/?s=test&post_type=product", True),
        (n.FRONTEND + "/", True),
        (n.FRONTEND + "/?s=x", False),
        (n.SHOPS[1] + "/checkout/", False),
        (n.SHOPS[2] + "/product/test/?add-to-cart=5", False),
        (n.SHOPS[2] + "/?s=test&add-to-cart=5", False),
        (n.SHOPS[4] + "/?s=A&s=B", False),
        (n.SHOPS[1] + ".example.com/", False),
        ("https://shop1.test/", False),
        ("http://localhost:18080/", False),
    ],
)
def test_restricted_navigation(url, ok):
    assert n.allowed(url, "document") == ok


SHOP = b"""<!doctype html><form method="get" action="/">
<input name="s" type="search"><input type="hidden" name="post_type" value="product"></form>"""

RESULTS = b"""<!doctype html>
<nav><a href="/product/bogus/">Not an offer</a></nav>
<ul><li class="product">
  <a href="/product/alpha/"><h2>Alpha</h2>
    <span class="price"><del><span class="amount">85.00</span></del>
    <ins><span class="amount">70,00</span></ins></span></a>
  <a href="/product/alpha/">Same detail</a>
  <a href="/product/alpha/?add-to-cart=2">Add to cart</a></li>
<li class="product"><a href="/product/beta/"><h2>Beta</h2></a></li>
<li class="product"><a href="https://other.test/product/beta/">External</a></li>
<li hidden><a href="/product/hidden/">Hidden</a></li></ul>"""

DETAIL = b"""<!doctype html><h1 class="product_title">Alpha</h1>
<div class="summary"><p class="price">
<del><span class="amount">75.00</span></del>
<ins><span class="amount">65,00</span></ins></p></div>"""


@pytest.fixture
def upstream(monkeypatch):
    path = os.environ.get("BROWSEROPS_WEBMALL_ROOT")
    if not path:
        pytest.skip("set BROWSEROPS_WEBMALL_ROOT to the pinned upstream checkout")
    root = Path(path)
    form = catalog31.frontend(root).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlsplit(self.path)
            query = parse_qs(url.query).get("s", [""])[0]
            if self.headers["Host"] == urlsplit(n.FRONTEND).netloc:
                content = form
            elif query == "direct":
                self.send_response(302)
                self.send_header("Location", "/product/alpha/")
                self.end_headers()
                return
            elif url.path == "/product/alpha/":
                if self.headers["Host"] == urlsplit(n.SHOPS[4]).netloc:
                    content = DETAIL.replace(
                        b'<h1 class="product_title">Alpha</h1>',
                        b'<h1>Store</h1><h4 class="wp-block-post-title">Alpha</h4>',
                    )
                else:
                    content = DETAIL
            elif url.path == "/product/beta/":
                content = DETAIL.replace(b"<h1 ", b'<h2 class="page-title">Beta</h2><h1 hidden ')
            else:
                content = RESULTS if query else SHOP
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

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
        monkeypatch.setattr(n, "FRONTEND", sites.pop(5))
        monkeypatch.setattr(n, "SHOPS", sites)
        spec = {"goal": "Test fixture", "answers": ["https://shop1.test/product/alpha"]}
        monkeypatch.setattr(catalog31, "tasks", lambda _: {"demo": spec})
        yield root


@pytest.mark.browser
def test_search_click_grade_and_images(upstream, tmp_path):
    with n.Session(upstream, "demo", evidence=tmp_path) as session:
        assert session.goal == "Test fixture"
        assert not session.audit()["done"]
        for bad in (0, 5, True):
            with pytest.raises(ValueError):
                session.search(bad, "x")
        with pytest.raises(ValueError):
            session.search(1, "\n")
        result = session.search(1, "Fixture UT-20")
        answer = n.SHOPS[1] + "/product/alpha"
        assert result == [
            dict(title="Alpha", price="70.00", url=answer),
            dict(title="Beta", price="", url=n.SHOPS[1] + "/product/beta"),
        ]
        result[0]["url"] = n.SHOPS[2] + "/product/beta"
        with pytest.raises(ValueError):
            session.inspect(1, -1)
        assert session.inspect(1, 0) == dict(title="Alpha", price="65.00", url=answer)
        assert session.inspect(1, 1)["title"] == "Beta"
        assert session.audit()["score"] == pytest.approx(0.2)
        assert not session.audit()["success"]
        for shop in range(2, 5):
            session.search(shop, "direct")
            item = session.inspect(shop, 0)
            assert item["url"] == n.SHOPS[shop] + "/product/alpha"
            assert item["title"] == "Alpha"
        with pytest.raises(ValueError):
            session.submit([n.FRONTEND + "/"])
        report = session.submit([answer])
        assert report["success"] and report["searched_all"] and report["visited_count"] == 1
        assert report["score"] == pytest.approx(1.0)
        with pytest.raises(ValueError):
            session.search(1, "test")
        assert session.trace[-1]["action"] == "submit"
        for record in session.trace:
            digest = record["image"]
            png = (tmp_path / (digest + ".png")).read_bytes()
            assert hashlib.sha256(png).hexdigest() == digest


@pytest.mark.browser
def test_grading_requires_all_searches(upstream):
    with n.Session(upstream, "demo") as session:
        session.search(1, "Alpha")
        offer = session.inspect(1, 0)
        report = session.submit([offer["url"]])
        assert report["grader_success"] and not report["searched_all"]
        assert not report["success"]
