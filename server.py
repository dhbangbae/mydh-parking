"""
HTTP server for the MyDH Parking Dashboard (Cropped-Screenshot Mode).
Serves static web UI, cropped map PNGs, status JSON, and one-click LDPlayer collection trigger.
"""

from __future__ import annotations

import json
import mimetypes
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import analyzer

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
DATA_FILE = BASE_DIR / "data" / "parking_status.json"
COLLECTOR_STATUS_FILE = BASE_DIR / "data" / "collector_status.json"

_collector_lock = threading.Lock()
_collector_proc: subprocess.Popen | None = None


def _is_collector_running() -> bool:
    return _collector_proc is not None and _collector_proc.poll() is None


def start_collect_once() -> tuple[bool, str]:
    global _collector_proc
    with _collector_lock:
        if _is_collector_running():
            return False, "이미 수집이 진행 중입니다."
        _collector_proc = subprocess.Popen(
            [sys.executable, str(BASE_DIR / "collector.py"), "--once"],
            cwd=str(BASE_DIR),
        )
        return True, "LDPlayer 전체 구역 수집을 시작했습니다."


class ParkingHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path == "/api/status":
            if not DATA_FILE.exists():
                analyzer.analyze_all_zones()
            self._send_bytes(DATA_FILE.read_bytes(), "application/json; charset=utf-8")
            return

        if path == "/api/collector":
            if COLLECTOR_STATUS_FILE.exists():
                info = json.loads(COLLECTOR_STATUS_FILE.read_text(encoding="utf-8"))
            else:
                info = {"state": "idle", "message": "대기 중"}
            info["process_running"] = _is_collector_running()
            body = json.dumps(info, ensure_ascii=False).encode("utf-8")
            self._send_bytes(body, "application/json; charset=utf-8")
            return

        if path == "/" or path == "":
            self._serve_file(WEB_DIR / "index.html")
            return

        if path.startswith("/assets/") or path.startswith("/debug/"):
            rel = path.lstrip("/")
            target = (BASE_DIR / rel).resolve()
            if str(target).startswith(str(BASE_DIR)) and target.is_file():
                self._serve_file(target)
                return
            self.send_error(404, "Asset not found")
            return

        rel = path.lstrip("/")
        target = (WEB_DIR / rel).resolve()
        if str(target).startswith(str(WEB_DIR)) and target.is_file():
            self._serve_file(target)
            return

        self.send_error(404, "Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/reanalyze":
            payload = analyzer.analyze_all_zones()
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send_bytes(body, "application/json; charset=utf-8")
            return

        if parsed.path == "/api/collect-now":
            ok, msg = start_collect_once()
            body = json.dumps({"ok": ok, "message": msg}, ensure_ascii=False).encode("utf-8")
            self._send_bytes(body, "application/json; charset=utf-8", status=200 if ok else 409)
            return

        self.send_error(404, "Not found")

    def _serve_file(self, file_path: Path) -> None:
        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"
        self._send_bytes(file_path.read_bytes(), ctype)

    def _send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args) -> None:
        print(f"[HTTP] {self.address_string()} - {format % args}")


def run(host: str = "127.0.0.1", port: int = 8080) -> None:
    if not DATA_FILE.exists():
        analyzer.analyze_all_zones()
    server = ThreadingHTTPServer((host, port), ParkingHandler)
    print(f"MyDH Parking Dashboard running at http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nServer stopped.")


if __name__ == "__main__":
    run()
