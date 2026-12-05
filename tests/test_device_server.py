from mqa.device import Device, server_args


def test_server_args():
    assert server_args("") == []
    assert server_args("host.docker.internal:5037") == ["-H", "host.docker.internal", "-P", "5037"]
    assert server_args("myhost") == ["-H", "myhost", "-P", "5037"]


def test_device_uses_remote_server_in_every_command():
    d = Device("emulator-5554", adb="adb", server="h:5038")
    assert d._base == ["adb", "-H", "h", "-P", "5038"]
    assert Device("x", adb="adb")._base == ["adb"]


def test_only_safe_commands_are_retried():
    from mqa.device import _safe_to_retry
    assert _safe_to_retry(("shell", "am", "force-stop", "x"))
    assert _safe_to_retry(("exec-out", "screencap", "-p"))
    assert not _safe_to_retry(("shell", "input", "tap", "1", "2"))
    assert not _safe_to_retry(("shell", "input", "keyevent", "KEYCODE_DEL"))


def test_remote_server_doubles_the_default_timeout():
    from mqa.device import DEFAULT_TIMEOUT
    assert Device("x", adb="adb", server="h:5037").timeout == DEFAULT_TIMEOUT * 2
    assert Device("x", adb="adb").timeout == DEFAULT_TIMEOUT


def test_swipe_closes_the_keyboard_first():
    calls = []
    d = Device("x", adb="adb")
    d.shell = lambda *a, **k: (calls.append(a), "mInputShown=true" if a[0] == "dumpsys" and len(calls) == 1 else "")[1]
    d.swipe(1, 2, 3, 4)
    assert calls[0][0] == "dumpsys" and calls[1] == ("input", "keyevent", "KEYCODE_BACK") and calls[-1][1] == "swipe"


def test_tap_closes_keyboard_only_when_target_is_under_it():
    for y, expect_back in ((2560, True), (1200, False)):
        calls = []
        d = Device("x", adb="adb")
        d._size = (1344, 2992)
        def shell(*a, **k):
            calls.append(a)
            if a[:2] == ("dumpsys", "input_method"):
                return "mInputShown=true" if not any(c == ("input", "keyevent", "KEYCODE_BACK") for c in calls) else ""
            if a[:2] == ("dumpsys", "window"):
                return "Window{1 u0 InputMethod}:\n    touchable region=SkRegion((0,1800,1344,2992))\n"
            return ""
        d.shell = shell
        d.tap(672, y)
        assert (("input", "keyevent", "KEYCODE_BACK") in calls) is expect_back
        assert calls[-1] == ("input", "tap", "672", str(y))
