"""The Qalion-style UI of the dashboard (/app/...).

The look is the Qalion test-management app (its compiled stylesheet, fonts and lucide icons live in
./qalion). Only Test Cases, Test Plans and Test Runs are wired to mqa; the rest of the shell is
static. Every change goes through the existing POST endpoints of app.py, which send the browser back
here through their `next` form field.
"""
from __future__ import annotations

import json
import mimetypes
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

from .. import runner
from .jobs import compose_goal

HERE = Path(__file__).parent
KIT = HERE / "qalion"
# icons.json, qalion.css, the fonts and the logo are the private Qalion kit: not in git. Without them the
# pages still work, unstyled and without icons.
_ICONS_FILE = KIT / "icons.json"
ICONS: dict[str, str] = json.loads(_ICONS_FILE.read_text(encoding="utf-8")) if _ICONS_FILE.exists() else {}
ICONS.setdefault("maximize-2", '<path d="M15 3h6v6"/><path d="M9 21H3v-6"/><path d="M21 3l-7 7"/><path d="M3 21l7-7"/>')
COPILOT_SVG = (
    '<path fill="currentColor" stroke="none" d="M641.812 32.5V221.251H275.825C241.13 221.251 214.438 250.018 214.438 '
    "283.455V647.596C214.439 683.047 242.604 713.456 279.382 713.456H413.537L597.263 902.374H270.112C264.606 902.374 "
    "259.127 900.126 254.985 895.867L39.2744 674.669C34.8921 669.965 32.5 664.046 32.5 657.736V32.5H641.812ZM878.672 "
    '274.171V854.838L696.733 667.758V274.171H878.672Z"/><path fill="currentColor" stroke="none" '
    'd="M860 -90Q912 8 1010 60Q912 112 860 210Q808 112 710 60Q808 8 860 -90Z"/>'
)

# Qalion's eight status kinds (ds statusKind.ts): icon, text colour, soft fill, solid fill, word.
STATUS = {
    "passed": ("circle-check", "text-qa-ok", "bg-qa-ok-soft", "bg-qa-ok", "Passed"),
    "failed": ("circle-x", "text-qa-fail", "bg-qa-fail-soft", "bg-qa-fail", "Failed"),
    "error": ("triangle-alert", "text-qa-err", "bg-qa-err-soft", "bg-qa-err", "Error"),
    "running": ("running", "text-qa-run", "bg-qa-run-soft", "bg-qa-run", "Running"),
    "skipped": ("circle-arrow-right", "text-qa-skipped", "bg-qa-skipped-soft", "bg-qa-skipped", "Skipped"),
    "pending": ("circle-dashed", "text-qa-pending", "bg-qa-pending-soft", "bg-qa-pending", "Pending"),
    "queued": ("circle-ellipsis", "text-qa-queued", "bg-qa-queued-soft", "bg-qa-queued", "Queued"),
    "aborted": ("circle-stop", "text-qa-aborted", "bg-qa-aborted-soft", "bg-qa-aborted", "Aborted"),
}
STATUS_ORDER = ["failed", "error", "running", "queued", "pending", "passed", "skipped", "aborted"]
BAR_ORDER = ["passed", "failed", "error", "skipped", "aborted", "running", "queued", "pending"]
ALIASES = {"cancelled": "aborted", "canceled": "aborted", "finished": "passed", "": "pending", None: "pending"}

# The rail, in Qalion's order. `live` = wired to mqa; everything else is a static control.
NAV_PRIMARY = [
    ("dashboard", "Dashboard", "home", False), ("cases", "Test Cases", "case", True),
    ("plans", "Test Plans", "plan", True), ("runs", "Test Runs", "run", True),
    ("coverage", "Coverage", "target", False), ("insights", "Insights", "chart", False),
    ("problems", "Problems", "problem", False), ("copilot", "Qalion AI", "copilot", False),
    ("integrations", "Integrations", "blocks", False), ("trash", "Trash", "trash", False),
]
NAV_MATERIALS = [
    ("shared-steps", "Shared Steps", "shared-steps"), ("datasets", "Datasets", "database"),
    ("documentation", "Documentation", "file-text"), ("knowledge", "Knowledge", "brain"),
    ("configuration", "Configuration", "cog"),
]


def kind(status) -> str:
    s = ALIASES.get(status, status)
    s = str(s or "pending").lower().replace(" ", "")
    return s if s in STATUS else ALIASES.get(s, "pending")


