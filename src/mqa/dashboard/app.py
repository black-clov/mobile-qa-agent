"""mqa dashboard: manage projects, APKs, test cases and suites, run them and watch them live.

Local, single-user web app (FastAPI + Jinja2 + SQLite). Start it with `mqa dashboard`.
"""
from __future__ import annotations

import json
import mimetypes
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import yaml
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from .. import runner
from ..apkinfo import ApkError, read_apk
from ..live import PAGE as LIVE_PAGE
from .db import DB
from .jobs import RunManager, compose_goal

HERE = Path(__file__).parent
PRIORITIES = ("high", "medium", "low")
TABS = ("overview", "cases", "suites", "apks", "runs", "docs")


def _ago(ts: Optional[float]) -> str:
    if not ts:
        return "-"
    s = time.time() - ts
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return datetime.fromtimestamp(ts).strftime("%d %b %Y")


def _size(n: int) -> str:
    return f"{n / 1e6:.1f} MB" if n >= 1e6 else f"{n / 1e3:.0f} KB"


def _dur(run: dict) -> str:
    if not run.get("started_at"):
        return "-"
    s = int((run.get("finished_at") or time.time()) - run["started_at"])
    return f"{s // 60}:{s % 60:02d}"


def _emulator(run: dict) -> str:
    """What the run ran on, e.g. "Genymotion cloud · Pixel 9 · Android 14" or "Local emulator · emulator-5554"."""
    try:
        dev = json.loads(run.get("state_json") or "{}").get("device") or {}
    except (json.JSONDecodeError, AttributeError):
        dev = {}
    serial = dev.get("serial", "")
    if run.get("device_mode") == "genymotion":
        kind = "Genymotion cloud"
    elif serial and not serial.startswith("emulator-"):
        kind = "USB phone" if ":" not in serial else "Network device"
    else:
        kind = "Local emulator"
    parts = [kind]
    if dev.get("model"):
        parts.append(dev["model"])
    if dev.get("android"):
        parts.append(f"Android {dev['android']}")
    if len(parts) == 1 and serial and run.get("device_mode") != "genymotion":
        parts.append(serial)
    return " · ".join(parts)


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _back(next_url: str, fallback: str, **query) -> str:
    """Where a form goes after its action: `next` when it is a page of the new UI (/app/...), with
    msg/err appended; otherwise the classic page `fallback` (which already carries its own message)."""
    from urllib.parse import urlencode
    if not next_url.startswith("/app") or next_url.startswith("//") or "\\" in next_url or "\n" in next_url:
        return fallback
    q = {k: v for k, v in query.items() if v}
    return next_url + (("&" if "?" in next_url else "?") + urlencode(q) if q else "")


