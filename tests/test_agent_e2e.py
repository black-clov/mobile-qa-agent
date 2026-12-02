"""Agent loop + runner + report + replay against a fake two-screen device."""
import json
from pathlib import Path

import pytest
import yaml
from conftest import make_png

import mqa.runner as runner
from mqa.llm import LLMClient, Usage
from mqa.models import load_test

NODE = ('<node text="{text}" resource-id="{rid}" class="android.widget.TextView" content-desc="" '
        'clickable="true" checkable="false" bounds="{b}" />')


def xml(*nodes):
    return "<?xml version='1.0'?><hierarchy rotation=\"0\">" + "".join(nodes) + "</hierarchy>"


class FakeDevice:
    """'home' shows a Settings icon; tapping it opens 'settings'; back returns home."""

    def __init__(self, settings_label="Settings", settings_id="launcher:id/settings"):
        self.serial = "fake-1"
        self.state = "home"
        self.label, self.rid = settings_label, settings_id
        self.taps = []
        self.typed = []

    def screenshot(self):
        return make_png(1080, 2400, (255, 255, 255) if self.state == "home" else (40, 40, 40))

    def ui_dump(self):
        if self.state == "home":
            return xml(NODE.format(text=self.label, rid=self.rid, b="[100,1000][300,1200]"),
                       NODE.format(text="Clock", rid="launcher:id/clock", b="[700,1000][900,1200]"))
        return xml(NODE.format(text="Network &amp; internet", rid="android:id/title", b="[0,600][1080,800]"))

    def tap(self, x, y):
        self.taps.append((x, y))
        if self.state == "home" and 100 <= x <= 300 and 1000 <= y <= 1200:
            self.state = "settings"

    def press_back(self):
        self.state = "home"

    def type_text(self, t):
        self.typed.append(t)

    def press_enter(self): ...
    def swipe(self, *a): ...
    def press_home(self): self.state = "home"
    def collapse_panels(self): ...
    def clear_text(self, n): self.cleared = getattr(self, "cleared", []) + [n]
    def install_apk(self, p): ...
    def launch_app(self, p): ...
    def stop_app(self, p): ...
    def clear_app_data(self, p): ...
    def start_recording(self, path): ...
    def stop_recording(self): return None


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = 0

    def complete(self, system, user_text, image_png):
        self.calls += 1
        return self.replies.pop(0), Usage(1000, 50, 0.005)


