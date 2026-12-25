"""Optional pre-submit model review. Kept separate from the frozen primary policies."""

from __future__ import annotations

from evals.miniwob import research31, rolemodel34


def review(goal: str, opened: list[dict], urls: list[str], ask, *, step: int, seed: int):
    """Run a single role check on already visited proposals.

    Use the same inference client as the caller so its call limit still applies.
    An invalid judgment interrupts submission. The caller can review the returned
    removal list before dispatching anything. The lexical control never decides.
    """
    by_url = {item["url"]: item["title"] for item in opened}
    if len(set(urls)) != len(urls) or not set(urls) <= by_url.keys():
        raise ValueError("proposals must be unique visited offers")
    if not urls:
        return [], []
    keys = rolemodel34.blinded(urls, seed)
    req = rolemodel34.request(research31.brief(goal), {k: by_url[url] for k, url in keys.items()})
    result = ask(req, "role", step, "")
    if (
        not isinstance(result, dict)
        or set(result) != set(keys)
        or not all(type(v) is bool for v in result.values())
    ):
        raise ValueError("ambiguous role judgment")
    selected = {url for k, url in keys.items() if result[k]}
    return [url for url in urls if url in selected], [url for url in urls if url not in selected]