def create_app(data_dir: Path = Path("mqa_data"), env_file: str = ".env") -> FastAPI:
    data_dir = Path(data_dir)
    db = DB(data_dir / "mqa.db")
    jobs = RunManager(db, data_dir, env_file=env_file)
    app = FastAPI(title="mqa dashboard", docs_url=None, redoc_url=None)
    app.state.db, app.state.jobs = db, jobs
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    templates.env.filters.update(ago=_ago, size=_size, dur=_dur, emulator=_emulator)

    def page(request: Request, name: str, **ctx) -> HTMLResponse:
        busy = db.one("SELECT id, label FROM runs WHERE status IN ('queued','running') ORDER BY id LIMIT 1")
        return templates.TemplateResponse(request, name, {"active_run": busy, **ctx})

    def project_or_404(pid: int) -> dict:
        p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
        if not p:
            raise HTTPException(404, "Project not found")
        return p

    def case_or_404(cid: int) -> dict:
        c = db.one("SELECT * FROM cases WHERE id=?", (cid,))
        if not c:
            raise HTTPException(404, "Test case not found")
        return c

    # -- static ------------------------------------------------------------------
    @app.get("/static/{name}")
    def static(name: str):
        f = HERE / "static" / Path(name).name
        if not f.is_file():
            raise HTTPException(404)
        return FileResponse(f, media_type=mimetypes.guess_type(f.name)[0] or "text/plain")

    @app.get("/artifacts/{rel:path}")
    def artifacts(rel: str):
        root = runner.RUNS_DIR.resolve()
        target = (root / rel).resolve()
        if root not in target.parents or not target.is_file():
            raise HTTPException(404)
        return FileResponse(target, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream")

    # -- projects ----------------------------------------------------------------
    @app.get("/", include_in_schema=False)
    def root():
        return _see_other("/app")

    @app.get("/classic", response_class=HTMLResponse)
    def home(request: Request, msg: str = "", err: str = ""):
        projects = db.all("""
            SELECT p.*, (SELECT COUNT(*) FROM cases c WHERE c.project_id=p.id) AS n_cases,
                   (SELECT COUNT(*) FROM apks a WHERE a.project_id=p.id) AS n_apks
            FROM projects p ORDER BY p.name COLLATE NOCASE""")
        for p in projects:
            p["last_run"] = db.one("SELECT * FROM runs WHERE project_id=? ORDER BY id DESC LIMIT 1", (p["id"],))
        return page(request, "home.html", projects=projects, msg=msg, err=err)

    @app.post("/projects")
    def create_project(name: str = Form(...), package: str = Form(""), description: str = Form(""),
                       next: str = Form("")):
        pid = db.insert("projects", name=name.strip(), package=package.strip(), description=description.strip(),
                        created_at=time.time())
        return _see_other(_back(next.replace("{pid}", str(pid)), f"/projects/{pid}", msg="Project created"))

    @app.get("/projects/{pid}", response_class=HTMLResponse)
    def project_page(request: Request, pid: int, tab: str = "overview", msg: str = "", err: str = ""):
        p = project_or_404(pid)
        tab = tab if tab in TABS else "overview"
        cases = db.all("SELECT * FROM cases WHERE project_id=? ORDER BY position, id", (pid,))
        suites = db.all("SELECT * FROM suites WHERE project_id=? ORDER BY name COLLATE NOCASE", (pid,))
        for s in suites:
            s["cases"] = db.suite_cases(s["id"])
        apks = db.all("SELECT * FROM apks WHERE project_id=? ORDER BY uploaded_at DESC", (pid,))
        runs = db.all("SELECT * FROM runs WHERE project_id=? ORDER BY id DESC LIMIT 50", (pid,))
        last_status = {}
        for item in db.all("""SELECT ri.case_id, ri.status FROM run_items ri JOIN runs r ON r.id = ri.run_id
                              WHERE r.project_id=? AND ri.status NOT IN ('pending') ORDER BY r.id""", (pid,)):
            last_status[item["case_id"]] = item["status"]
        finished = [r for r in runs if r["status"] in ("passed", "failed")]
        stats = {
            "cases": len(cases), "suites": len(suites), "apks": len(apks), "runs": len(runs),
            "pass_rate": round(100 * sum(r["status"] == "passed" for r in finished) / len(finished)) if finished else None,
            "cost": sum(r["cost_usd"] or 0 for r in runs),
        }
        return page(request, "project.html", p=p, tab=tab, cases=cases, suites=suites, apks=apks, runs=runs,
                    last_status=last_status, stats=stats, msg=msg, err=err, priorities=PRIORITIES)

    @app.post("/projects/{pid}/edit")
    def edit_project(pid: int, name: str = Form(...), package: str = Form(""), description: str = Form("")):
        project_or_404(pid)
        db.update("projects", pid, name=name.strip(), package=package.strip(), description=description.strip())
        return _see_other(f"/projects/{pid}?tab=overview&msg=Project+saved")

    @app.post("/projects/{pid}/docs")
    def save_docs(pid: int, docs: str = Form("")):
        project_or_404(pid)
        db.update("projects", pid, docs=docs)
        return _see_other(f"/projects/{pid}?tab=docs&msg=Documentation+saved")

    @app.post("/projects/{pid}/delete")
    def delete_project(pid: int):
        project_or_404(pid)
        if db.one("SELECT id FROM runs WHERE project_id=? AND status IN ('queued','running')", (pid,)):
            return _see_other(f"/projects/{pid}?err=Stop+the+active+run+first")
        db.exec("DELETE FROM projects WHERE id=?", (pid,))
        shutil.rmtree(data_dir / "projects" / str(pid), ignore_errors=True)
        shutil.rmtree(data_dir / "apks" / str(pid), ignore_errors=True)
        return _see_other("/")

    # -- test cases ----------------------------------------------------------------
    @app.get("/projects/{pid}/cases/new", response_class=HTMLResponse)
    def new_case(request: Request, pid: int):
        p = project_or_404(pid)
        blank = {"id": None, "title": "", "preconditions": "", "steps": "", "expected": "", "priority": "medium",
                 "tags": "", "max_steps": 25, "clear_data": 0, "notes": ""}
        return page(request, "case_form.html", p=p, c=blank, priorities=PRIORITIES, preview="")

    @app.get("/cases/{cid}/edit", response_class=HTMLResponse)
    def edit_case(request: Request, cid: int):
        c = case_or_404(cid)
        return page(request, "case_form.html", p=project_or_404(c["project_id"]), c=c, priorities=PRIORITIES,
                    preview=compose_goal(c))

    def _case_values(title, preconditions, steps, expected, priority, tags, max_steps, clear_data, notes) -> dict:
        if not title.strip() or not steps.strip():
            raise HTTPException(400, "Title and steps are required")
        return dict(title=title.strip(), preconditions=preconditions.strip(), steps=steps.strip(),
                    expected=expected.strip(), priority=priority if priority in PRIORITIES else "medium",
                    tags=", ".join(t.strip() for t in tags.split(",") if t.strip()),
                    max_steps=max(3, min(int(max_steps or 25), 200)), clear_data=1 if clear_data else 0,
                    notes=notes.strip(), updated_at=time.time())

    @app.post("/projects/{pid}/cases")
    def create_case(pid: int, title: str = Form(...), preconditions: str = Form(""), steps: str = Form(...),
                    expected: str = Form(""), priority: str = Form("medium"), tags: str = Form(""),
                    max_steps: int = Form(25), clear_data: Optional[str] = Form(None), notes: str = Form(""),
                    next: str = Form("")):
        project_or_404(pid)
        pos = (db.one("SELECT MAX(position) AS m FROM cases WHERE project_id=?", (pid,))["m"] or 0) + 1
        cid = db.insert("cases", project_id=pid, position=pos,
                        **_case_values(title, preconditions, steps, expected, priority, tags, max_steps, clear_data,
                                       notes))
        return _see_other(_back(next.replace("{cid}", str(cid)), f"/projects/{pid}?tab=cases&msg=Test+case+created",
                                msg="Test case created"))

    @app.post("/cases/{cid}")
    def update_case(cid: int, title: str = Form(...), preconditions: str = Form(""), steps: str = Form(...),
                    expected: str = Form(""), priority: str = Form("medium"), tags: str = Form(""),
                    max_steps: int = Form(25), clear_data: Optional[str] = Form(None), notes: str = Form(""),
                    next: str = Form("")):
        c = case_or_404(cid)
        db.update("cases", cid, **_case_values(title, preconditions, steps, expected, priority, tags, max_steps,
                                                clear_data, notes))
        return _see_other(_back(next, f"/projects/{c['project_id']}?tab=cases&msg=Test+case+saved",
                                msg="Test case saved"))

    @app.post("/cases/{cid}/duplicate")
    def duplicate_case(cid: int, next: str = Form("")):
        c = case_or_404(cid)
        values = {k: c[k] for k in ("preconditions", "steps", "expected", "priority", "tags", "max_steps",
                                    "clear_data", "notes")}
        db.insert("cases", project_id=c["project_id"], title=c["title"] + " (copy)", position=c["position"],
                  updated_at=time.time(), **values)
        return _see_other(_back(next, f"/projects/{c['project_id']}?tab=cases&msg=Test+case+duplicated",
                                msg="Test case duplicated"))

    @app.post("/cases/{cid}/move")
    def move_case(cid: int, direction: str = Form(...), next: str = Form("")):
        c = case_or_404(cid)
        cases = db.all("SELECT id FROM cases WHERE project_id=? ORDER BY position, id", (c["project_id"],))
        ids = [x["id"] for x in cases]
        i = ids.index(cid)
        j = i - 1 if direction == "up" else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
            for pos, case_id in enumerate(ids, 1):
                db.update("cases", case_id, position=pos)
        return _see_other(_back(next, f"/projects/{c['project_id']}?tab=cases"))

    @app.post("/cases/{cid}/delete")
    def delete_case(cid: int, next: str = Form("")):
        c = case_or_404(cid)
        db.exec("DELETE FROM cases WHERE id=?", (cid,))
        for f in (data_dir / "projects" / str(c["project_id"]) / "tests").glob(f"case_{cid}.*"):
            f.unlink(missing_ok=True)
        return _see_other(_back(next, f"/projects/{c['project_id']}?tab=cases&msg=Test+case+deleted",
                                msg="Test case deleted"))

    @app.post("/projects/{pid}/import")
    def import_yaml(pid: int, folder: str = Form(...), make_suite: Optional[str] = Form(None), next: str = Form("")):
        project_or_404(pid)
        src = Path(folder.strip().strip('"'))
        files = [src] if src.is_file() else sorted(
            f for f in src.glob("*.y*ml") if not f.name.endswith((".replay.yaml", ".replay.yml")))
        if not files:
            return _see_other(_back(next, f"/projects/{pid}?tab=cases&err=No+test+YAML+files+found+in+that+folder",
                                    err="No test YAML files found in that folder"))
        pos = db.one("SELECT MAX(position) AS m FROM cases WHERE project_id=?", (pid,))["m"] or 0
        new_ids = []
        for f in files:
            data = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict) or not data.get("steps"):
                continue
            pos += 1
            new_ids.append(db.insert(
                "cases", project_id=pid, position=pos, title=str(data.get("name") or f.stem),
                steps=str(data["steps"]).strip(), max_steps=int(data.get("max_steps", 25)),
                clear_data=1 if data.get("clear_data") else 0, tags="imported",
                notes=f"Imported from {f.name}", updated_at=time.time()))
            pkg = (data.get("app") or {}).get("package")
            if pkg and not project_or_404(pid)["package"]:
                db.update("projects", pid, package=pkg)
        if make_suite and new_ids:
            sid = db.insert("suites", project_id=pid, name=f"Imported: {src.name}",
                            description=f"Imported from {src}", created_at=time.time())
            db.set_suite_cases(sid, new_ids)
        return _see_other(_back(next, f"/projects/{pid}?tab=cases&msg=Imported+{len(new_ids)}+test+cases",
                                msg=f"Imported {len(new_ids)} test cases"))

    # -- suites --------------------------------------------------------------------
    @app.get("/projects/{pid}/suites/new", response_class=HTMLResponse)
    def new_suite(request: Request, pid: int):
        p = project_or_404(pid)
        cases = db.all("SELECT * FROM cases WHERE project_id=? ORDER BY position, id", (pid,))
        return page(request, "suite_form.html", p=p, s={"id": None, "name": "", "description": ""}, cases=cases,
                    selected={})

    @app.get("/suites/{sid}/edit", response_class=HTMLResponse)
    def edit_suite(request: Request, sid: int):
        s = db.one("SELECT * FROM suites WHERE id=?", (sid,)) or {}
        if not s:
            raise HTTPException(404)
        p = project_or_404(s["project_id"])
        cases = db.all("SELECT * FROM cases WHERE project_id=? ORDER BY position, id", (p["id"],))
        selected = {c["id"]: i for i, c in enumerate(db.suite_cases(sid), 1)}
        return page(request, "suite_form.html", p=p, s=s, cases=cases, selected=selected)

    async def _suite_case_order(request: Request, pid: int) -> list[int]:
        form = await request.form()
        valid = {c["id"] for c in db.all("SELECT id FROM cases WHERE project_id=?", (pid,))}
        picked = []
        for key, value in form.multi_items():
            if key == "case":
                cid = int(value)
                if cid in valid:
                    order = form.get(f"order_{cid}") or "999"
                    picked.append((int(order) if str(order).isdigit() else 999, cid))
        return [cid for _, cid in sorted(picked)]

    @app.post("/projects/{pid}/suites")
    async def create_suite(request: Request, pid: int):
        project_or_404(pid)
        form = await request.form()
        name = str(form.get("name", "")).strip() or "Untitled suite"
        sid = db.insert("suites", project_id=pid, name=name, description=str(form.get("description", "")).strip(),
                        created_at=time.time())
        db.set_suite_cases(sid, await _suite_case_order(request, pid))
        nxt = str(form.get("next", "")).replace("{sid}", str(sid))
        return _see_other(_back(nxt, f"/projects/{pid}?tab=suites&msg=Suite+created", msg="Test plan created"))

    @app.post("/suites/{sid}")
    async def update_suite(request: Request, sid: int):
        s = db.one("SELECT * FROM suites WHERE id=?", (sid,))
        if not s:
            raise HTTPException(404)
        form = await request.form()
        db.update("suites", sid, name=str(form.get("name", "")).strip() or s["name"],
                  description=str(form.get("description", "")).strip())
        db.set_suite_cases(sid, await _suite_case_order(request, s["project_id"]))
        return _see_other(_back(str(form.get("next", "")), f"/projects/{s['project_id']}?tab=suites&msg=Suite+saved",
                                msg="Test plan saved"))

    @app.post("/suites/{sid}/delete")
    def delete_suite(sid: int, next: str = Form("")):
        s = db.one("SELECT * FROM suites WHERE id=?", (sid,))
        if not s:
            raise HTTPException(404)
        db.exec("DELETE FROM suites WHERE id=?", (sid,))
        return _see_other(_back(next, f"/projects/{s['project_id']}?tab=suites&msg=Suite+deleted",
                                msg="Test plan deleted"))

    # -- APKs ------------------------------------------------------------------------
    def _wrong_type(name: str) -> Optional[str]:
        low = name.lower()
        if low.endswith(".apk"):
            return None
        if low.endswith(".aab"):
            return ("That is an Android App Bundle (.aab), which only the Play Store can install. Build an APK "
                    "instead: Flutter `flutter build apk --release`, Android Studio Build > Build APK(s).")
        if low.endswith((".xapk", ".apks", ".apkm")):
            return "Split/bundled APK files (.xapk, .apks) are not supported: upload a single universal .apk."
        return f"'{name}' is not an .apk file."

    def _store_apk(pid: int, file: UploadFile, notes: str):
        """Save the upload, read its manifest, record it. Returns (apk_info, None) or (None, error)."""
        name = Path(file.filename or "app.apk").name
        bad = _wrong_type(name)
        if bad:
            return None, bad
        folder = data_dir / "apks" / str(pid)
        folder.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^A-Za-z0-9._+-]+", "_", name)
        dest = folder / f"{datetime.now():%Y%m%d-%H%M%S}_{safe}"
        with dest.open("wb") as out:
            shutil.copyfileobj(file.file, out, length=1024 * 1024)
        try:
            info = read_apk(dest)
        except ApkError as e:
            dest.unlink(missing_ok=True)
            return None, f"Not a valid APK: {e}"
        db.insert("apks", project_id=pid, filename=name, path=str(dest), package=info.package,
                  version_name=info.version_name, version_code=info.version_code, min_sdk=info.min_sdk,
                  size=dest.stat().st_size, notes=notes.strip(), uploaded_at=time.time())
        return info, None

    def _q(text: str) -> str:
        from urllib.parse import quote_plus
        return quote_plus(text)

    @app.post("/projects/{pid}/apks")
    async def upload_apk(pid: int, file: UploadFile = File(...), notes: str = Form(""), next: str = Form("")):
        p = project_or_404(pid)
        info, err = _store_apk(pid, file, notes)
        if err:
            return _see_other(_back(next, f"/projects/{pid}?tab=apks&err={_q(err)}", err=err))
        msg = f"Uploaded {info.package} {info.version_name} ({info.version_code})"
        if not p["package"]:
            db.update("projects", pid, package=info.package)
        elif p["package"] != info.package:
            msg += f". Note: this project's package is {p['package']}"
        return _see_other(_back(next, f"/projects/{pid}?tab=apks&msg={_q(msg)}", msg=msg))

    @app.post("/projects/from-apk")
    async def project_from_apk(file: UploadFile = File(...), name: str = Form(""), next: str = Form("")):
        """Create a project from an APK: name and package come from the APK."""
        bad = _wrong_type(Path(file.filename or "").name)
        if bad:
            return _see_other(f"/app/projects?err={_q(bad)}" if next else f"/classic?err={_q(bad)}")
        pid = db.insert("projects", name=name.strip() or "New app", created_at=time.time())
        info, err = _store_apk(pid, file, "First upload")
        if err:
            db.exec("DELETE FROM projects WHERE id=?", (pid,))
            return _see_other(f"/app/projects?err={_q(err)}" if next else f"/classic?err={_q(err)}")
        label = info.label if info.label and not info.label.startswith("@") else info.package.rsplit(".", 1)[-1].title()
        db.update("projects", pid, package=info.package, name=name.strip() or label)
        msg = f"Project created from {info.package} {info.version_name}. Next: add test cases."
        return _see_other(_back(next.replace("{pid}", str(pid)), f"/projects/{pid}?tab=apks&msg=" + _q(msg), msg=msg))

    @app.post("/apks/{aid}/delete")
    def delete_apk(aid: int, next: str = Form("")):
        a = db.one("SELECT * FROM apks WHERE id=?", (aid,))
        if not a:
            raise HTTPException(404)
        db.exec("DELETE FROM apks WHERE id=?", (aid,))
        Path(a["path"].replace("\\", "/")).unlink(missing_ok=True)
        return _see_other(_back(next, f"/projects/{a['project_id']}?tab=apks&msg=APK+deleted", msg="APK deleted"))

    # -- runs ----------------------------------------------------------------------------
    @app.post("/projects/{pid}/runs")
    def start_run(pid: int, target: str = Form(...), apk_id: str = Form(""), device_mode: str = Form("local"),
                  max_minutes: int = Form(15), use_replay: Optional[str] = Form(None), next: str = Form("")):
        project_or_404(pid)
        kind, _, ident = target.partition(":")
        if kind == "suite":
            s = db.one("SELECT * FROM suites WHERE id=? AND project_id=?", (int(ident), pid))
            if not s:
                raise HTTPException(404, "Suite not found")
            case_ids, label, suite_id, case_id = [c["id"] for c in db.suite_cases(s["id"])], f"Suite: {s['name']}", s["id"], None
        elif kind == "case":
            c = case_or_404(int(ident))
            case_ids, label, suite_id, case_id = [c["id"]], f"Test: {c['title']}", None, c["id"]
        elif kind == "all":
            case_ids = [c["id"] for c in db.all("SELECT id FROM cases WHERE project_id=? ORDER BY position, id", (pid,))]
            label, suite_id, case_id = "All test cases", None, None
        elif kind == "cases":   # a hand-picked set (the new UI's "Run selected", "Rerun failures")
            valid = {c["id"]: c for c in db.all("SELECT id, position FROM cases WHERE project_id=?", (pid,))}
            picked = [int(x) for x in ident.split(",") if x.strip().isdigit() and int(x) in valid]
            if not picked:
                raise HTTPException(400, "No test cases selected")
            case_ids = sorted(dict.fromkeys(picked), key=lambda i: (valid[i]["position"], i))
            label, suite_id, case_id = f"Selected cases: {len(case_ids)} test cases", None, None
        else:
            raise HTTPException(400, "Unknown target")
        try:
            run_id = jobs.submit(pid, case_ids, label=label, suite_id=suite_id, case_id=case_id,
                                 apk_id=int(apk_id) if apk_id.isdigit() else None,
                                 device_mode="genymotion" if device_mode == "genymotion" else "local",
                                 max_minutes=max(5, min(int(max_minutes), 120)), use_replay=bool(use_replay))
        except ValueError as e:
            if next.startswith("/app"):
                return _see_other(f"/app/p/{pid}/runs?err={_q(str(e))}")
            return _see_other(f"/projects/{pid}?err=" + str(e).replace(" ", "+"))
        return _see_other(_back(next.replace("{rid}", str(run_id)), f"/runs/{run_id}/"))

    @app.post("/runs/{rid}/cancel")
    def cancel_run(rid: int, next: str = Form("")):
        jobs.cancel(rid)
        return _see_other(_back(next, f"/runs/{rid}/", msg="Cancel requested"))

    @app.post("/runs/{rid}/delete")
    def delete_run(rid: int, back: str = Form("runs"), next: str = Form("")):
        run = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        if not run:
            raise HTTPException(404)
        back = f"/projects/{run['project_id']}?tab={back if back in TABS else 'runs'}"
        if next.startswith("/app"):
            if run["status"] in ("queued", "running"):
                return _see_other(_back(next, "", err="Cancel the run before deleting it"))
            back = ""
        if run["status"] in ("queued", "running"):
            return _see_other(back + "&err=" + _q("Cancel the run before deleting it"))
        root = runner.RUNS_DIR.resolve()
        for item in db.all("SELECT run_dir FROM run_items WHERE run_id=?", (rid,)):
            if item["run_dir"]:
                folder = Path(item["run_dir"].replace("\\", "/")).resolve()
                if root in folder.parents:   # only per-test folders inside runs/
                    shutil.rmtree(folder, ignore_errors=True)
        shutil.rmtree(data_dir / "runs" / str(rid), ignore_errors=True)
        db.exec("DELETE FROM run_items WHERE run_id=?", (rid,))
        db.exec("DELETE FROM runs WHERE id=?", (rid,))
        if not back:
            return _see_other(_back(next, "", msg=f"RUN-{rid} deleted"))
        return _see_other(back + "&msg=" + _q(f"Run #{rid} deleted"))

    @app.get("/runs/{rid}", include_in_schema=False)
    def run_no_slash(rid: int):
        return _see_other(f"/runs/{rid}/")

    @app.get("/runs/{rid}/", response_class=HTMLResponse)
    def run_page(rid: int):
        run = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        if not run:
            raise HTTPException(404)
        html = LIVE_PAGE.read_text(encoding="utf-8")
        cancel = (f'<form method="post" action="/runs/{rid}/cancel" style="margin:0">'
                  '<button class="btn-cancel">Cancel run</button></form>') if run["status"] in ("queued", "running") else ""
        nav = (f'<a class="back" href="/app/runs/{rid}">&larr; Run details</a>'
               f'<a class="back" href="/app/p/{run["project_id"]}/runs">Test runs</a>{cancel}')
        style = ("<style>.back{color:var(--accent);text-decoration:none;font-weight:600;margin-right:4px}"
                 ".btn-cancel{font:inherit;font-size:12px;font-weight:650;border:1px solid var(--bad);color:var(--bad);"
                 "background:transparent;border-radius:999px;padding:3px 10px;cursor:pointer}</style>")
        html = html.replace("<h1>mqa live</h1>", nav + f"<h1>Run #{rid}</h1>", 1).replace("</head>", style + "</head>", 1)
        return HTMLResponse(html)

    @app.get("/runs/{rid}/api/state")
    def run_state(rid: int):
        run = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        if not run:
            raise HTTPException(404)
        monitor = jobs.monitors.get(rid)
        if monitor:
            snap = monitor.snapshot()
        elif run["state_json"]:
            snap = json.loads(run["state_json"])
            snap["now"] = time.time()
        else:  # queued, or ended before it started
            items = db.all("SELECT * FROM run_items WHERE run_id=? ORDER BY position", (rid,))
            snap = {"run": {"status": run["status"], "started": run["created_at"], "finished": run["finished_at"],
                            "target": run["label"], "model": ""},
                    "device": {}, "current": None, "now": time.time(),
                    "tests": [{"i": it["position"], "name": it["title"], "status": "pending", "steps": [],
                               "verdict": "", "duration_s": 0, "cost_usd": 0.0, "tokens": 0, "report": None}
                              for it in items],
                    "totals": {"tests": len(items), "passed": 0, "failed": 0, "steps": 0, "cost_usd": 0.0, "tokens": 0}}
        if run["status"] in ("cancelled", "error"):
            snap["run"]["status"] = run["status"]
            if run["error"]:
                for t in snap["tests"]:
                    if t["status"] == "pending":
                        t["verdict"] = run["error"]
        return JSONResponse(snap)

    @app.get("/runs/{rid}/api/frame.jpg")
    def run_frame(rid: int):
        monitor = jobs.monitors.get(rid)
        frame = monitor.frame() if monitor else None
        if frame:
            return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
        last = data_dir / "runs" / str(rid) / "last_frame.jpg"
        if last.exists():
            return FileResponse(last, media_type="image/jpeg")
        return Response(status_code=204)

    from .qalion_ui import register as register_qalion_ui
    register_qalion_ui(app, db, jobs)
    return app
