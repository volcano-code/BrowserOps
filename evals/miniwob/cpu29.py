"""Optional loopback-only resource adapter for a *dedicated* vision Ollama.

A busy mixed CPU/GPU host can spend most of its time trying to allocate the
vision encoder on the GPU. Apply the same CPU settings to both frozen strategies.
No retries, response synthesis, inference cache, disk writes or remote upstream.
"""

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

from evals.miniwob import vision28

OPTIONS = {"num_gpu": 0, "num_thread": 4}


def tune(request: dict) -> dict:
    if (
        request.get("model") != vision28.MODEL
        or request.get("stream") is not False
        or request.get("options") != {"temperature": 0, "num_ctx": 4096, "num_predict": 128}
    ):
        raise ValueError("unexpected model or generation settings")
    return {**request, "options": {**request["options"], **OPTIONS}}


class Server(ThreadingHTTPServer):
    upstream: str


class Adapter(BaseHTTPRequestHandler):
    server: Server
    timeout = 10

    def do_GET(self) -> None:
        if self.path not in ("/api/tags", "/api/version"):
            return self.send_error(404)
        self.forward("/api/tags" if self.path == "/api/tags" else "/api/version", None)

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 1 <= length <= 4_000_000:
                raise ValueError("bad length")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("bad body")
            if self.path == "/api/chat":
                data = tune(data)
            elif self.path != "/api/show" or data != {"model": vision28.MODEL}:
                return self.send_error(404)
        except (ValueError, TypeError):
            return self.send_error(400)
        self.forward("/api/chat" if self.path == "/api/chat" else "/api/show", data)

    def forward(self, route: str, data: dict | None) -> None:
        try:
            with httpx.Client(base_url=self.server.upstream, timeout=88, trust_env=False) as client:
                reply = client.get(route) if data is None else client.post(route, json=data)
        except httpx.HTTPError:
            return self.send_error(502)
        self.send_response(reply.status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply.content)))
        self.end_headers()
        self.wfile.write(reply.content)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", type=int, required=True)
    parser.add_argument("--upstream", type=int, required=True)
    args = parser.parse_args()
    if args.listen == args.upstream or not all(
        1024 <= i < 65536 for i in (args.listen, args.upstream)
    ):
        parser.error("Choose distinct local high ports")
    with Server(("127.0.0.1", args.listen), Adapter) as service:
        service.upstream = f"http://127.0.0.1:{args.upstream}"
        service.serve_forever()