def icon(name: str, cls: str = "h-4 w-4 shrink-0", stroke: float = 2) -> Markup:
    if name == "copilot":
        return Markup(f'<svg viewBox="0 -95 1015 1030" class="{cls}" aria-hidden="true">{COPILOT_SVG}</svg>')
    if name == "running":   # ds RunningDot: a ring with a pulsing dot
        return Markup(f'<svg viewBox="0 0 24 24" fill="none" class="{cls}" aria-hidden="true">'
                      '<circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="2"/>'
                      '<circle cx="12" cy="12" r="4" fill="currentColor"/></svg>')
    body = ICONS.get(name) or ICONS.get("circle-dashed", "")
    return Markup(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                  f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round" class="{cls}" '
                  f'aria-hidden="true">{body}</svg>')


def ago(ts: Optional[float]) -> str:
    if not ts:
        return "—"
    s = time.time() - ts
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    if s < 7 * 86400:
        return f"{int(s // 86400)} d ago"
    return datetime.fromtimestamp(ts).strftime("%b %d")


def when(ts: Optional[float]) -> str:
    return datetime.fromtimestamp(ts).strftime("%b %d, %Y %H:%M") if ts else ""


def dur(seconds) -> str:
    if seconds is None:
        return "—"
    s = int(round(float(seconds)))
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s // 3600}h {(s % 3600) // 60:02d}m"


def money(v) -> str:
    v = float(v or 0)
    return f"${v:.3f}" if v < 1 else f"${v:.2f}"


def initials(name: str) -> str:
    parts = [p for p in (name or "").replace("-", " ").split() if p]
    return ("".join(p[0] for p in parts[:2]) or "?").upper()


def artifact(run_dir: str, name: str) -> Optional[str]:
    """/artifacts/<test folder>/<file> when that file exists under runs/."""
    if not run_dir:
        return None
    folder = Path(run_dir.replace("\\", "/")).name
    f = runner.RUNS_DIR / folder / name
    return f"/artifacts/{folder}/{name}" if f.is_file() else None


# -- plain language for non-coders: test variables, agent actions, the test goal ------------------
_VAR = re.compile(r"\$\{([A-Za-z0-9_]+)\}")
_TAP = re.compile(r"^tap \[(\d+)\] (.*) at \(\s*-?\d+\s*,\s*-?\d+\s*\)$", re.S)
_TYPE = re.compile(r'^type "(.*)"(?: into \[(\d+)\] (.*?))?( \+ Enter)?$', re.S)
_CLASSY = re.compile(r"^[A-Z][A-Za-z]*(View|Button|Layout|Text|Image|Group|Box|Bar)$")


def var_label(name: str) -> str:
    n = name.upper()
    if "PASSWORD" in n:
        return "test password"
    if "EMAIL" in n:
        return "test email"
    if n.endswith("RUN_ID"):
        return "run number"
    return name.lower().replace("_", " ")


def plain_text(text) -> Markup:
    """Escaped text where ${TEST_VARIABLES} show as small labels ("test email") instead of code."""
    out, last = Markup(""), 0
    text = str(text or "")
    for m in _VAR.finditer(text):
        out += escape(text[last:m.start()]) + Markup('<span class="qa-var" data-tip="A saved test value">{}</span>').format(var_label(m.group(1)))
        last = m.end()
    return out + escape(text[last:])


def _quoted(label: str) -> Markup:
    if _CLASSY.match(label or ""):
        return Markup("an unlabelled item")
    return Markup("“") + plain_text(label) + Markup("”")


def plain_step(s: dict) -> dict:
    """What the agent did, in words a non-coder reads: ("Tapped “Clubs”", element used or None)."""
    a = s.get("action") or {}
    t = a.get("type") or s.get("type") or ""
    d = (s.get("description") or "").strip()
    if t == "tap":
        m = _TAP.match(d)
        return {"title": Markup("Tapped ") + _quoted(m.group(2)) if m else Markup("Tapped a point on the screen"),
                "element": m.group(2) if m else None}
    if t == "type":
        m = _TYPE.match(d)
        text = a.get("text") if a.get("text") is not None else (m.group(1) if m else "")
        value = plain_text(text) if _VAR.fullmatch(text or "") else Markup("“") + plain_text(text) + Markup("”")
        title = Markup("Typed ") + value
        if m and m.group(3):
            title += Markup(" into ") + _quoted(m.group(3))
        if (m and m.group(4)) or a.get("submit"):
            title += Markup(" and pressed Enter")
        return {"title": title, "element": m.group(3) if m else None}
    if t == "swipe":
        direction = a.get("direction") or (d.split(" ", 1)[1] if " " in d else "")
        words = {"up": "Scrolled down the screen", "down": "Scrolled up the screen",
                 "left": "Swiped left", "right": "Swiped right"}
        return {"title": Markup(words.get(direction, "Swiped the screen")), "element": None}
    words = {"back": "Went back (Back button)", "wait": "Waited for the screen to settle",
             "done": "Finished: the test passed", "fail": "Stopped: the test failed"}
    return {"title": Markup(words[t]) if t in words else plain_text(d), "element": None}