@pytest.fixture
def test_file(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    p = tmp_path / "open_settings.yaml"
    p.write_text("name: open settings\nsteps: Open Settings and go back to home\nmax_steps: 8\n")
    return load_test(p)


TAP = '{"type":"tap","element_index":0,"reason":"open Settings"}'
BACK = '{"type":"back","reason":"return home"}'
DONE = '{"type":"done","verdict":"Home screen is visible again"}'


def test_ai_run_then_replay_then_self_heal(test_file, tmp_path):
    # Run 1: pure AI.
    dev = FakeDevice()
    p1 = ScriptedProvider([TAP, BACK, DONE])
    r1 = runner.run_one(dev, test_file, LLMClient(p1), "claude-opus-5-5")
    assert r1.status == "passed", r1.verdict
    assert p1.calls == 3 and r1.input_tokens == 3000 and r1.replayed_steps == 0
    run_dir = Path(r1.run_dir)
    for f in ("report.html", "results.json", "step_01/screenshot.png", "step_01/elements.txt", "step_01/action.json"):
        assert (run_dir / f).exists(), f
    assert json.loads((run_dir / "step_01" / "action.json").read_text())["reason"] == "open Settings"
    assert json.loads((run_dir / "results.json").read_text())["status"] == "passed"
    html = (run_dir / "report.html").read_text(encoding="utf-8")
    assert "PASSED" in html and "Home screen is visible again" in html
    # Step 1 tapped element [0] (Settings): its list is in the report, folded, with that line highlighted.
    assert r1.steps[0].target == 0 and r1.steps[1].target is None
    assert "Screen elements (" in html and "acted on [0]" in html
    assert '<li class="picked"><span class="tick">&#10003;</span>[0]' in html
    assert "<details class=\"els\" open" not in html   # passed: all lists closed

    replay_file = tmp_path / "open_settings.replay.yaml"
    script = yaml.safe_load(replay_file.read_text())
    assert len(script["steps"]) == 2
    assert script["steps"][0]["target"]["resource_id"] == "launcher:id/settings"

    # Run 2: replay the two recorded steps, then one AI call to confirm the goal.
    p2 = ScriptedProvider([DONE])
    r2 = runner.run_one(FakeDevice(), test_file, LLMClient(p2), "claude-opus-5-5")
    assert r2.status == "passed" and p2.calls == 1
    assert [s.mode for s in r2.steps] == ["replay", "replay", "ai"]
    assert r2.total_tokens == 1050
    assert "REPLAY" in Path(r2.run_dir, "report.html").read_text(encoding="utf-8")

    # Run 3: the app changed (new id and label) -> replay cannot find the element -> AI takes over.
    p3 = ScriptedProvider([TAP, BACK, DONE])
    r3 = runner.run_one(FakeDevice("Preferences", "launcher:id/prefs"), test_file, LLMClient(p3), "m")
    assert r3.status == "passed" and p3.calls == 3
    assert r3.steps[0].mode == "ai" and "switched to AI" in r3.steps[0].note
    healed = yaml.safe_load(replay_file.read_text())
    assert healed["steps"][0]["target"]["resource_id"] == "launcher:id/prefs"


def test_goal_change_invalidates_replay(test_file, tmp_path):
    runner.run_one(FakeDevice(), test_file, LLMClient(ScriptedProvider([TAP, BACK, DONE])), "m")
    test_file.steps = "Open Settings, check Network, go back"
    p = ScriptedProvider([TAP, BACK, DONE])
    r = runner.run_one(FakeDevice(), test_file, LLMClient(p), "m")
    assert p.calls == 3 and r.replayed_steps == 0


def test_fail_verdict_and_no_replay_saved(test_file, tmp_path):
    p = ScriptedProvider(['{"type":"fail","verdict":"Welcome text missing"}'])
    r = runner.run_one(FakeDevice(), test_file, LLMClient(p), "m")
    assert r.status == "failed" and "Welcome" in r.verdict
    assert not (tmp_path / "open_settings.replay.yaml").exists()
    html = Path(r.run_dir, "report.html").read_text(encoding="utf-8")
    assert '<details class="els" open>' in html   # failed: the last step's list is opened


def test_stuck_detection(test_file):
    tap_nothing = '{"type":"tap","x":5,"y":400,"reason":"try"}'
    p = ScriptedProvider([tap_nothing] * 10)
    r = runner.run_one(FakeDevice(), test_file, LLMClient(p), "m")
    assert r.status == "failed" and "No progress" in r.verdict
    assert p.calls == 3


def test_max_steps(test_file):
    test_file.max_steps = 3
    p = ScriptedProvider(['{"type":"wait","reason":"loading"}'] * 3)
    r = runner.run_one(FakeDevice(), test_file, LLMClient(p), "m")
    assert r.status == "failed" and "max_steps" in r.verdict and len(r.steps) == 3


def test_invalid_index_is_reported_not_crashed(test_file):
    p = ScriptedProvider(['{"type":"tap","element_index":99}', TAP, BACK, DONE])
    r = runner.run_one(FakeDevice(), test_file, LLMClient(p), "m")
    assert r.status == "passed" and "invalid action" in r.steps[0].description


def test_coordinates_scaled_back(test_file):
    dev = FakeDevice()
    scale = 1024 / 2400
    tap_xy = '{"type":"tap","x":%f,"y":%f}' % (200 * scale, 1100 * scale)
    runner.run_one(dev, test_file, LLMClient(ScriptedProvider([tap_xy, BACK, DONE])), "m")
    assert dev.taps[0] == (200, 1100)


def test_swipe_direction_is_finger_direction(test_file):
    dev = FakeDevice()
    swipes = []
    dev.swipe = lambda *a: swipes.append(a)
    p = ScriptedProvider(['{"type":"swipe","direction":"up"}', '{"type":"swipe","direction":"left"}', DONE])
    runner.run_one(dev, test_file, LLMClient(p), "m")
    (x1, y1, x2, y2, _), (lx1, _, lx2, _, _) = swipes
    assert y2 < y1 and x1 == x2      # "up": finger moves up (opens app drawer / scrolls list down)
    assert lx2 < lx1                 # "left": finger moves left


def test_env_vars_expanded_and_kept_off_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setenv("MQA_T_PASS", "S3cret!pw")
    p = tmp_path / "login.yaml"
    p.write_text("name: login\nsteps: Type ${MQA_T_PASS} into the field\nmax_steps: 5\n")
    spec = load_test(p)
    assert "S3cret!pw" in spec.steps

    typed = '{"type":"type","element_index":1,"text":"S3cret!pw","reason":"enter S3cret!pw"}'
    dev = FakeDevice(settings_label="S3cret!pw")  # the value also shows up in the UI tree
    r = runner.run_one(dev, spec, LLMClient(ScriptedProvider([typed, DONE])), "m")
    assert r.status == "passed" and dev.typed == ["S3cret!pw"]
    written = [(tmp_path / "login.replay.yaml").read_text(encoding="utf-8")]
    written += [f.read_text(encoding="utf-8") for f in Path(r.run_dir).rglob("*") if f.suffix in (".json", ".html", ".txt")]
    assert all("S3cret!pw" not in w for w in written)
    assert "${MQA_T_PASS}" in written[0]

    # Replay types the real value again.
    dev2 = FakeDevice(settings_label="S3cret!pw")
    r2 = runner.run_one(dev2, load_test(p), LLMClient(ScriptedProvider([DONE])), "m")
    assert r2.replayed_steps == 1 and dev2.typed == ["S3cret!pw"]


def test_type_replaces_existing_text(test_file):
    dev = FakeDevice()
    dev.ui_dump = lambda: xml('<node text="Casablanca" resource-id="" class="android.widget.EditText" '
                              'content-desc="" clickable="true" checkable="false" bounds="[0,500][1080,600]" />')
    p = ScriptedProvider(['{"type":"type","element_index":0,"text":"Rabat"}', DONE])
    runner.run_one(dev, test_file, LLMClient(p), "m")
    assert dev.cleared == [len("Casablanca") + 2] and dev.typed == ["Rabat"]


def test_value_from_another_test_is_redacted(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setenv("MQA_T_MAIL", "someone@mail.test")
    (tmp_path / "a.yaml").write_text("steps: log in as ${MQA_T_MAIL}\n")
    (tmp_path / "b.yaml").write_text("name: b\nsteps: open the profile\nmax_steps: 3\n")
    from mqa.models import discover_tests
    _, b = discover_tests(tmp_path)
    dev = FakeDevice(settings_label="someone@mail.test")  # shown on screen in test b
    r = runner.run_one(dev, b, LLMClient(ScriptedProvider([DONE])), "m")
    assert "someone@mail.test" not in (Path(r.run_dir) / "step_01" / "elements.txt").read_text(encoding="utf-8")


def test_long_secret_not_leaked_by_truncated_screen_keys(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RUNS_DIR", tmp_path / "runs")
    secret = "a.really.long.test.address@some-example-domain.test"  # longer than the 40-char key limit
    monkeypatch.setenv("MQA_T_LONG", secret)
    p = tmp_path / "t.yaml"
    p.write_text("name: t\nsteps: Open Settings as ${MQA_T_LONG} and go back\nmax_steps: 5\n")
    shown = "Signed in as " + secret
    runner.run_one(FakeDevice(), load_test(p), LLMClient(ScriptedProvider([TAP, BACK, DONE])), "m")
    dev = FakeDevice()
    dev.ui_dump = lambda: xml(NODE.format(text="Settings", rid="launcher:id/settings", b="[100,1000][300,1200]"),
                              NODE.format(text=shown, rid="launcher:id/acct", b="[0,100][1080,200]"))
    # Record a run whose screen shows the long secret...
    (tmp_path / "t.replay.yaml").unlink()
    runner.run_one(dev, load_test(p), LLMClient(ScriptedProvider([TAP, BACK, DONE])), "m")
    replay_text = (tmp_path / "t.replay.yaml").read_text(encoding="utf-8")
    assert secret[:15] not in replay_text and "${MQA_T_LONG}" in replay_text
    # ...and it still replays on the same screen.
    dev2 = FakeDevice()
    dev2.ui_dump = dev.ui_dump
    r = runner.run_one(dev2, load_test(p), LLMClient(ScriptedProvider([DONE])), "m")
    assert r.replayed_steps >= 1


def test_missing_env_var_is_a_clear_error(tmp_path, monkeypatch):
    monkeypatch.delenv("MQA_T_NOPE", raising=False)
    p = tmp_path / "x.yaml"
    p.write_text("steps: use ${MQA_T_NOPE}\n")
    with pytest.raises(ValueError, match="MQA_T_NOPE"):
        load_test(p)


def test_type_taps_field_first(test_file):
    dev = FakeDevice()
    p = ScriptedProvider(['{"type":"type","element_index":1,"text":"hello"}', DONE])
    runner.run_one(dev, test_file, LLMClient(p), "m")
    assert dev.taps[0] == (800, 1100) and dev.typed == ["hello"]
