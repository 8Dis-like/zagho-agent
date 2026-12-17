"""Local-only entry points for interactive and scripted color guidance."""

from __future__ import annotations

import argparse
import hmac
import io
import json
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .color_import import _MAX_ARCHIVE
from .colors import ColorGuide
from .memory import current_month


def add_parser(commands) -> None:
    parser = commands.add_parser("colors", help="Learn your personal LPRM topic colors")
    actions = parser.add_subparsers(dest="action", required=True)
    guide = actions.add_parser("guide", help="Open a private, local color picker and guide")
    guide.add_argument("--no-browser", action="store_true", help="Only print the local URL")
    actions.add_parser("status", help="Count local choices and imported fills")
    for verb, help_text in [
        ("suggest", "Compare with similar titles and topics"),
        ("learn", "Record or correct your choice"),
        ("forget", "Remove your choice for this title and topic"),
    ]:
        action = actions.add_parser(verb, help=help_text)
        action.add_argument("title")
        action.add_argument("--topics", default="", help="Optional words describing your perspective")
        if verb == "learn":
            action.add_argument("color", help="Quoted hex color, e.g. '#3C6C90'")
    load = actions.add_parser("import", help="Refresh one month's examples from a full workbook")
    source = load.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", type=Path, help="Local Feishu XLSX export")
    source.add_argument("--feishu", action="store_true", help="Request a read-only Feishu export")
    load.add_argument("--month", help="YYYY-MM, defaults to the current local month")
    load.add_argument("--tab", help="Worksheet name for ambiguous or day-only tabs")


def run(agent, args: argparse.Namespace) -> int:
    guide = ColorGuide(agent)
    if args.action == "guide":
        with local_server(guide) as server:
            url = "http://127.0.0.1:%d/" % server.server_port
            print("Local color guide at %s (Ctrl-C to stop)" % url, flush=True)
            if not args.no_browser:
                webbrowser.open(url)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
        return 0
    if args.action == "import":
        result = guide.import_month(args.month or current_month(agent.timezone), args.file, args.tab)
    elif args.action == "status":
        result = guide.status()
    elif args.action == "suggest":
        result = guide.suggest(args.title, args.topics)
    elif args.action == "learn":
        result = guide.learn(args.title, args.topics, args.color)
    else:
        result = guide.forget(args.title, args.topics)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def local_server(guide: ColorGuide) -> ThreadingHTTPServer:
    """Serve a single local session, separate from the network-facing inbox."""
    token = secrets.token_hex(32)
    template = resources.files("habit_agent").joinpath("color_guide.html").read_text(encoding="utf-8")
    page = template.replace("__GUIDE_TOKEN__", token).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body):
            self.send_response(status)
            self.send_header("Content-Type", ("text/html" if body is page else "application/json") + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _local(self):
            host = "127.0.0.1:%d" % self.server.server_port
            return self.headers.get("Host") == host and self.headers.get("Origin") in (None, "http://" + host)

        def do_GET(self):
            if self.path != "/" or not self._local():
                self.send_error(404)
                return
            self._send(200, page)

        def do_POST(self):
            supplied = self.headers.get("X-Guide-Token", "")
            if not self._local() or not hmac.compare_digest(supplied.encode(), token.encode()):
                self._send(403, b'{"error":"Reload the local guide."}')
                return
            try:
                result = self._action()
            except (ValueError, RuntimeError) as error:
                self._send(400, json.dumps({"error": str(error)}).encode())
            except Exception:
                self._send(500, b'{"error":"Cannot complete this action. Check the workbook or local storage."}')
            else:
                self._send(200, json.dumps(result).encode())

        def _action(self):
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length", "0"))
            limit = _MAX_ARCHIVE if url.path == "/import" else 16_384
            if not 0 <= length <= limit:
                raise ValueError("Request exceeds the size limit")
            body = self.rfile.read(length)
            if len(body) != length:
                raise ValueError("Incomplete request")
            if url.path == "/import":
                params = parse_qs(url.query)
                if not body:
                    raise ValueError("Choose an XLSX workbook")
                return guide.import_month(params.get("month", [""])[0], io.BytesIO(body),
                                          params.get("tab", [None])[0])
            data = json.loads(body)
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            title, topics = data.get("title"), data.get("topics", "")
            if url.path == "/status":
                return guide.status()
            if url.path == "/feishu":
                return guide.import_month(data.get("month", ""), None, data.get("tab") or None)
            if url.path == "/learn":
                return guide.learn(title, topics, data.get("color"))
            if url.path == "/forget":
                return guide.forget(title, topics)
            if url.path == "/suggest":
                return guide.suggest(title, topics)
            raise ValueError("Unknown action")

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)