def goal_outline(goal: str) -> dict:
    """The test goal as sections: what to do first, numbered steps (with their checks), expected result, fail rules."""
    out: dict = {"context": [], "steps": [], "expected": None, "fails": []}
    for raw in (goal or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        low = line.lower()
        num = re.match(r"^(\d+)[.)]\s+(.*)$", line)
        if line.startswith("Preconditions:"):
            out["context"].append(plain_text(line.split(":", 1)[1].strip()))
        elif line.startswith("Expected result"):
            out["expected"] = plain_text(line.split(":", 1)[1].strip() if ":" in line else line)
        elif out["expected"] is not None and not num:
            out["expected"] += Markup("<br>") + plain_text(line)
        elif low.startswith(("fail if ", "fail when ", "the test fails if ")):
            rest = re.sub(r"^(the test )?fail(s)? (if|when) ", "", line, flags=re.I)
            out["fails"].append(plain_text(rest[:1].upper() + rest[1:]))
        elif num:
            out["steps"].append({"text": plain_text(num.group(2)), "subs": []})
        elif out["steps"]:
            kind = ("check" if low.startswith(("check", "verify", "make sure", "confirm", "expect", "ensure"))
                    else "wait" if low.startswith("wait") else "note")
            out["steps"][-1]["subs"].append({"kind": kind, "text": plain_text(line)})
        else:
            out["context"].append(plain_text(line))
    return out


def report_url(run_id, position, run_dir: str) -> Optional[str]:
    """The design-system report page of one execution, when its results.json exists."""
    return f"/app/runs/{run_id}/tests/{position}" if artifact(run_dir, "results.json") else None


def load_report(run_dir: str) -> Optional[dict]:
    """results.json of one execution, with each step's screen elements and artifact URLs (as report.html shows them)."""
    if not run_dir:
        return None
    folder = runner.RUNS_DIR / Path(run_dir.replace("\\", "/")).name
    try:
        data = json.loads((folder / "results.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    steps = []
    for s in data.get("steps") or []:
        n = int(s.get("n") or 0)
        target = s.get("target")
        lines = []
        try:   # always the copy inside this test's folder, never a path read from the file
            text = (folder / f"step_{n:02d}" / "elements.txt").read_text(encoding="utf-8")
        except OSError:
            text = ""
        for line in text.splitlines():
            head = line.split("]", 1)[0].lstrip("[") if line.startswith("[") else ""
            lines.append({"text": line, "picked": head.isdigit() and target is not None and int(head) == int(target)})
        steps.append(dict(s, n=n, elements_lines=lines,
                          elements_count=sum(1 for ln in lines if ln["text"].startswith("[")),
                          shot=artifact(run_dir, s.get("screenshot") or f"step_{n:02d}/screenshot.png"),
                          plain=plain_step(s), reason_html=plain_text(s.get("reason")), note_html=plain_text(s.get("note"))))
    data["steps"] = steps
    data["outline"] = goal_outline(data.get("goal") or "")
    data["verdict_html"] = plain_text(data.get("verdict"))
    data["video_url"] = artifact(run_dir, data.get("video") or "recording.mp4")
    return data


def run_ref(rid) -> str:
    return f"RUN-{rid}"


def device_of(run: dict) -> str:
    try:
        dev = json.loads(run.get("state_json") or "{}").get("device") or {}
    except (json.JSONDecodeError, AttributeError):
        dev = {}
    if run.get("device_mode") == "genymotion":
        base = "Genymotion cloud"
    else:
        serial = dev.get("serial", "")
        base = "USB phone" if serial and not serial.startswith("emulator-") and ":" not in serial else "Local emulator"
    extra = [x for x in (dev.get("model"), f"Android {dev['android']}" if dev.get("android") else "") if x]
    return " · ".join([base, *extra])


def register(app: FastAPI, db, jobs) -> None:
    templates = Jinja2Templates(directory=str(HERE / "templates" / "qalion"))
    templates.env.globals.update(icon=icon, STATUS=STATUS, STATUS_ORDER=STATUS_ORDER, BAR_ORDER=BAR_ORDER,
                                 kind=kind, NAV_PRIMARY=NAV_PRIMARY, NAV_MATERIALS=NAV_MATERIALS)
    templates.env.filters.update(ago=ago, when=when, dur=dur, money=money, initials=initials, ref=run_ref)
    # Version stamp for /qalion assets: a changed script or stylesheet gets a new URL, so no stale browser cache.
    templates.env.globals["asset_v"] = lambda: int(max([(KIT / n).stat().st_mtime for n in ("mqa.js", "mqa.css", "qalion.css")
                                                               if (KIT / n).exists()] or [0]))

    # -- assets -----------------------------------------------------------------------------
    @app.get("/qalion/{rel:path}")
    def kit(rel: str):
        root = KIT.resolve()
        target = (root / rel).resolve()
        if root not in target.parents or not target.is_file() or target.suffix == ".json":
            raise HTTPException(404)
        return FileResponse(target, media_type=mimetypes.guess_type(target.name)[0] or "application/octet-stream",
                            headers={"Cache-Control": "max-age=3600"})

    # -- helpers ----------------------------------------------------------------------------
    def projects() -> list[dict]:
        return db.all("""SELECT p.*, (SELECT COUNT(*) FROM cases c WHERE c.project_id=p.id) AS n_cases
                         FROM projects p ORDER BY p.name COLLATE NOCASE""")

    def project_or_404(pid: int) -> dict:
        p = db.one("SELECT * FROM projects WHERE id=?", (pid,))
        if not p:
            raise HTTPException(404, "Project not found")
        return p

    def render(request: Request, name: str, p: Optional[dict], section: str, **ctx) -> HTMLResponse:
        from urllib.parse import urlencode
        running = db.all("SELECT * FROM runs WHERE status IN ('queued','running') ORDER BY id")
        keep = [(k, v) for k, v in request.query_params.multi_items() if k not in ("msg", "err")]
        resp = templates.TemplateResponse(request, name, {
            "p": p, "projects": projects(), "section": section, "running": running,
            "msg": request.query_params.get("msg", ""), "err": request.query_params.get("err", ""),
            "here": str(request.url.path) + (f"?{urlencode(keep)}" if keep else ""), "path": str(request.url.path),
            **ctx})
        if p:
            resp.set_cookie("mqa_project", str(p["id"]), max_age=365 * 86400, samesite="lax")
        return resp

    def apks_of(pid: int) -> list[dict]:
        return db.all("SELECT * FROM apks WHERE project_id=? ORDER BY uploaded_at DESC", (pid,))

    def launch_ctx(pid: int) -> dict:
        """What the Run dialog offers: plans, cases, APK versions."""
        return {"l_suites": db.all("SELECT s.*, (SELECT COUNT(*) FROM suite_cases sc WHERE sc.suite_id=s.id) AS n "
                                   "FROM suites s WHERE project_id=? ORDER BY name COLLATE NOCASE", (pid,)),
                "l_cases": db.all("SELECT id, title FROM cases WHERE project_id=? ORDER BY position, id", (pid,)),
                "l_apks": apks_of(pid)}

    def case_history(pid: int) -> dict[int, list[dict]]:
        """Every finished result of each case, newest first."""
        hist: dict[int, list[dict]] = defaultdict(list)
        for it in db.all("""SELECT ri.*, r.created_at AS run_at, r.device_mode, r.label AS run_label
                            FROM run_items ri JOIN runs r ON r.id = ri.run_id
                            WHERE r.project_id=? AND ri.status NOT IN ('pending') ORDER BY r.id DESC, ri.position""",
                         (pid,)):
            if it["case_id"] is not None:
                hist[it["case_id"]].append(it)
        return hist

    def counts_of(items: list[dict]) -> dict[str, int]:
        c = Counter(kind(i["status"]) for i in items)
        return dict(c)

    def enrich_run(r: dict) -> dict:
        items = [dict(i) for i in db.all("SELECT * FROM run_items WHERE run_id=? ORDER BY position", (r["id"],))]
        # The runner writes results to run_items only when the whole run ends: while it runs, take each test's
        # progress from the live monitor so every page shows real statuses, not "pending".
        monitor = jobs.monitors.get(r["id"])
        if monitor and r["status"] in ("queued", "running"):
            snap = monitor.snapshot()
            by_pos = {t["i"]: t for t in snap.get("tests", [])}
            for it in items:
                t = by_pos.get(it["position"])
                if not t:
                    continue
                if t["status"] != "pending":
                    it["status"] = t["status"]
                elif t["i"] == snap.get("current"):
                    it["status"] = "running"
                it["verdict"] = t.get("verdict") or it.get("verdict")
                it["steps"] = len(t.get("steps") or []) or it.get("steps")
                it["duration_s"] = t.get("duration_s") or (
                    (time.time() - t["started"]) if t["i"] == snap.get("current") and t.get("started") else it.get("duration_s"))
                it["cost_usd"] = t.get("cost_usd") or it.get("cost_usd")
                rep = t.get("report") or ""   # "/artifacts/<test folder>/report.html" once that test has ended
                if rep.startswith("/artifacts/") and not it.get("run_dir"):
                    it["run_dir"] = str(runner.RUNS_DIR / rep.split("/")[2])
        r = dict(r)
        r["items"] = items
        r["counts"] = counts_of(items) if items else {}
        if r["status"] in ("queued", "running"):
            r["kind"] = "running" if r["status"] == "running" else "queued"
        else:
            r["kind"] = kind(r["status"])
        r["first_failure"] = next((i for i in items if kind(i["status"]) in ("failed", "error")), None)
        r["duration"] = ((r["finished_at"] or time.time()) - r["started_at"]) if r.get("started_at") else None
        r["device"] = device_of(r)
        r["plan"] = r["label"].split(": ", 1)[1] if ": " in (r["label"] or "") else (r["label"] or "Quick run")
        r["plan_kind"] = "plan" if (r["label"] or "").startswith("Suite") else "case"
        r["done"] = sum(1 for i in items if kind(i["status"]) not in ("pending", "running"))
        return r

    def pick_project(request: Request) -> Optional[int]:
        ps = projects()
        if not ps:
            return None
        saved = request.cookies.get("mqa_project", "")
        ids = [x["id"] for x in ps]
        return int(saved) if saved.isdigit() and int(saved) in ids else ids[0]

    # -- entry points -------------------------------------------------------------------------
    @app.get("/app", include_in_schema=False)
    @app.get("/app/", include_in_schema=False)
    def app_home(request: Request):
        pid = pick_project(request)
        if pid is None:
            return RedirectResponse("/app/projects", status_code=303)
        return RedirectResponse(f"/app/p/{pid}/cases", status_code=303)

    @app.get("/app/projects", response_class=HTMLResponse)
    def app_projects(request: Request):
        ps = projects()
        for x in ps:
            x["last_run"] = db.one("SELECT * FROM runs WHERE project_id=? ORDER BY id DESC LIMIT 1", (x["id"],))
            x["n_apks"] = db.one("SELECT COUNT(*) AS n FROM apks WHERE project_id=?", (x["id"],))["n"]
        pid = pick_project(request)
        return render(request, "projects.html", project_or_404(pid) if pid else None, "projects", rows=ps)

    # -- Test Cases ---------------------------------------------------------------------------
    @app.get("/app/p/{pid}/cases", response_class=HTMLResponse)
    def app_cases(request: Request, pid: int, folder: str = "", case: int = 0):
        p = project_or_404(pid)
        cases = db.all("SELECT * FROM cases WHERE project_id=? ORDER BY position, id", (pid,))
        hist = case_history(pid)
        plans_of: dict[int, list[str]] = defaultdict(list)
        for row in db.all("""SELECT sc.case_id, s.name FROM suite_cases sc JOIN suites s ON s.id = sc.suite_id
                             WHERE s.project_id=? ORDER BY s.name""", (pid,)):
            plans_of[row["case_id"]].append(row["name"])
        tags = Counter()
        for c in cases:
            c["tag_list"] = [t.strip() for t in (c["tags"] or "").split(",") if t.strip()]
            tags.update(c["tag_list"] or ["(untagged)"])
            h = hist.get(c["id"], [])
            c["last"] = h[0] if h else None
            c["kind"] = kind(h[0]["status"]) if h else None
            c["recent"] = [kind(x["status"]) for x in h[:8]][::-1]
            c["plans"] = plans_of.get(c["id"], [])
            c["folder"] = c["tag_list"][0] if c["tag_list"] else "(untagged)"
            c["steps_n"] = len([s for s in (c["steps"] or "").splitlines() if s.strip()])
        folders = sorted(tags.items(), key=lambda kv: (kv[0] == "(untagged)", kv[0].lower()))
        shown = [c for c in cases if not folder or folder in (c["tag_list"] or ["(untagged)"])]
        with_result = [c for c in shown if c["kind"]]
        last_edit = max((c["updated_at"] for c in shown), default=None)
        durations = [c["last"]["duration_s"] for c in shown if c["last"] and c["last"]["duration_s"]]
        kpis = {
            "total": len(shown),
            "passing": sum(c["kind"] == "passed" for c in shown),
            "failing": sum(c["kind"] in ("failed", "error") for c in shown),
            "never": len(shown) - len(with_result),
            "rate": round(100 * sum(c["kind"] == "passed" for c in with_result) / len(with_result)) if with_result else None,
            "median": statistics.median(durations) if durations else None,
        }
        open_case = next((c for c in cases if c["id"] == case), None)
        detail = None
        if open_case:
            detail = {"goal": compose_goal(open_case),
                      "steps": [s.strip() for s in (open_case["steps"] or "").splitlines() if s.strip()],
                      "history": [dict(h, report=report_url(h["run_id"], h["position"], h["run_dir"]),
                                       video=artifact(h["run_dir"], "recording.mp4"), kind=kind(h["status"]))
                                  for h in hist.get(open_case["id"], [])[:12]]}
        return render(request, "cases.html", p, "cases", cases=shown, all_count=len(cases), folders=folders,
                      folder=folder, kpis=kpis, last_edit=last_edit, open_case=open_case, detail=detail,
                      **launch_ctx(pid))

    @app.get("/app/p/{pid}/cases/new", response_class=HTMLResponse)
    def app_case_new(request: Request, pid: int):
        p = project_or_404(pid)
        blank = {"id": None, "title": "", "preconditions": "", "steps": "", "expected": "", "priority": "medium",
                 "tags": "", "max_steps": 25, "clear_data": 0, "notes": ""}
        return render(request, "case_form.html", p, "cases", c=blank, preview="")

    @app.get("/app/cases/{cid}/edit", response_class=HTMLResponse)
    def app_case_edit(request: Request, cid: int):
        c = db.one("SELECT * FROM cases WHERE id=?", (cid,))
        if not c:
            raise HTTPException(404, "Test case not found")
        return render(request, "case_form.html", project_or_404(c["project_id"]), "cases", c=c,
                      preview=compose_goal(c))

    # -- Test Plans ---------------------------------------------------------------------------
    def plan_rows(pid: int) -> list[dict]:
        suites = db.all("SELECT * FROM suites WHERE project_id=? ORDER BY name COLLATE NOCASE", (pid,))
        for s in suites:
            s["cases"] = db.suite_cases(s["id"])
            runs = db.all("SELECT * FROM runs WHERE suite_id=? ORDER BY id DESC LIMIT 8", (s["id"],))
            s["timeline"] = [enrich_run(r) for r in runs][::-1]
            s["last_run"] = s["timeline"][-1] if s["timeline"] else None
            lr = s["last_run"]
            s["rate"] = round(100 * (lr["passed"] or 0) / lr["total"]) if lr and lr["total"] and lr["kind"] not in ("running", "queued") else None
        return suites

    @app.get("/app/p/{pid}/plans", response_class=HTMLResponse)
    def app_plans(request: Request, pid: int):
        p = project_or_404(pid)
        plans = plan_rows(pid)
        all_cases = db.one("SELECT COUNT(*) AS n FROM cases WHERE project_id=?", (pid,))["n"]
        covered = {c["id"] for s in plans for c in s["cases"]}
        last = [s["last_run"] for s in plans if s["last_run"] and s["last_run"]["kind"] not in ("running", "queued")]
        kpis = {
            "plans": len(plans),
            "coverage": round(100 * len(covered) / all_cases) if all_cases else None,
            "covered": len(covered), "all_cases": all_cases,
            "passing": sum(r["kind"] == "passed" for r in last), "failing": sum(r["kind"] in ("failed", "error") for r in last),
            "never": sum(1 for s in plans if not s["last_run"]),
            "last_at": max((r["created_at"] for r in last), default=None),
        }
        return render(request, "plans.html", p, "plans", plans=plans, kpis=kpis, **launch_ctx(pid))

    @app.get("/app/plans/{sid}", response_class=HTMLResponse)
    def app_plan(request: Request, sid: int, tab: str = "cases"):
        s = db.one("SELECT * FROM suites WHERE id=?", (sid,))
        if not s:
            raise HTTPException(404, "Plan not found")
        p = project_or_404(s["project_id"])
        s = next(x for x in plan_rows(p["id"]) if x["id"] == sid)
        hist = case_history(p["id"])
        for c in s["cases"]:
            h = hist.get(c["id"], [])
            c["kind"] = kind(h[0]["status"]) if h else None
            c["last"] = h[0] if h else None
        runs = [enrich_run(r) for r in db.all("SELECT * FROM runs WHERE suite_id=? ORDER BY id DESC LIMIT 50", (sid,))]
        return render(request, "plan_detail.html", p, "plans", s=s, runs=runs, tab=tab if tab in ("cases", "runs") else "cases",
                      **launch_ctx(p["id"]))

    @app.get("/app/p/{pid}/plans/new", response_class=HTMLResponse)
    def app_plan_new(request: Request, pid: int):
        p = project_or_404(pid)
        cases = db.all("SELECT * FROM cases WHERE project_id=? ORDER BY position, id", (pid,))
        return render(request, "plan_form.html", p, "plans", s={"id": None, "name": "", "description": ""},
                      cases=cases, selected={})

    @app.get("/app/plans/{sid}/edit", response_class=HTMLResponse)
    def app_plan_edit(request: Request, sid: int):
        s = db.one("SELECT * FROM suites WHERE id=?", (sid,))
        if not s:
            raise HTTPException(404, "Plan not found")
        p = project_or_404(s["project_id"])
        cases = db.all("SELECT * FROM cases WHERE project_id=? ORDER BY position, id", (p["id"],))
        selected = {c["id"]: i for i, c in enumerate(db.suite_cases(sid), 1)}
        return render(request, "plan_form.html", p, "plans", s=s, cases=cases, selected=selected)

    # -- Test Runs ----------------------------------------------------------------------------
    @app.get("/app/p/{pid}/runs", response_class=HTMLResponse)
    def app_runs(request: Request, pid: int, view: str = "all", day: str = ""):
        p = project_or_404(pid)
        runs = [enrich_run(r) for r in db.all("SELECT * FROM runs WHERE project_id=? ORDER BY id DESC LIMIT 200", (pid,))]
        now = time.time()
        # Runs of the last 7 days, by result (KpiMiniBars).
        days = []
        for back in range(6, -1, -1):
            d = datetime.fromtimestamp(now - back * 86400).date()
            day_runs = [r for r in runs if datetime.fromtimestamp(r["created_at"]).date() == d]
            segs = Counter("passed" if r["kind"] == "passed" else "failed" if r["kind"] in ("failed", "error") else
                           "running" if r["kind"] in ("running", "queued") else "skipped" for r in day_runs)
            days.append({"key": d.isoformat(), "label": f"{d:%b %d} · {len(day_runs)} runs", "total": len(day_runs),
                         "segments": [(k, segs[k]) for k in ("passed", "failed", "running", "skipped") if segs[k]]})
        top = max([d["total"] for d in days] + [1])
        month = [r for r in runs if r["created_at"] > now - 30 * 86400 and r["kind"] not in ("running", "queued")]
        durs = sorted(r["duration"] for r in month if r["duration"])
        attention = [r for r in runs if r["kind"] in ("failed", "error")]
        kpis = {
            "week": sum(d["total"] for d in days), "days": days, "top": top,
            "rate": round(100 * sum(r["kind"] == "passed" for r in month) / len(month)) if month else None,
            "attention": len(attention), "running": sum(r["kind"] in ("running", "queued") for r in runs),
            "median": statistics.median(durs) if durs else None,
            "p95": durs[min(len(durs) - 1, int(0.95 * len(durs)))] if durs else None,
            "cost": sum(r["cost_usd"] or 0 for r in month),
        }
        shown = runs
        if view == "attention":
            shown = attention
        elif view == "running":
            shown = [r for r in runs if r["kind"] in ("running", "queued")]
        if day:
            shown = [r for r in shown if datetime.fromtimestamp(r["created_at"]).date().isoformat() == day]
        base = f"/app/p/{pid}/runs"
        tabs = [("all", "All", len(runs), base), ("attention", "Needs attention", len(attention), base + "?view=attention"),
                ("running", "Running", kpis["running"], base + "?view=running")]
        return render(request, "runs.html", p, "runs", runs=shown, total=len(runs), kpis=kpis, view=view, day=day,
                      tabs=tabs, **launch_ctx(pid))

    @app.get("/app/runs/{rid}/tests/{pos}", response_class=HTMLResponse)
    def app_test_report(request: Request, rid: int, pos: int, embed: int = 0):
        """One execution's report (results.json) in the design system; embed=1 drops the app shell (side panel)."""
        r = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        item = db.one("SELECT * FROM run_items WHERE run_id=? AND position=?", (rid, pos))
        if not r or not item:
            raise HTTPException(404, "Execution not found")
        p = project_or_404(r["project_id"])
        positions = [x["position"] for x in db.all("SELECT position FROM run_items WHERE run_id=? ORDER BY position", (rid,))]
        i = positions.index(pos)
        run = enrich_run(r)   # live statuses while the run is still going
        item = next((x for x in run["items"] if x["position"] == pos), dict(item))
        rep = load_report(item["run_dir"])
        if rep and item["status"] in ("pending", "running"):
            item["status"] = rep.get("status") or item["status"]
        return render(request, "test_report.html", p, "runs", run=run, item=dict(item, kind=kind(item["status"])),
                      rep=rep, embed=bool(embed),
                      prev_pos=positions[i - 1] if i > 0 else None,
                      next_pos=positions[i + 1] if i + 1 < len(positions) else None, **launch_ctx(p["id"]))

    @app.get("/app/runs/{rid}/live", response_class=HTMLResponse)
    def app_run_live(request: Request, rid: int):
        """Full-body live view of a run (the classic /runs/{id}/ page in the design system)."""
        r = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        if not r:
            raise HTTPException(404, "Run not found")
        p = project_or_404(r["project_id"])
        apk = db.one("SELECT * FROM apks WHERE id=?", (r["apk_id"],)) if r["apk_id"] else None
        suite = db.one("SELECT * FROM suites WHERE id=?", (r["suite_id"],)) if r["suite_id"] else None
        status_map = {k: {"text": v[1], "fill": v[3], "word": v[4]} for k, v in STATUS.items()}
        return render(request, "run_live.html", p, "runs", run=enrich_run(r), apk=apk, suite=suite,
                      status_map=status_map)

    @app.get("/app/runs/{rid}", response_class=HTMLResponse)
    def app_run(request: Request, rid: int, exec: int = 0, live: int = 0):
        r = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        if not r:
            raise HTTPException(404, "Run not found")
        p = project_or_404(r["project_id"])
        run = enrich_run(r)
        has_running = any(kind(x["status"]) == "running" for x in run["items"])
        for it in run["items"]:
            it["kind"] = kind(it["status"])
            if run["kind"] in ("running",) and not has_running and it["kind"] == "pending" and it is next(
                    (x for x in run["items"] if kind(x["status"]) == "pending"), None):
                it["kind"] = "running"
            it["report"] = report_url(rid, it["position"], it["run_dir"])
            it["video"] = artifact(it["run_dir"], "recording.mp4")
        apk = db.one("SELECT * FROM apks WHERE id=?", (r["apk_id"],)) if r["apk_id"] else None
        suite = db.one("SELECT * FROM suites WHERE id=?", (r["suite_id"],)) if r["suite_id"] else None
        prev = db.one("SELECT * FROM runs WHERE project_id=? AND id<? AND COALESCE(suite_id,-1)=COALESCE(?,-1) "
                      "ORDER BY id DESC LIMIT 1", (p["id"], rid, r["suite_id"]))
        open_exec = next((it for it in run["items"] if it["position"] == exec), None)
        failing_ids = [it["case_id"] for it in run["items"] if it["kind"] in ("failed", "error") and it["case_id"]]
        return render(request, "run_detail.html", p, "runs", run=run, apk=apk, suite=suite, prev=prev,
                      open_exec=open_exec, failing_ids=failing_ids, show_live=bool(live) and not open_exec,
                      **launch_ctx(p["id"]))
