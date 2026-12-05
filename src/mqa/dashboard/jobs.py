"""Background run queue: turns dashboard test cases into mqa tests and runs them one at a time."""
from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Optional

import yaml

from .. import runner
from ..config import ConfigError, load_settings
from ..live import LiveMonitor
from ..models import load_test
from .db import DB

log = logging.getLogger("mqa.dashboard.jobs")


def compose_goal(case: dict) -> str:
    """The plain-English goal the agent receives, built from the test case fields."""
    parts = []
    if case.get("preconditions", "").strip():
        parts.append("Preconditions: " + case["preconditions"].strip())
    parts.append(case["steps"].strip())
    if case.get("expected", "").strip():
        parts.append("Expected result (verify all of it before replying done): " + case["expected"].strip())
    return "\n".join(parts) + "\n"


class RunManager:
    def __init__(self, db: DB, data_dir: Path, env_file: str = ".env"):
        self.db = db
        self.data_dir = data_dir
        self.env_file = env_file
        self.monitors: dict[int, LiveMonitor] = {}
        self.cancels: dict[int, threading.Event] = {}
        self._queue: "queue.Queue[int]" = queue.Queue()
        self._worker = threading.Thread(target=self._work, daemon=True, name="mqa-dashboard-runs")
        self._worker.start()

    # -- API used by the web app ---------------------------------------------------
    def submit(self, project_id: int, case_ids: list[int], *, label: str, suite_id: Optional[int] = None,
               case_id: Optional[int] = None, apk_id: Optional[int] = None, device_mode: str = "local",
               max_minutes: int = 15, use_replay: bool = True) -> int:
        if not case_ids:
            raise ValueError("Nothing to run: add test cases first.")
        run_id = self.db.insert("runs", project_id=project_id, suite_id=suite_id, case_id=case_id, apk_id=apk_id,
                                label=label, device_mode=device_mode, max_minutes=max_minutes,
                                use_replay=int(use_replay), status="queued", created_at=time.time(),
                                total=len(case_ids))
        for pos, cid in enumerate(case_ids, 1):
            case = self.db.one("SELECT title FROM cases WHERE id=?", (cid,))
            self.db.insert("run_items", run_id=run_id, position=pos, case_id=cid,
                           title=case["title"] if case else f"case {cid}", status="pending")
        self.cancels[run_id] = threading.Event()
        self._queue.put(run_id)
        return run_id

    def cancel(self, run_id: int) -> None:
        ev = self.cancels.get(run_id)
        if ev:
            ev.set()
        run = self.db.one("SELECT status FROM runs WHERE id=?", (run_id,))
        if run and run["status"] == "queued":
            self.db.update("runs", run_id, status="cancelled", finished_at=time.time())

    def is_busy(self) -> bool:
        return bool(self.db.one("SELECT id FROM runs WHERE status IN ('queued','running') LIMIT 1"))

    # -- worker ----------------------------------------------------------------------
    def _work(self) -> None:
        while True:
            run_id = self._queue.get()
            try:
                run = self.db.one("SELECT status FROM runs WHERE id=?", (run_id,))
                if run and run["status"] == "queued":
                    self._execute(run_id)
            except Exception as e:  # never kill the worker
                log.exception("run %s crashed", run_id)
                self.db.update("runs", run_id, status="error", error=f"{type(e).__name__}: {e}",
                               finished_at=time.time())

    def _write_tests(self, run: dict, project: dict, apk: Optional[dict]) -> list:
        items = self.db.all("SELECT * FROM run_items WHERE run_id=? ORDER BY position", (run["id"],))
        folder = self.data_dir / "projects" / str(project["id"]) / "tests"
        folder.mkdir(parents=True, exist_ok=True)
        package = (apk or {}).get("package") or project.get("package") or None
        tests = []
        for idx, item in enumerate(items):
            case = self.db.one("SELECT * FROM cases WHERE id=?", (item["case_id"],))
            if not case:
                raise ValueError(f"Test case {item['case_id']} ('{item['title']}') was deleted.")
            app = {"package": package} if package else {}
            if apk and idx == 0:
                app["apk"] = str(Path(apk["path"].replace("\\", "/")).resolve())  # install once, before the first test
            path = folder / f"case_{case['id']}.yaml"   # stable path: keeps this case's replay file
            path.write_text(yaml.safe_dump({"name": case["title"], "app": app, "steps": compose_goal(case),
                                            "max_steps": int(case["max_steps"] or 25),
                                            "clear_data": bool(case["clear_data"])},
                                           sort_keys=False, allow_unicode=True), encoding="utf-8")
            tests.append(load_test(path))
        return tests

    def _execute(self, run_id: int) -> None:
        run = self.db.one("SELECT * FROM runs WHERE id=?", (run_id,))
        project = self.db.one("SELECT * FROM projects WHERE id=?", (run["project_id"],))
        apk = self.db.one("SELECT * FROM apks WHERE id=?", (run["apk_id"],)) if run["apk_id"] else None
        cancel = self.cancels.setdefault(run_id, threading.Event())
        monitor = LiveMonitor(runs_dir=runner.RUNS_DIR, report_prefix="/artifacts/")
        self.monitors[run_id] = monitor
        self.db.update("runs", run_id, status="running", started_at=time.time())
        results, error = [], ""
        try:
            settings = load_settings(self.env_file, require=("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL"))
            settings.device_mode = run["device_mode"]  # type: ignore[assignment]
            tests = self._write_tests(run, project, apk)  # after load_settings: ${VARS} come from .env
            results = runner.run_tests(tests, settings, max_minutes=int(run["max_minutes"]),
                                       use_replay=bool(run["use_replay"]), live=monitor, target=run["label"],
                                       cancel=cancel)
        except (ConfigError, ValueError) as e:
            error = str(e)
        except Exception as e:
            log.exception("run %s failed", run_id)
            error = f"{type(e).__name__}: {e}"
        finally:
            monitor.detach_device()
            if monitor.state["run"]["status"] != "finished":
                monitor.run_finished()

        for pos, r in enumerate(results, 1):
            self.db.exec("UPDATE run_items SET status=?, verdict=?, run_dir=?, steps=?, duration_s=?, cost_usd=? "
                         "WHERE run_id=? AND position=?",
                         (r.status, r.verdict, r.run_dir, len(r.steps), r.duration_s, r.cost_usd, run_id, pos))
        passed = sum(r.status == "passed" for r in results)
        failed = len(results) - passed
        if error:
            status = "error"
        elif cancel.is_set():
            status = "cancelled"
        else:
            status = "passed" if results and failed == 0 else "failed"
        self.db.update("runs", run_id, status=status, error=error, finished_at=time.time(), passed=passed,
                       failed=failed, cost_usd=round(sum(r.cost_usd for r in results), 6))
        snap = monitor.snapshot()
        if error:
            snap["run"]["error"] = error
        self.db.save_run_state(run_id, snap)
        frame = monitor.frame()
        if frame:
            out = self.data_dir / "runs" / str(run_id)
            out.mkdir(parents=True, exist_ok=True)
            (out / "last_frame.jpg").write_bytes(frame)
        self.monitors.pop(run_id, None)
