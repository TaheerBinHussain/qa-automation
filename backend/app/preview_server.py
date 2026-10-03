"""Sandbox preview server for uploaded website code (static sites and front-end build output).

Each uploaded site is served from the root of its own port, so absolute asset paths (/assets/app.js)
work exactly as they do when deployed. The server only serves files: it never executes uploaded code.
It watches the sites directory and starts/stops listeners as sites are added or removed.

Run: python -m app.preview_server
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SITES_DIR = Path(os.environ.get("PREVIEW_SITES_DIR", "/srv/sites"))
logging.basicConfig(level=logging.INFO, format="%(asctime)s preview %(message)s")
log = logging.getLogger("preview")


class SiteHandler(SimpleHTTPRequestHandler):
    spa = False
    server_version = "QAPreview/1.0"
    sys_version = ""

    def __init__(self, *args, directory: str, spa: bool, **kwargs):
        self.spa = spa
        super().__init__(*args, directory=directory, **kwargs)

    def list_directory(self, path):  # never expose directory listings
        self.send_error(404, "Not found")
        return None

    def send_head(self):
        path = self.translate_path(self.path)
        rel = self.path.split("?", 1)[0].split("#", 1)[0]
        if any(part.startswith(".") for part in rel.split("/") if part):
            self.send_error(404, "Not found")
            return None
        if not os.path.exists(path) and self.spa and "." not in rel.rsplit("/", 1)[-1]:
            # Single-page apps route client-side: unknown paths get index.html.
            self.path = "/index.html"
        return super().send_head()

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        super().end_headers()

    def log_message(self, fmt, *args):  # quiet, but keep errors
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            log.info("%s %s", self.address_string(), fmt % args)


class Manager:
    def __init__(self) -> None:
        self.running: dict[str, tuple[int, ThreadingHTTPServer]] = {}

    def sync(self) -> None:
        wanted: dict[str, dict] = {}
        if SITES_DIR.exists():
            for meta in SITES_DIR.glob("*/site.json"):
                try:
                    wanted[meta.parent.name] = json.loads(meta.read_text())
                except (OSError, json.JSONDecodeError):
                    continue
        for site_id in list(self.running):
            if site_id not in wanted:
                port, srv = self.running.pop(site_id)
                srv.shutdown()
                log.info("stopped site %s on :%s", site_id, port)
        for site_id, meta in wanted.items():
            if site_id in self.running:
                continue
            root = SITES_DIR / site_id / "files" / meta.get("root", "")
            if not root.is_dir():
                continue
            handler = partial(SiteHandler, directory=str(root), spa=bool(meta.get("spa")))
            try:
                srv = ThreadingHTTPServer(("0.0.0.0", int(meta["port"])), handler)
            except OSError as exc:
                log.warning("cannot bind site %s on :%s: %s", site_id, meta.get("port"), exc)
                continue
            srv.daemon_threads = True
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.running[site_id] = (int(meta["port"]), srv)
            log.info("serving site %s (%s) on :%s spa=%s", site_id, meta.get("name", ""), meta["port"], meta.get("spa"))


def main() -> None:
    SITES_DIR.mkdir(parents=True, exist_ok=True)
    mgr = Manager()
    log.info("watching %s", SITES_DIR)
    while True:
        mgr.sync()
        time.sleep(2)


if __name__ == "__main__":
    main()
