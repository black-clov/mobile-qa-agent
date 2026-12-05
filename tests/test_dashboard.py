"""Dashboard: projects, cases, suites, import, APK upload, and a full run through the queue (fake device + AI)."""
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import mqa.runner as runner  # noqa: E402
from mqa.dashboard.app import create_app  # noqa: E402
from mqa.dashboard.jobs import compose_goal  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    for k, v in {"LLM_PROVIDER": "anthropic", "LLM_API_KEY": "sk-test", "LLM_MODEL": "m", "DEVICE_MODE": "local"}.items():
        monkeypatch.setenv(k, v)
    app = create_app(data_dir=tmp_path / "data", env_file=str(tmp_path / "missing.env"))
    with TestClient(app) as c:
        c.app_db = app.state.db
        yield c


def wait_run(client, rid, timeout=20.0):
    """Real wall-clock wait (conftest turns time.sleep into a no-op)."""
    import threading
    deadline = time.monotonic() + timeout
    while True:
        run = client.app_db.one("SELECT * FROM runs WHERE id=?", (rid,))
        if run["status"] not in ("queued", "running") or time.monotonic() > deadline:
            return run
        threading.Event().wait(0.05)


def new_project(client, name="Demo", package=""):
    r = client.post("/projects", data={"name": name, "package": package}, follow_redirects=False)
    assert r.status_code == 303
    return int(r.headers["location"].rsplit("/", 1)[1])


def add_case(client, pid, title, steps="Open Settings and go back", **extra):
    data = {"title": title, "steps": steps, "priority": "high", "tags": "smoke, nav", "max_steps": 8, **extra}
    assert client.post(f"/projects/{pid}/cases", data=data, follow_redirects=False).status_code == 303
    return client.app_db.one("SELECT id FROM cases WHERE title=?", (title,))["id"]


def test_pages_and_case_crud(client):
    assert "Projects" in client.get("/").text
    pid = new_project(client, "Shop app", "com.shop")
    cid = add_case(client, pid, "Login works", expected="Home is shown", preconditions="Logged out", clear_data="1")
    case = client.app_db.one("SELECT * FROM cases WHERE id=?", (cid,))
    assert case["tags"] == "smoke, nav" and case["clear_data"] == 1
    goal = compose_goal(case)
    assert goal.startswith("Preconditions: Logged out") and "Expected result" in goal and "Home is shown" in goal

    page = client.get(f"/projects/{pid}?tab=cases").text
    assert "Login works" in page and "fresh start" in page
    edit = client.get(f"/cases/{cid}/edit").text
    assert "What the AI receives" in edit

    client.post(f"/cases/{cid}", data={"title": "Login works v2", "steps": "Do it", "priority": "low", "max_steps": 500})
    case = client.app_db.one("SELECT * FROM cases WHERE id=?", (cid,))
    assert case["title"] == "Login works v2" and case["max_steps"] == 200 and case["priority"] == "low"

    client.post(f"/cases/{cid}/duplicate")
    second = add_case(client, pid, "Checkout")
    client.post(f"/cases/{second}/move", data={"direction": "up"})
    order = [c["title"] for c in client.app_db.all("SELECT title FROM cases WHERE project_id=? ORDER BY position", (pid,))]
    assert order.index("Checkout") < order.index("Login works v2 (copy)")
    client.post(f"/cases/{cid}/delete")
    assert not client.app_db.one("SELECT id FROM cases WHERE id=?", (cid,))
    for tab in ("overview", "suites", "apks", "runs", "docs"):
        assert client.get(f"/projects/{pid}?tab={tab}").status_code == 200


