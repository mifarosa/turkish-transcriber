"""Local web page to add, follow and pause transcriptions."""

import argparse
import json
import re
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from jobs import RESULTS, ROOT, JobError, JobStore, safe_title

CHUNK = 1 << 20
MAX_JSON = 64 * 1024


class Server(ThreadingHTTPServer):
    # On Windows, address reuse would let two servers run the same queue.
    allow_reuse_address = False


class Handler(BaseHTTPRequestHandler):
    store = None

    def reply(self, body, content_type="application/json", status=200, filename=None):
        if content_type == "application/json":
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition",
                             f"attachment; filename*=UTF-8''{quote(filename, safe='')}")
        self.end_headers()
        self.wfile.write(body)

    def fail(self, code, status=400):
        """Answer with an error code; index.html holds the texts."""
        self.close_connection = True
        self.reply({"error": {"code": code, "detail": ""}}, status=status)

    def is_local(self):
        """Refuse other host names, so that a website cannot pose as this page."""
        port = self.server.server_port
        return self.headers.get("Host") in (f"localhost:{port}", f"127.0.0.1:{port}")

    def do_GET(self):
        if not self.is_local():
            return self.fail("denied", 403)
        url = urlparse(self.path)
        parts = url.path.strip("/").split("/")
        if url.path == "/":
            self.reply((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif parts == ["api", "jobs"]:
            self.reply(self.store.list())
        elif len(parts) == 3 and parts[:2] == ["api", "jobs"] and parts[2] in self.store.jobs:
            offset = parse_qs(url.query).get("from", ["0"])[0]
            self.reply(self.store.detail(parts[2], int(offset) if offset.isdecimal() else 0))
        elif len(parts) == 3 and parts[0] == "files" and parts[1] in self.store.jobs \
                and parts[2] in RESULTS and (self.store.folder / parts[1] / parts[2]).is_file():
            title = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", self.store.jobs[parts[1]]["title"])
            self.reply((self.store.folder / parts[1] / parts[2]).read_bytes(),
                       "text/plain; charset=utf-8",
                       filename=title.strip()[:120] + Path(parts[2]).suffix)
        else:
            self.fail("not_found", 404)

    def do_POST(self):
        # Other websites cannot send this header to us without our consent.
        if not self.is_local() or self.headers.get("X-Transcript-Page") != "1":
            return self.fail("denied", 403)
        length = self.headers.get("Content-Length", "")
        if not length.isdecimal():
            return self.fail("bad_request", 411)
        url = urlparse(self.path)
        parts = url.path.strip("/").split("/")
        try:
            if parts == ["api", "jobs"]:
                if int(length) > MAX_JSON:
                    raise JobError("bad_request")
                body = json.loads(self.rfile.read(int(length)))
                job = self.store.add_link(str(body.get("link", "")).strip())
                self.reply(self.store.summary(job))
            elif parts == ["api", "upload"]:
                name = parse_qs(url.query).get("name", [""])[0]
                job = self.receive_file(name, int(length))
                self.reply(self.store.summary(job))
            elif len(parts) == 4 and parts[:2] == ["api", "jobs"] and parts[2] in self.store.jobs:
                self.store.act(parts[2], parts[3])
                self.reply({"ok": True})
            else:
                self.fail("not_found", 404)
        except JobError as error:
            self.fail(error.info["code"])
        except (ValueError, AttributeError):
            self.fail("bad_request")

    def receive_file(self, name, length):
        if not length:
            raise JobError("empty_file")
        if length > shutil.disk_usage(self.store.folder).free * 0.9:
            raise JobError("no_space")
        # Only a plain extension is taken from the client's file name.
        extension = re.search(r"\.[A-Za-z0-9]{1,8}$", name)
        folder = self.store.new_folder()
        try:
            (folder / "download").mkdir()
            target = folder / "download" / f"media{extension.group(0) if extension else ''}"
            with open(target, "wb") as out:
                while length:
                    chunk = self.rfile.read(min(CHUNK, length))
                    if not chunk:
                        raise JobError("upload_failed")
                    out.write(chunk)
                    length -= len(chunk)
        except (OSError, JobError):
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return self.store.add(folder, safe_title(name), {"file": name})

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--jobs", type=Path, default=ROOT / "jobs", help="folder for all jobs")
    args = parser.parse_args()
    # Bound to this computer only; not reachable from the network.
    server = Server(("127.0.0.1", args.port), Handler)
    Handler.store = JobStore(args.jobs.resolve())
    threading.Thread(target=Handler.store.work, daemon=True).start()
    print(f"http://localhost:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
