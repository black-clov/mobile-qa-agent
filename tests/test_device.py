import subprocess
from unittest import mock

import pytest

from mqa import device as dev_mod
from mqa.device import AdbError, Device, escape_input_text, list_devices, pick_serial


def cp(stdout="", stderr="", rc=0):
    return subprocess.CompletedProcess(args=[], returncode=rc, stdout=stdout, stderr=stderr)


@pytest.fixture
def run():
    with mock.patch.object(dev_mod.subprocess, "run") as m:
        yield m


def test_list_devices(run):
    run.return_value = cp("List of devices attached\nemulator-5554\tdevice\nR58M\toffline\n\n")
    assert list_devices("adb") == [("emulator-5554", "device"), ("R58M", "offline")]


def test_pick_serial_errors(run):
    run.return_value = cp("List of devices attached\nR58M\toffline\n")
    with pytest.raises(AdbError, match="No online"):
        pick_serial("", "adb")
    with pytest.raises(AdbError, match="offline"):
        pick_serial("R58M", "adb")


def test_pick_serial_several(run):
    run.return_value = cp("List of devices attached\na\tdevice\nb\tdevice\n")
    with pytest.raises(AdbError, match="DEVICE_SERIAL"):
        pick_serial("", "adb")
    assert pick_serial("b", "adb") == "b"


def test_adb_missing():
    with mock.patch.object(dev_mod.subprocess, "run", side_effect=FileNotFoundError):
        with pytest.raises(AdbError, match="platform-tools"):
            list_devices("adb")


def test_timeout(run):
    run.side_effect = subprocess.TimeoutExpired("adb", 1)
    with pytest.raises(AdbError, match="Timed out"):
        Device("x", adb="adb").tap(1, 2)


def test_tap_and_swipe_commands(run):
    run.return_value = cp()
    d = Device("emulator-5554", adb="adb")
    d.tap(10.4, 20.6)
    assert run.call_args[0][0] == ["adb", "-s", "emulator-5554", "shell", "input", "tap", "10", "20"]
    d.swipe(1, 2, 3, 4, 300)
    assert run.call_args[0][0][-6:] == ["swipe", "1", "2", "3", "4", "300"]
    d.press_back()
    assert run.call_args[0][0][-1] == "KEYCODE_BACK"


def test_offline_device_error(run):
    run.return_value = cp(stderr="error: device 'x' not found", rc=1)
    with pytest.raises(AdbError, match="not available"):
        Device("x", adb="adb").press_back()


def test_screenshot_png(run):
    run.return_value = subprocess.CompletedProcess([], 0, stdout=b"\x89PNGdata", stderr=b"")
    assert Device("x", adb="adb").screenshot().startswith(b"\x89PNG")
    assert run.call_args[0][0][-3:] == ["exec-out", "screencap", "-p"]
    run.return_value = subprocess.CompletedProcess([], 0, stdout=b"garbage", stderr=b"")
    with pytest.raises(AdbError):
        Device("x", adb="adb").screenshot()


def test_screen_size_prefers_override(run):
    run.return_value = cp("Physical size: 1080x2400\nOverride size: 720x1600\n")
    assert Device("x", adb="adb").screen_size() == (720, 1600)
    run.return_value = cp("Physical size: 1080x2400\n")
    assert Device("x", adb="adb").screen_size() == (1080, 2400)


def test_escape_input_text():
    assert escape_input_text("a b") == "a%sb"
    assert escape_input_text("Test1234!") == "Test1234\\!"
    assert escape_input_text("it's (ok) & $x") == "it\\'s%s\\(ok\\)%s\\&%s\\$x"
    assert escape_input_text("test@example.com") == "test@example.com"


def test_type_text(run):
    run.return_value = cp()
    Device("x", adb="adb").type_text("hello world")
    assert run.call_args[0][0][-3:] == ["input", "text", "hello%sworld"]
    with pytest.raises(AdbError, match="ASCII"):
        Device("x", adb="adb").type_text("héllo")


def test_ui_dump_pulls_file(run):
    xml = "<?xml version='1.0'?><hierarchy rotation=\"0\"></hierarchy>"

    def fake(cmd, **kw):
        if "pull" in cmd:
            with open(cmd[-1], "w", encoding="utf-8") as f:
                f.write(xml)
        return cp("UI hierchary dumped to: /sdcard/x.xml")

    run.side_effect = fake
    assert "<hierarchy" in Device("x", adb="adb").ui_dump()


def test_ui_dump_failure(run, monkeypatch):
    monkeypatch.setattr(dev_mod.time, "sleep", lambda s: None)
    run.return_value = cp("ERROR: could not get idle state.", rc=0)
    with pytest.raises(AdbError, match="uiautomator dump failed"):
        Device("x", adb="adb").ui_dump()


def test_launch_app_not_installed(run):
    run.return_value = cp("** No activities found to run, monkey aborted.")
    with pytest.raises(AdbError, match="installed"):
        Device("x", adb="adb").launch_app("com.nope")