def test_suite_order_and_import(client):
    pid = new_project(client)
    a, b, c = (add_case(client, pid, t) for t in ("A", "B", "C"))
    client.post(f"/projects/{pid}/suites", data={"name": "Reg", "case": [str(c), str(a)], f"order_{c}": "1",
                                                  f"order_{a}": "2", f"order_{b}": "3"})
    sid = client.app_db.one("SELECT id FROM suites WHERE name='Reg'")["id"]
    assert [x["title"] for x in client.app_db.suite_cases(sid)] == ["C", "A"]   # B not checked

    r = client.post(f"/projects/{pid}/import", data={"folder": str(ROOT / "suites" / "wirky-connect"), "make_suite": "1"})
    assert r.status_code == 200 and "Imported" in r.text
    imported = client.app_db.one("SELECT id FROM suites WHERE name LIKE 'Imported:%'")
    titles = [x["title"] for x in client.app_db.suite_cases(imported["id"])]
    assert titles[0] == "wirky-connect-00-setup-clean-state" and len(titles) == 16
    assert client.app_db.one("SELECT package FROM projects WHERE id=?", (pid,))["package"] == "com.wirkygroup.connect"


@pytest.mark.skipif(not (ROOT / "apps" / "wirky-connect.apk").exists(), reason="needs apps/wirky-connect.apk")
def test_apk_upload_reads_manifest(client):
    pid = new_project(client)
    with open(ROOT / "apps" / "wirky-connect.apk", "rb") as f:
        r = client.post(f"/projects/{pid}/apks", files={"file": ("wirky-connect-0.2.0.apk", f)}, data={"notes": "rc"})
    assert "Uploaded com.wirkygroup.connect 0.2.0" in r.text
    apk = client.app_db.one("SELECT * FROM apks WHERE project_id=?", (pid,))
    assert (apk["version_code"], apk["min_sdk"]) == ("11", "24") and Path(apk["path"]).exists()
    client.post(f"/apks/{apk['id']}/delete")
    assert not Path(apk["path"]).exists()


@pytest.mark.skipif(not (ROOT / "apps" / "wirky-connect.apk").exists(), reason="needs apps/wirky-connect.apk")
def test_project_from_apk(client):
    with open(ROOT / "apps" / "wirky-connect.apk", "rb") as f:
        r = client.post("/projects/from-apk", files={"file": ("app-release.apk", f)}, data={"name": ""})
    assert "Project created from com.wirkygroup.connect 0.2.0" in r.text
    p = client.app_db.one("SELECT * FROM projects")
    assert p["package"] == "com.wirkygroup.connect"
    assert client.app_db.one("SELECT COUNT(*) AS n FROM apks WHERE project_id=?", (p["id"],))["n"] == 1


def test_wrong_file_types_explained(client):
    pid = new_project(client)
    r = client.post(f"/projects/{pid}/apks", files={"file": ("app-release.aab", b"PK..")})
    assert "App Bundle" in r.text and "flutter build apk" in r.text
    r = client.post("/projects/from-apk", files={"file": ("notes.txt", b"hi")})
    assert "is not an .apk file" in r.text
    assert client.app_db.one("SELECT COUNT(*) AS n FROM projects")["n"] == 1   # nothing half-created
    assert client.get("/static/upload.js").status_code == 200
    assert client.get("/static/..%2Fapp.py").status_code == 404


def test_bad_apk_rejected(client):
    pid = new_project(client)
    r = client.post(f"/projects/{pid}/apks", files={"file": ("x.apk", b"not a zip")})
    assert "Not a valid APK" in r.text
    assert client.app_db.one("SELECT COUNT(*) AS n FROM apks")["n"] == 0


