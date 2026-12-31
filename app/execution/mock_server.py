"""A mock server generated from the approved OpenAPI contract, so frontend work starts before the backend (BR-06).

The responses are computed now from the contract's examples and schemas; the server itself is a small
standard-library script written into the frontend task's worktree under mock/.
"""
import json

from app.deliverables.generators import _example

METHODS = ("get", "post", "put", "patch", "delete")

SERVER = '''"""Mock API generated from the approved OpenAPI contract. Run: python mock/server.py [port]"""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROUTES = json.loads((Path(__file__).parent / "routes.json").read_text())
PATTERNS = [(method, re.compile("^" + re.sub(r"\\\\{[^/]+\\\\}", "[^/]+", re.escape(path)) + "$"), route)
            for key, route in ROUTES.items() for method, path in [key.split(" ", 1)]]


class Mock(BaseHTTPRequestHandler):
    def _handle(self):
        path = self.path.split("?", 1)[0]
        for method, pattern, route in PATTERNS:
            if method == self.command and pattern.match(path):
                body = json.dumps(route["body"]).encode()
                self.send_response(route["status"])
                self.send_header("Content-Type", "application/json")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
                return
        self.send_response(404)
        self.end_headers()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _handle


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 4010), Mock).serve_forever()
'''


def routes(spec: dict) -> dict:
    out = {}
    for path, item in (spec.get("paths") or {}).items():
        for method in METHODS:
            operation = (item or {}).get(method)
            if not operation:
                continue
            responses = operation.get("responses") or {}
            code = next((c for c in sorted(responses) if str(c).startswith("2")), "200")
            content = (responses.get(code) or {}).get("content") or {}
            media = content.get("application/json") or next(iter(content.values()), {})
            body = media.get("example") if "example" in media else _example(media.get("schema") or {}, spec)
            out[f"{method.upper()} {path}"] = {"status": int(code) if str(code).isdigit() else 200, "body": body}
    return out


def files(spec: dict) -> dict[str, str]:
    return {"mock/openapi.json": json.dumps(spec, indent=2, ensure_ascii=False),
            "mock/routes.json": json.dumps(routes(spec), indent=2, ensure_ascii=False),
            "mock/server.py": SERVER}
