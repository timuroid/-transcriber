"""Loopback-only recorder UI and background local transcription worker."""

from __future__ import annotations

import json
import secrets
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from meeting_services import UnsupportedMeetingUrl, get_adapter
from pipeline import transcribe_file


ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "project_files" / "jobs"
TOKEN = secrets.token_urlsafe(24)
JOBS: dict[str, dict] = {}
LOCK = threading.Lock()
MAX_CHUNK = 24 * 1024 * 1024


def run_job(job_id: str) -> None:
    with LOCK:
        job = JOBS[job_id]
        job["status"] = "processing"
    try:
        result = transcribe_file(STORE / job_id / "recording.webm", STORE / job_id, job["model"], job["speakers"])
        with LOCK:
            job["status"] = "done"
            job["result"] = result
    except Exception as exc:
        with LOCK:
            job["status"] = "error"
            job["error"] = str(exc)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, value: dict) -> None:
        self._send(status, json.dumps(value, ensure_ascii=False).encode())

    def _authorized(self) -> bool:
        return secrets.compare_digest(self.headers.get("X-Local-Token", ""), TOKEN)

    def _read(self, limit: int = MAX_CHUNK) -> bytes | None:
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if size < 1 or size > limit:
            return None
        return self.rfile.read(size)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            html = (Path(__file__).with_name("index.html")).read_text(encoding="utf-8")
            self._send(200, html.replace("__TOKEN__", TOKEN).encode(), "text/html; charset=utf-8")
            return
        if path == "/app.js":
            self._send(200, Path(__file__).with_name("app.js").read_bytes(), "text/javascript; charset=utf-8")
            return
        if path == "/style.css":
            self._send(200, Path(__file__).with_name("style.css").read_bytes(), "text/css; charset=utf-8")
            return
        if path.startswith("/api/jobs/") and self._authorized():
            job_id = path.rsplit("/", 1)[-1]
            with LOCK:
                job = JOBS.get(job_id)
                response = dict(job) if job else None
            self._json(200, response) if response else self._json(404, {"error": "Запись не найдена"})
            return
        self._json(404, {"error": "Не найдено"})

    def do_POST(self) -> None:
        if not self._authorized():
            self._json(403, {"error": "Доступ запрещён"})
            return
        path = urlparse(self.path).path
        if path == "/api/jobs":
            raw = self._read(4096)
            if raw is None:
                self._json(400, {"error": "Неверный запрос"})
                return
            try:
                data = json.loads(raw)
                url = str(data.get("url", ""))
                speakers = data.get("speakers") or None
                speakers = int(speakers) if speakers is not None else None
                if speakers is not None and not 1 <= speakers <= 20:
                    raise ValueError
            except (ValueError, TypeError, json.JSONDecodeError):
                self._json(400, {"error": "Укажите ссылку на встречу и число говорящих от 1 до 20"})
                return
            try:
                adapter = get_adapter(url)
            except UnsupportedMeetingUrl as exc:
                self._json(400, {"error": str(exc)})
                return
            job_id = str(uuid.uuid4())
            (STORE / job_id).mkdir(parents=True, exist_ok=False)
            with LOCK:
                JOBS[job_id] = {"id": job_id, "url": url, "service": adapter.id, "status": "recording", "next_seq": 0, "speakers": speakers, "model": "small"}
            self._json(201, {"id": job_id})
            return
        parts = path.strip("/").split("/")
        if len(parts) != 4 or parts[:2] != ["api", "jobs"]:
            self._json(404, {"error": "Не найдено"})
            return
        job_id, action = parts[2:]
        with LOCK:
            job = JOBS.get(job_id)
            if job is None or job["status"] != "recording":
                self._json(409, {"error": "Запись не активна"})
                return
            if action == "chunks":
                seq_text = self.headers.get("X-Chunk-Seq", "")
                if seq_text != str(job["next_seq"]):
                    self._json(409, {"error": "Неверный номер части"})
                    return
                chunk = self._read()
                if chunk is None:
                    self._json(400, {"error": "Пустая или слишком большая часть"})
                    return
                with (STORE / job_id / "recording.webm").open("ab") as output:
                    output.write(chunk)
                job["next_seq"] += 1
                self._json(200, {"next_seq": job["next_seq"]})
                return
            if action == "finish":
                if not job["next_seq"]:
                    self._json(400, {"error": "Звук не записан"})
                    return
                job["status"] = "queued"
        if action == "finish":
            threading.Thread(target=run_job, args=(job_id,), daemon=True).start()
            self._json(202, {"status": "queued"})
        else:
            self._json(404, {"error": "Не найдено"})


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Локальная запись вкладки встречи")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    STORE.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Откройте {url} в Chrome или Chromium", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
