"""Android device control over ADB (subprocess wrapper)."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

log = logging.getLogger("mqa.device")

DEFAULT_TIMEOUT = 30
REMOTE_DUMP = "/sdcard/mqa_window_dump.xml"
REMOTE_VIDEO = "/sdcard/mqa_recording.mp4"

# Characters the device shell would interpret; they get a backslash before them.
_SHELL_SPECIAL = set("()<>|;&*\\~\"'`$?#![]{}^")


class AdbError(RuntimeError):
    """Any ADB failure (missing binary, offline device, command error, timeout)."""


def find_adb() -> str:
    """Locate the adb binary: PATH first, then ANDROID_HOME / ANDROID_SDK_ROOT, then the default SDK path."""
    found = shutil.which("adb")
    if found:
        return found
    exe = "adb.exe" if os.name == "nt" else "adb"
    candidates = []
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var):
            candidates.append(Path(os.environ[var]) / "platform-tools" / exe)
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk" / "platform-tools" / exe)
    candidates.append(Path.home() / "Library" / "Android" / "sdk" / "platform-tools" / exe)
    candidates.append(Path.home() / "Android" / "Sdk" / "platform-tools" / exe)
    for c in candidates:
        if c.exists():
            return str(c)
    raise AdbError(
        "adb not found. Install Android SDK Platform-Tools and add the platform-tools folder to PATH "
        "(or set ANDROID_HOME), then restart the terminal."
    )


def escape_input_text(text: str) -> str:
    """Escape text for `adb shell input text`.

    Spaces become %s (input's own convention); shell-special characters get a backslash
    because adb passes the command line to the device shell.
    """
    out = []
    for ch in text:
        if ch == " ":
            out.append("%s")
        elif ch in _SHELL_SPECIAL:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


def _run(cmd: list[str], timeout: float = DEFAULT_TIMEOUT, binary: bool = False) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout, text=not binary)
    except FileNotFoundError:
        raise AdbError(f"Command not found: {cmd[0]}. Is Android platform-tools installed and on PATH?") from None
    except subprocess.TimeoutExpired:
        raise AdbError(f"Timed out after {timeout}s: {' '.join(cmd)}") from None


def list_devices(adb: str | None = None) -> list[tuple[str, str]]:
    """Return [(serial, state)] from `adb devices`, e.g. ('emulator-5554', 'device')."""
    adb = adb or find_adb()
    res = _run([adb, "devices"])
    if res.returncode != 0:
        raise AdbError(f"adb devices failed: {res.stderr.strip()}")
    devices = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1]))
    return devices


def pick_serial(preferred: str = "", adb: str | None = None) -> str:
    """Choose the device to use: `preferred` if given, else the only online device."""
    devices = list_devices(adb)
    online = [s for s, state in devices if state == "device"]
    if preferred:
        state = dict(devices).get(preferred)
        if state is None:
            raise AdbError(f"Device {preferred} not found. Connected: {devices or 'none'}")
        if state != "device":
            raise AdbError(f"Device {preferred} is '{state}'. Wait for boot, or run `adb kill-server` then `adb start-server`.")
        return preferred
    if not online:
        hint = f" (found: {devices})" if devices else ""
        raise AdbError(f"No online Android device{hint}. Start an emulator and check `adb devices`.")
    if len(online) > 1:
        raise AdbError(f"Several devices online ({online}); set DEVICE_SERIAL in .env to choose one.")
    return online[0]


class Device:
    def __init__(self, serial: str, adb: str | None = None, timeout: float = DEFAULT_TIMEOUT):
        self.serial = serial
        self.adb = adb or find_adb()
        self.timeout = timeout
        self._recorder: subprocess.Popen | None = None
        self._recording_path: Path | None = None

    # -- low level ---------------------------------------------------------
    def _adb(self, *args: str, timeout: float | None = None, binary: bool = False, check: bool = True):
        res = _run([self.adb, "-s", self.serial, *args], timeout=timeout or self.timeout, binary=binary)
        if check and res.returncode != 0:
            err = res.stderr.decode(errors="replace") if binary else res.stderr
            err = (err or "").strip()
            if "not found" in err or "offline" in err or "unauthorized" in err:
                raise AdbError(f"Device {self.serial} is not available ({err}). Check `adb devices`.")
            raise AdbError(f"adb {' '.join(args)} failed: {err}")
        return res

    def shell(self, *args: str, timeout: float | None = None) -> str:
        return self._adb("shell", *args, timeout=timeout).stdout

    # -- API ---------------------------------------------------------------
    def list_devices(self) -> list[tuple[str, str]]:
        return list_devices(self.adb)

    def install_apk(self, path: str | Path) -> None:
        path = Path(path)
        if not path.exists():
            raise AdbError(f"APK not found: {path}")
        res = self._adb("install", "-r", "-g", str(path), timeout=300)
        if "Success" not in res.stdout:
            raise AdbError(f"APK install failed: {res.stdout.strip()} {res.stderr.strip()}")

    def launch_app(self, package: str) -> None:
        out = self.shell("monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1")
        if "No activities found" in out or "monkey aborted" in out:
            raise AdbError(f"Could not launch {package}: is it installed? ({out.strip()})")
        self.wait_for_foreground(package)

    def wait_for_foreground(self, package: str, timeout: float = 15.0) -> bool:
        """Poll until the package owns the focused window (first launch after install can be slow)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                focus = [l for l in self.shell("dumpsys", "window").splitlines() if "mCurrentFocus" in l]
            except AdbError:
                focus = []
            if any(package in l for l in focus):
                time.sleep(1.0)  # let the first frame render
                return True
            time.sleep(0.5)
        log.warning("%s did not reach the foreground within %.0fs", package, timeout)
        return False

    def stop_app(self, package: str) -> None:
        self.shell("am", "force-stop", package)

    def clear_app_data(self, package: str) -> None:
        self.shell("pm", "clear", package)

    def screenshot(self) -> bytes:
        data = self._adb("exec-out", "screencap", "-p", binary=True).stdout
        if not data.startswith(b"\x89PNG"):
            raise AdbError("screencap did not return a PNG (is the screen locked or the device booting?)")
        return data

    def ui_dump(self, retries: int = 2) -> str:
        """Dump the UI hierarchy XML. Retries because dumps fail while the screen animates."""
        last_err = ""
        for attempt in range(retries + 1):
            res = self._adb("shell", "uiautomator", "dump", REMOTE_DUMP, check=False, timeout=20)
            if res.returncode == 0 and "ERROR" not in (res.stdout + res.stderr):
                with tempfile.TemporaryDirectory() as tmp:
                    local = Path(tmp) / "dump.xml"
                    self._adb("pull", REMOTE_DUMP, str(local))
                    xml = local.read_text(encoding="utf-8", errors="replace")
                if "<hierarchy" in xml:
                    return xml
                last_err = "empty dump"
            else:
                last_err = (res.stdout + res.stderr).strip()
            if attempt < retries:
                time.sleep(1)
        raise AdbError(f"uiautomator dump failed: {last_err}")

    def tap(self, x: int, y: int) -> None:
        self.shell("input", "tap", str(int(x)), str(int(y)))

    def type_text(self, text: str) -> None:
        if not text:
            return
        if any(ord(c) > 127 for c in text):
            raise AdbError("adb `input text` only supports ASCII characters")
        # Long strings are sent in chunks; `input text` can drop characters otherwise.
        for i in range(0, len(text), 40):
            self.shell("input", "text", escape_input_text(text[i:i + 40]))

    def swipe(self, x1: int, y1: int, x2: int, y2: int, ms: int = 300) -> None:
        self.shell("input", "swipe", *(str(int(v)) for v in (x1, y1, x2, y2, ms)))

    def press_back(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_BACK")

    def press_home(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_HOME")

    def clear_text(self, n: int) -> None:
        """Delete up to n characters of the focused field: cursor to the end, then n backspaces."""
        n = max(0, min(n, 200))
        self.shell("input", "keyevent", "KEYCODE_MOVE_END")
        if n:
            self.shell("input", "keyevent", *(["KEYCODE_DEL"] * n))

    def collapse_panels(self) -> None:
        """Close the notification / Quick Settings shade if a previous test left it open."""
        try:
            self.shell("cmd", "statusbar", "collapse")
        except AdbError:
            pass

    def press_enter(self) -> None:
        self.shell("input", "keyevent", "KEYCODE_ENTER")

    def screen_size(self) -> tuple[int, int]:
        out = self.shell("wm", "size")
        override = re.search(r"Override size:\s*(\d+)x(\d+)", out)
        physical = re.search(r"Physical size:\s*(\d+)x(\d+)", out)
        m = override or physical
        if not m:
            raise AdbError(f"Could not read screen size from: {out.strip()}")
        return int(m.group(1)), int(m.group(2))

    def start_recording(self, path: str | Path, time_limit: int = 180) -> None:
        """Start screenrecord on the device (Android caps one recording at 180s)."""
        if self._recorder:
            return
        self._recording_path = Path(path)
        self._adb("shell", "rm", "-f", REMOTE_VIDEO, check=False)
        self._recorder = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", "screenrecord", "--time-limit", str(time_limit), REMOTE_VIDEO],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop_recording(self) -> Path | None:
        """Stop the recording cleanly (SIGINT on the device) and pull the mp4."""
        if not self._recorder:
            return None
        try:
            self._adb("shell", "pkill", "-INT", "screenrecord", check=False)
            try:
                self._recorder.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._recorder.kill()
            time.sleep(1)  # let the device finish writing the file
            assert self._recording_path is not None
            self._recording_path.parent.mkdir(parents=True, exist_ok=True)
            res = self._adb("pull", REMOTE_VIDEO, str(self._recording_path), check=False, timeout=120)
            return self._recording_path if res.returncode == 0 and self._recording_path.exists() else None
        finally:
            self._recorder = None
