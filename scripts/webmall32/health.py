"""Verify local WebMall stores & official form. No model calls or customer actions."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

if TYPE_CHECKING or __package__:
    from . import local
else:
    import local


class LocalRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if f"{target.scheme}://{target.netloc}" != f"http://{req.host}":
            raise ValueError("redirect outside shop")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def read(url):
    with build_opener(ProxyHandler({}), LocalRedirect()).open(url, timeout=45) as result:
        if result.status != 200:
            raise ValueError(f"unexpected status {result.status}")
        return result.read()


def wp(i, *args):
    return local.docker(
        "exec",
        local.name(f"wp{i}"),
        "wp",
        "--path=/opt/bitnami/wordpress",
        "--skip-themes",
        "--skip-plugins",
        *args,
        quiet=True,
    )


def info(i):
    body = read(local.origin(i) + "/")
    if b"wp-content/" not in body or b"woocommerce" not in body.lower():
        raise ValueError(f"WordPress/WooCommerce missing at shop {i}")
    wp(i, "core", "is-installed")
    theme = wp(i, "option", "get", "stylesheet")
    rows = wp(i, "post", "list", "--post_type=product", "--post_status=publish", "--format=count")
    if not rows.isdigit() or int(rows) < 1:
        raise ValueError("no published products")
    index = f"shop{i}_-localhost{18080 + i}-post-1"
    stats = local.elastic(index + "/_count")
    if stats["_shards"]["failed"] or stats["count"] < 1:
        raise ValueError(f"invalid search index at shop {i}")
    return dict(
        shop=i,
        index=index,
        indexed_documents=stats["count"],
        url=local.origin(i),
        wordpress=wp(i, "core", "version"),
        theme=theme,
        published=int(rows),
        woocommerce=wp(i, "option", "get", "woocommerce_version"),
        bytes=len(body),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shops", type=int, choices=local.SHOPS, nargs="*", default=local.SHOPS)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    form = hashlib.sha256(read("http://localhost:18085/")).hexdigest()
    if form != local.FORM_SHA:
        raise ValueError("incorrect upstream form")

    cluster = local.elastic("_cluster/health")
    if cluster["status"] not in {"green", "yellow"}:
        raise ValueError("Elasticsearch unhealthy")
    snapshot = dict(
        revision=local.REVISION,
        submission_sha256=form,
        elasticsearch=local.elastic("")["version"]["number"],
        cluster=cluster["status"],
        stores=[info(i) for i in args.shops],
    )
    data = json.dumps(snapshot, indent=2, ensure_ascii=False)
    if args.output:
        with args.output.open("x") as output:
            print(data, file=output)
    print(data)


if __name__ == "__main__":
    main()
