"""Live monitor: state, HTTP endpoints, frames and runner wiring (no real device)."""
import json
import urllib.error
import urllib.request

import pytest
from conftest import make_png

import mqa.runner as runner
from mqa.config import Settings
from mqa.live import LiveMonitor
from mqa import models
from mqa.models import StepRecord, load_test


def get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, r.headers.get("Content-Type"), r.read()


@pytest.fixture
def monitor(tmp_path):
    m = LiveMonitor(port=0, runs_dir=tmp_path / "runs")
    m.start()
    yield m
    m.stop()


class Spec:
    def __init__(self, name):
        self.name = name


def test_state_flow_and_endpoints(monitor, tmp_path):
    status, ctype, body = get(monitor.url)
    assert status == 200 and "text/html" in ctype and b"mqa live" in body

    monitor.run_started([Spec("a"), Spec("b")], target="suites/x", model="m")
    monitor.test_started(1)
    monitor.step(StepRecord(n=1, mode="ai", action={"type": "tap"}, description="tap [3] Go", reason="open it",
                            tokens=100, cost_usd=0.001))
    run_dir = tmp_path / "runs" / "r1"
    run_dir.mkdir(parents=True)
    (run_dir / "report.html").write_text("<html>report</html>")
    monitor.test_finished(1, models.TestResult(name="a", status="passed", verdict="ok", run_dir=str(run_dir),
                                        input_tokens=90, output_tokens=10, cost_usd=0.001))

    _, _, body = get(monitor.url + "api/state")
    st = json.loads(body)
    assert st["run"]["status"] == "running" and st["current"] == 1
    a, b = st["tests"]
    assert a["status"] == "passed" and a["steps"][0]["reason"] == "open it" and a["report"] == "/runs/r1/report.html"
    assert b["status"] == "pending"
    assert st["totals"] == {"tests": 2, "passed": 1, "failed": 0, "steps": 1, "cost_usd": 0.001, "tokens": 100}

    assert get(monitor.url + "runs/r1/report.html")[2] == b"<html>report</html>"
    monitor.run_finished()
    assert json.loads(get(monitor.url + "api/state")[2])["run"]["status"] == "finished"


def test_static_files_cannot_escape_runs_dir(monitor, tmp_path):
    (tmp_path / "secret.txt").write_text("nope")
    with pytest.raises(urllib.error.HTTPError) as e:
        get(monitor.url + "runs/..%2Fsecret.txt")
    assert e.value.code == 404


def test_frames_from_device(monitor):
    assert get(monitor.url + "api/frame.jpg")[0] == 204  # no device yet

    class Dev:
        serial = "emu-1"

        def screenshot(self):
            return make_png(1080, 2400, (200, 30, 30))

    monitor.frame_interval = 0.2
    monitor.attach_device(Dev(), {"provider": "Local device (ADB)"})
    import time
    for _ in range(50):
        if monitor.frame():
            break
        time.sleep(0.05)
    monitor.detach_device()
    status, ctype, body = get(monitor.url + "api/frame.jpg")
    assert status == 200 and ctype == "image/jpeg" and body[:2] == b"\xff\xd8"
    st = json.loads(get(monitor.url + "api/state")[2])
    assert st["device"]["serial"] == "emu-1" and st["device"]["frame_ts"]


def test_runner_reports_to_live_monitor(tmp_path, monkeypatch):
    from contextlib import contextmanager

    from test_agent_e2e import DONE, TAP, BACK, FakeDevice, ScriptedProvider

    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    p = tmp_path / "t.yaml"
    p.write_text("name: t\nsteps: Open Settings and go back\nmax_steps: 5\n")

    @contextmanager
    def fake_acquire(settings, max_minutes):
        yield FakeDevice(), None

    monkeypatch.setattr(runner, "acquire_device", fake_acquire)
    monkeypatch.setattr(runner, "make_provider", lambda s: ScriptedProvider([TAP, BACK, DONE]))
    events = []

    class Recorder(LiveMonitor):
        def attach_device(self, device, info): events.append(("attach", info["provider"]))
        def detach_device(self): events.append(("detach",))

    live = Recorder(port=0, runs_dir=tmp_path / "runs")
    results = runner.run_tests([load_test(p)], Settings(llm_model="m"), live=live, target="t.yaml")
    st = live.snapshot()
    assert results[0].status == "passed" and st["run"]["status"] == "finished"
    assert [s["type"] for s in st["tests"][0]["steps"]] == ["tap", "back", "done"]
    assert events == [("attach", "Local device (ADB)"), ("detach",)]
