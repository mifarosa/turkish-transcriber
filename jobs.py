"""Transcription jobs: a queue on disk that runs one job at a time."""

import json
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from process_control import is_alive, set_suspended

ROOT = Path(__file__).resolve().parent
PYTHON = [sys.executable, "-X", "utf8", "-I"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
RESULTS = ("transkript.txt", "transkript.srt")

QUEUED, DOWNLOADING, RUNNING = "queued", "downloading", "running"
PAUSED, STOPPED, FAILED, DONE = "paused", "stopped", "failed", "done"


class JobError(Exception):
    """A failure with a message for the user."""


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def read_segments(folder):
    try:
        lines = (folder / "segments.jsonl").read_text(encoding="utf-8").split("\n")
    except FileNotFoundError:
        return []
    # The text after the last newline is a record that is still being written.
    return [json.loads(line) for line in lines[:-1] if line]


def is_apple_podcast(link):
    return urlparse(link).hostname == "podcasts.apple.com"


def probe_duration(path):
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, creationflags=NO_WINDOW,
    )
    try:
        return float(result.stdout)
    except ValueError:
        raise JobError("Dosyanın süresi okunamadı.") from None


class JobStore:
    def __init__(self, folder):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.changed = threading.Condition(threading.RLock())
        self.processes = {}
        self.jobs = {}
        for path in sorted(folder.glob("*/job.json")):
            job = read_json(path)
            if job:
                self.jobs[job["id"]] = job
                self._recover(job)

    def _recover(self, job):
        """Decide what happens to a job that was active when the server stopped."""
        if job["state"] not in (DOWNLOADING, RUNNING, PAUSED) or self._transcriber(job):
            return
        if all((self.path(job) / name).exists() for name in RESULTS):
            job["state"] = DONE
        else:
            job["state"] = STOPPED if job["state"] == PAUSED else QUEUED
        self._save(job)

    def path(self, job):
        return self.folder / job["id"]

    def _save(self, job):
        temporary = self.path(job) / "job.json.tmp"
        temporary.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.path(job) / "job.json")

    def _update(self, job, **values):
        with self.changed:
            job.update(values)
            self._save(job)
            self.changed.notify_all()

    # --- Called by the web server ---

    def new_folder(self):
        folder = self.folder / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        folder.mkdir()
        return folder

    def add(self, folder, title, source):
        job = {"id": folder.name, "title": title, "source": source, "state": QUEUED,
               "created": time.time(), "audio": None, "duration": None, "error": None}
        with self.changed:
            self.jobs[job["id"]] = job
            self._update(job)
        return job

    def add_link(self, link):
        parts = urlparse(link)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise JobError("Geçerli bir link gir (http:// ya da https:// ile başlamalı).")
        return self.add(self.new_folder(), link, {"link": link})

    def act(self, job_id, action):
        with self.changed:
            job = self.jobs[job_id]
            state = job["state"]
            if action == "pause" and state == RUNNING:
                self._suspend(job, True)
            elif action == "resume" and state == PAUSED:
                self._suspend(job, False)
            elif action == "stop" and state in (QUEUED, DOWNLOADING, RUNNING, PAUSED):
                self._update(job, state=STOPPED)
                self._kill(job)
            elif action == "retry" and state in (STOPPED, FAILED):
                self._update(job, state=QUEUED, error=None)
            else:
                raise JobError("Bu işlem şu anda yapılamıyor.")

    def _suspend(self, job, suspended):
        status = self._transcriber(job)
        if not status:
            raise JobError("Model yükleniyor, birkaç saniye sonra tekrar dene.")
        if not set_suspended(status["pid"], status["started"], suspended):
            raise JobError("Çeviri duraklatılamadı ya da sürdürülemedi.")
        self._update(job, state=PAUSED if suspended else RUNNING)

    # --- Processes ---

    def _transcriber(self, job):
        """Return the pid and start time of the live transcriber, or None."""
        status = read_json(self.path(job) / "status.json")
        return status if status and is_alive(status["pid"], status["started"]) else None

    def _kill(self, job):
        process, status = self.processes.get(job["id"]), self._transcriber(job)
        pids = [process.pid] if process and process.poll() is None else []
        if status:
            pids.append(status["pid"])
        for pid in pids:
            # /T also ends the real interpreter behind the virtual environment launcher.
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, creationflags=NO_WINDOW)

    def _run(self, job, command):
        """Run a command for a job; return (exit code, output lines)."""
        log = self.path(job) / "log.txt"
        with open(log, "w", encoding="utf-8") as output:
            with self.changed:
                if job["state"] == STOPPED:
                    return None, []
                process = subprocess.Popen(
                    command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=output,
                    stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
                self.processes[job["id"]] = process
            code = process.wait()
        del self.processes[job["id"]]
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        return code, [line for line in lines if line.strip()]

    # --- Worker ---

    def work(self):
        for job in [j for j in self.jobs.values() if j["state"] in (RUNNING, PAUSED)]:
            # Left running by a previous server.
            while self._transcriber(job):
                time.sleep(1)
            self._finish(job, None, [])
        while True:
            with self.changed:
                while not (queue := [j for j in self.jobs.values() if j["state"] == QUEUED]):
                    self.changed.wait()
                job = min(queue, key=lambda j: j["created"])
                self._update(job, state=RUNNING if job["audio"] else DOWNLOADING)
            try:
                self._process(job)
            except JobError as error:
                self._fail(job, str(error))
            except Exception as error:  # One broken job must not stop the queue.
                self._fail(job, f"Beklenmeyen hata: {error}")

    def _fail(self, job, message):
        with self.changed:
            if job["state"] != STOPPED:
                self._update(job, state=FAILED, error=message)

    def _process(self, job):
        folder = self.path(job)
        if not job["audio"]:
            self._fetch(job)
        with self.changed:
            if job["state"] == STOPPED:
                return
            self._update(job, state=RUNNING)
        (folder / "status.json").unlink(missing_ok=True)
        code, lines = self._run(job, [
            *PYTHON, str(ROOT / "transcribe.py"), str(folder / job["audio"]),
            "--out", str(folder), "--resume"])
        self._finish(job, code, lines)

    def _finish(self, job, code, lines):
        with self.changed:
            if job["state"] == STOPPED:
                return
            complete = all((self.path(job) / name).exists() for name in RESULTS)
            if complete and code in (0, None):
                self._update(job, state=DONE)
            else:
                detail = lines[-1] if lines else "işlem beklenmedik şekilde kapandı"
                self._fail(job, f"Çeviri tamamlanamadı: {detail}")

    def _fetch(self, job):
        """Get the media of a job and keep only its 16 kHz mono audio."""
        folder = self.path(job)
        download = folder / "download"
        if "link" in job["source"]:
            shutil.rmtree(download, ignore_errors=True)
            download.mkdir()
            title = self._download(job, job["source"]["link"], download)
            if title is None:
                return
            self._update(job, title=title)
        files = [f for f in download.iterdir() if f.suffix != ".part"]
        if not files:
            raise JobError("İndirilen dosya bulunamadı.")

        temporary = folder / "audio.tmp.flac"
        code, lines = self._run(job, [
            "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(files[0]),
            "-map", "0:a:0", "-ac", "1", "-ar", "16000", str(temporary)])
        if code is None or job["state"] == STOPPED:
            return
        if code:
            raise JobError("Dosyada ses bulunamadı ya da dosya açılamadı.")
        temporary.replace(folder / "audio.flac")
        self._update(job, audio="audio.flac", duration=probe_duration(folder / "audio.flac"))
        # Only our own copy is removed, never the file the user picked.
        shutil.rmtree(download, ignore_errors=True)

    def _download(self, job, link, target):
        """Download a link and return its title, or None if the job was stopped."""
        if is_apple_podcast(link):
            command = [*PYTHON, str(ROOT / "fetch_episode.py"), "--out", str(target), "--", link]
            marker = "Episode: "
        else:
            marker = "TITLE:"
            command = [
                *PYTHON, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--no-progress",
                "--js-runtimes", "node", "--match-filters", "!is_live",
                "-f", "bestaudio/best", "--no-simulate", "--print", f"{marker}%(title)s",
                "-o", str(target / "media.%(ext)s"), "--", link]
        code, lines = self._run(job, command)
        if code is None or job["state"] == STOPPED:
            return None
        if code:
            errors = [line for line in lines if line.startswith("ERROR")] or lines[-1:]
            raise JobError(f"Link indirilemedi: {errors[-1] if errors else 'bilinmeyen hata'}")
        titles = [line[len(marker):].strip() for line in lines if line.startswith(marker)]
        return titles[0] if titles and titles[0] else link

    # --- Views for the page ---

    def summary(self, job):
        view = {key: job[key] for key in ("id", "title", "state", "created", "duration", "error")}
        view["link"] = job["source"].get("link")
        return view

    def list(self):
        with self.changed:
            jobs = sorted(self.jobs.values(), key=lambda j: j["created"], reverse=True)
            return [self.summary(job) for job in jobs]

    def detail(self, job_id, offset):
        with self.changed:
            view = self.summary(self.jobs[job_id])
        segments = read_segments(self.folder / job_id)
        view["position"] = segments[-1]["end"] if segments else 0
        view["total"] = len(segments)
        view["segments"] = segments[offset:]
        return view


def safe_title(name):
    return re.sub(r"\s+", " ", Path(name).stem).strip()[:200] or "Adsız dosya"
