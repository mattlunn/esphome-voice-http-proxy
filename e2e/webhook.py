"""A pretend app: records the events the proxy sends, and answers commands."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class WebhookApp:
    def __init__(self, port: int, token: str) -> None:
        self.events: list[dict[str, Any]] = []
        self.reply: dict[str, Any] = {}
        app = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))

                if self.headers["Authorization"] != f"Bearer {token}":
                    self.send_error(401)
                    return

                event = json.loads(body)
                app.events.append(event)
                reply = json.dumps(app.reply if event["event"] == "command" else {}).encode()

                self.send_response(200)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("0.0.0.0", port), Handler)

    def start(self) -> None:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def named(self, event: str) -> list[dict[str, Any]]:
        return [each for each in self.events if each["event"] == event]
