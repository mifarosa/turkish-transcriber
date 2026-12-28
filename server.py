"""Local web page that follows a running transcription and can pause it."""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from process_control import is_alive, set_suspended

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "output"
DOWNLOADS = ("transkript.txt", "transkript.srt")
# With no new segment for this long, the page warns that the job may have stopped.
STALL_SECONDS = 300
PAUSE_LOCK = threading.Lock()


def read_segments():
    try:
        lines = (OUTPUT / "segments.jsonl").read_text(encoding="utf-8").split("\n")
    except FileNotFoundError:
        return []
    # The text after the last newline is a record that is still being written.
    return [json.loads(line) for line in lines[:-1] if line]


def read_json(name):
    try:
        return json.loads((OUTPUT / name).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def read_pause(job):
    """Pause bookkeeping, kept on disk so that it survives a server restart."""
    pause = read_json("pause.json")
    if pause and pause["started"] == job["started"]:
        return pause
    return {"started": job["started"], "since": None, "resumed": 0, "total": 0}


def set_paused(paused):
    with PAUSE_LOCK:
        job = read_json("status.json")
        if not job:
            return False
        pause = read_pause(job)
        # Windows counts suspensions, so never suspend the same job twice.
        if (pause["since"] is not None) == paused:
            return True
        if not set_suspended(job["pid"], job["started"], paused):
            return False
        now = time.time()
        if paused:
            pause["since"] = now
        else:
            pause["total"] += now - pause["since"]
            pause["since"], pause["resumed"] = None, now
        (OUTPUT / "pause.json").write_text(json.dumps(pause), encoding="utf-8")
        return True


def build_status(offset):
    job = read_json("status.json")
    if not job:
        return {"state": "idle", "segments": [], "total": 0}

    segments = read_segments()
    log, result = OUTPUT / "segments.jsonl", OUTPUT / "transkript.srt"
    updated = log.stat().st_mtime if log.exists() else job["started"]
    pause = read_pause(job)
    now = time.time()
    if result.exists() and result.stat().st_mtime >= max(updated, job["started"]):
        state = "done"
    elif not is_alive(job["pid"], job["started"]):
        state = "stopped"
    elif pause["since"] is not None:
        state = "paused"
    elif now - max(updated, job["started"], pause["resumed"]) > STALL_SECONDS:
        state = "stalled"
    else:
        state = "running"
    end = {"running": now, "stalled": now, "paused": pause["since"]}.get(state, updated)
    return {
        "state": state,
        "title": job["title"],
        "started": job["started"],
        "duration": job["duration"],
        "position": segments[-1]["end"] if segments else 0,
        "elapsed": end - job["started"] - pause["total"],
        "total": len(segments),
        "segments": segments[offset:],
    }


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, content_type, filename=None):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlparse(self.path)
        name = url.path.lstrip("/")
        if name == "":
            self.reply((ROOT / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif name == "api/status":
            value = parse_qs(url.query).get("from", ["0"])[0]
            status = build_status(int(value) if value.isdecimal() else 0)
            self.reply(json.dumps(status).encode(), "application/json")
        elif name in DOWNLOADS and (OUTPUT / name).is_file():
            self.reply((OUTPUT / name).read_bytes(), "text/plain; charset=utf-8", name)
        else:
            self.send_error(404)

    def do_POST(self):
        # Other websites cannot send this header to us without our consent.
        if self.headers.get("X-Transcript-Page") != "1":
            self.send_error(403)
        elif self.path in ("/api/pause", "/api/resume"):
            done = set_paused(self.path == "/api/pause")
            self.reply(json.dumps({"ok": done}).encode(), "application/json")
        else:
            self.send_error(404)

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    port = parser.parse_args().port
    print(f"http://localhost:{port}", flush=True)
    # Bound to this computer only; not reachable from the network.
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
