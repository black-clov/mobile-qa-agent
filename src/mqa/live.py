"""Live monitor: a small local web page that shows a test run as it happens.

`mqa run <tests> --live` starts it. The page shows the device screen (a fresh frame about once
a second, taken over ADB, so it works with a local emulator and Genymotion alike), the test list
with statuses, every step of the current test with the AI's reasoning, and cost/time totals.

Standard library only: ThreadingHTTPServer + JSON polling. Binds to 127.0.0.1 by default.
"""
from __future__ import annotations

import io
import json
import logging
import mimetypes
import threading
import time
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from PIL import Image

log = logging.getLogger("mqa.live")
PAGE = Path(__file__).with_name("live_page.html")


class LiveMonitor:
    def __init__(self, host: str = "127.0.0.1", port: int = 8765, frame_interval: float = 1.0,
                 runs_dir: Path = Path("runs"), report_prefix: str = "/runs/"):
        self.host, self.port = host, port
        self.report_prefix = report_prefix
        self.frame_interval = frame_interval
        self.runs_dir = runs_dir
        self._lock = threading.Lock()
        self._frame: Optional[bytes] = None
        self._frame_ts = 0.0
        self._device: Any = None
        self._stop = threading.Event()
        self._grabber: Optional[threading.Thread] = None
        self._server: Optional[ThreadingHTTPServer] = None
        self.state: dict = {"run": {"status": "starting", "started": time.time(), "finished": None, "target": "",
                                    "model": ""},
                            "device": {}, "tests": [], "current": None}

    # -- server -------------------------------------------------------------
    @property
    def url(self) -> str:
        host = "localhost" if self.host in ("127.0.0.1", "0.0.0.0") else self.host
        return f"http://{host}:{self.port}/"

    def start(self) -> str:
        monitor = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # keep the console for test output
                pass

            def do_GET(self):  # noqa: N802
                path = urlparse(self.path).path
                if path == "/":
                    return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                if path == "/api/state":
                    return self._send(200, json.dumps(monitor.snapshot()).encode(), "application/json")
                if path == "/api/frame.jpg":
                    frame = monitor.frame()
                    return self._send(200, frame, "image/jpeg") if frame else self._send(204, b"", "text/plain")
                if path.startswith("/runs/"):
                    return self._static(unquote(path[len("/runs/"):]))
                return self._send(404, b"not found", "text/plain")

            def _static(self, rel: str):
                root = monitor.runs_dir.resolve()
                target = (root / rel).resolve()
                if root not in target.parents or not target.is_file():  # no path traversal
                    return self._send(404, b"not found", "text/plain")
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                return self._send(200, target.read_bytes(), ctype)

            def _send(self, code: int, body: bytes, ctype: str):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

        self._server = ThreadingHTTPServer((self.host, self.port), Handler)
        self.port = self._server.server_address[1]  # real port when 0 was requested
        threading.Thread(target=self._server.serve_forever, daemon=True, name="mqa-live-http").start()
        return self.url

    def stop(self) -> None:
        self.detach_device()
        if self._server:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    # -- device frames --------------------------------------------------------
    def attach_device(self, device: Any, info: dict) -> None:
        with self._lock:
            self._device = device
            self.state["device"] = {**info, "serial": getattr(device, "serial", ""), "attached": time.time()}
        self._stop.clear()
        self._grabber = threading.Thread(target=self._grab_frames, daemon=True, name="mqa-live-frames")
        self._grabber.start()

    def detach_device(self) -> None:
        """Stop taking frames. Call BEFORE a cloud device is shut down."""
        self._stop.set()
        if self._grabber:
            self._grabber.join(timeout=10)
            self._grabber = None
        with self._lock:
            self._device = None

    def _grab_frames(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            device = self._device
            if device is None:
                break
            try:
                self.set_frame(device.screenshot())
            except Exception as e:  # the device may be busy or restarting; the next frame will do
                log.debug("live frame failed: %s", e)
            self._stop.wait(max(0.2, self.frame_interval - (time.monotonic() - t0)))

    def set_frame(self, png: bytes) -> None:
        img = Image.open(io.BytesIO(png)).convert("RGB")
        img.thumbnail((540, 1200))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=70)
        with self._lock:
            self._frame, self._frame_ts = buf.getvalue(), time.time()
            self.state["device"]["frame_ts"] = self._frame_ts

    def frame(self) -> Optional[bytes]:
        with self._lock:
            return self._frame

    # -- run events (called by the runner) -----------------------------------
    def run_started(self, tests: list, target: str = "", model: str = "") -> None:
        with self._lock:
            self.state["run"].update(status="running", started=time.time(), target=target, model=model)
            self.state["tests"] = [{"i": i, "name": t.name, "status": "pending", "steps": [], "verdict": "",
                                    "duration_s": 0, "cost_usd": 0.0, "tokens": 0, "report": None}
                                   for i, t in enumerate(tests, 1)]

    def test_started(self, i: int) -> None:
        with self._lock:
            self.state["current"] = i
            t = self.state["tests"][i - 1]
            t.update(status="running", started=time.time(), steps=[])

    def step(self, record: Any) -> None:
        with self._lock:
            i = self.state["current"]
            if not i:
                return
            s = asdict(record) if hasattr(record, "__dataclass_fields__") else dict(record)
            t = self.state["tests"][i - 1]
            t["steps"].append({"n": s["n"], "mode": s["mode"], "type": s["action"].get("type", ""),
                               "description": s["description"], "reason": s["reason"],
                               "tokens": s["tokens"], "cost_usd": s["cost_usd"], "t": time.time(),
                               "elements": self._url(s.get("elements", "")), "target": s.get("target")})
            t["tokens"] += s["tokens"]
            t["cost_usd"] += s["cost_usd"]

    def _url(self, path: str) -> Optional[str]:
        """URL of a file inside runs_dir (served by this page), or None if it is elsewhere."""
        if not path:
            return None
        try:
            return self.report_prefix + Path(path).resolve().relative_to(self.runs_dir.resolve()).as_posix()
        except ValueError:
            return None

    def test_finished(self, i: int, result: Any) -> None:
        report = None
        if getattr(result, "run_dir", ""):
            try:
                rel = (Path(result.run_dir) / "report.html").resolve().relative_to(self.runs_dir.resolve())
                report = self.report_prefix + rel.as_posix()
            except ValueError:
                pass
        with self._lock:
            self.state["tests"][i - 1].update(
                status=result.status, verdict=result.verdict, duration_s=result.duration_s,
                cost_usd=result.cost_usd, tokens=result.total_tokens, report=report)

    def run_finished(self) -> None:
        with self._lock:
            self.state["run"].update(status="finished", finished=time.time())
            self.state["current"] = None

    def snapshot(self) -> dict:
        with self._lock:
            snap = json.loads(json.dumps(self.state))
        tests = snap["tests"]
        snap["totals"] = {
            "tests": len(tests),
            "passed": sum(t["status"] == "passed" for t in tests),
            "failed": sum(t["status"] in ("failed", "error") for t in tests),
            "steps": sum(len(t["steps"]) for t in tests),
            "cost_usd": round(sum(t["cost_usd"] for t in tests), 6),
            "tokens": sum(t["tokens"] for t in tests),
        }
        snap["now"] = time.time()
        return snap
