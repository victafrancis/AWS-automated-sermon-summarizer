"""Serves the sermon podcast (feed.xml and audio/*.mp3 from D:\\Sermons) on 127.0.0.1:8791 only.

Tailscale Serve forwards https://<pc>.ts.net/sermons/... here (tailnet only, nothing open to the internet):
  tailscale serve --bg --set-path /sermons http://127.0.0.1:8791
Nothing else in D:\\Sermons (the log, episodes.json, tests) is served.
Started at sign-in by the scheduled task "Sermon feed server" (see README-local.md).
"""

import os
import re
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.environ.get("SERMON_DIR", r"D:\Sermons")
PORT = int(os.environ.get("SERMON_FEED_PORT", "8791"))
ALLOWED = re.compile(r"^/(feed\.xml|cover\.png|audio/[a-z0-9-]+\.mp3)$")


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".xml": "application/rss+xml", ".mp3": "audio/mpeg"}

    def _allowed(self) -> bool:
        path = self.path.split("?", 1)[0]
        if path.startswith("/sermons/"):  # in case the proxy keeps the prefix
            path = path[len("/sermons"):]
            self.path = path
        return bool(ALLOWED.match(path))

    def do_GET(self):
        if not self._allowed():
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self):
        if not self._allowed():
            self.send_error(404)
            return
        super().do_HEAD()

    def list_directory(self, path):
        self.send_error(404)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), partial(Handler, directory=ROOT)).serve_forever()