def test_run_through_queue_with_live_state(client, monkeypatch):
    from test_agent_e2e import BACK, DONE, TAP, FakeDevice, ScriptedProvider

    @contextmanager
    def fake_acquire(settings, max_minutes):
        yield FakeDevice(), None

    monkeypatch.setattr(runner, "acquire_device", fake_acquire)
    monkeypatch.setattr(runner, "make_provider", lambda s: ScriptedProvider([TAP, BACK, DONE, DONE]))
    pid = new_project(client)
    c1 = add_case(client, pid, "Open settings")
    c2 = add_case(client, pid, "Check home", steps="Check the home screen")
    client.post(f"/projects/{pid}/suites", data={"name": "Smoke", "case": [str(c1), str(c2)],
                                                  f"order_{c1}": "1", f"order_{c2}": "2"})
    sid = client.app_db.one("SELECT id FROM suites")["id"]
    r = client.post(f"/projects/{pid}/runs", data={"target": f"suite:{sid}", "device_mode": "local",
                                                   "max_minutes": 15, "use_replay": "1"}, follow_redirects=False)
    rid = int(r.headers["location"].strip("/").rsplit("/", 1)[1])
    run = wait_run(client, rid)
    assert run["status"] == "passed" and (run["passed"], run["total"]) == (2, 2), run["error"]
    items = client.app_db.all("SELECT * FROM run_items WHERE run_id=? ORDER BY position", (rid,))
    assert [i["status"] for i in items] == ["passed", "passed"] and items[0]["steps"] == 3

    st = client.get(f"/runs/{rid}/api/state").json()
    assert st["run"]["status"] == "finished" and st["totals"]["passed"] == 2
    report = st["tests"][0]["report"]
    assert report.startswith("/artifacts/") and client.get(report).status_code == 200
    step1 = st["tests"][0]["steps"][0]
    assert step1["target"] == 0 and step1["elements"].startswith("/artifacts/")
    assert client.get(step1["elements"]).text.startswith("[0]")
    html = client.get(f"/runs/{rid}/").text
    assert f"Run #{rid}" in html and "Cancel run" not in html
    assert "passed" in client.get(f"/projects/{pid}?tab=runs").text
    assert client.get(f"/runs/{rid}/api/frame.jpg").status_code in (200, 204)


def test_delete_run_and_emulator_label(client, monkeypatch, tmp_path):
    from mqa.dashboard.app import _emulator
    from test_agent_e2e import DONE, FakeDevice, ScriptedProvider

    @contextmanager
    def fake_acquire(settings, max_minutes):
        yield FakeDevice(), None

    monkeypatch.setattr(runner, "acquire_device", fake_acquire)
    monkeypatch.setattr(runner, "make_provider", lambda s: ScriptedProvider([DONE]))
    pid = new_project(client)
    cid = add_case(client, pid, "Quick")
    r = client.post(f"/projects/{pid}/runs", data={"target": f"case:{cid}", "device_mode": "local"},
                    follow_redirects=False)
    rid = int(r.headers["location"].strip("/").rsplit("/", 1)[1])
    wait_run(client, rid)
    run_dir = Path(client.app_db.one("SELECT run_dir FROM run_items WHERE run_id=?", (rid,))["run_dir"])
    assert run_dir.exists()
    page = client.get(f"/projects/{pid}?tab=runs").text
    assert "Emulator type" in page and "Local emulator" in page and f"/runs/{rid}/delete" in page

    r = client.post(f"/runs/{rid}/delete", follow_redirects=False)
    assert r.status_code == 303 and "deleted" in r.headers["location"]
    assert not client.app_db.one("SELECT id FROM runs WHERE id=?", (rid,))
    assert not client.app_db.all("SELECT * FROM run_items WHERE run_id=?", (rid,))
    assert not run_dir.exists()
    assert client.get(f"/runs/{rid}/").status_code == 404

    dev = '{"device": {"serial": "localhost:5555", "model": "Pixel 9", "android": "14"}}'
    assert _emulator({"device_mode": "genymotion", "state_json": dev}) == "Genymotion cloud · Pixel 9 · Android 14"
    assert _emulator({"device_mode": "local", "state_json": '{"device": {"serial": "R5CT"}}'}) == "USB phone · R5CT"
    assert _emulator({"device_mode": "local", "state_json": ""}) == "Local emulator"


def test_cancel_queued_run_and_missing_keys(client, monkeypatch):
    monkeypatch.delenv("LLM_API_KEY")
    pid = new_project(client)
    cid = add_case(client, pid, "X")
    r = client.post(f"/projects/{pid}/runs", data={"target": f"case:{cid}"}, follow_redirects=False)
    rid = int(r.headers["location"].strip("/").rsplit("/", 1)[1])
    run = wait_run(client, rid)
    assert run["status"] == "error" and "LLM_API_KEY" in run["error"]
    st = client.get(f"/runs/{rid}/api/state").json()
    assert st["run"]["status"] == "error"


def test_static_artifacts_safe(client, tmp_path):
    (tmp_path / "secret.txt").write_text("x")
    assert client.get("/artifacts/..%2Fsecret.txt").status_code == 404
