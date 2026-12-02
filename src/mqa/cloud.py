"""Genymotion SaaS cloud devices via the official `gmsaas` CLI.

Auth via the GENYMOTION_API_TOKEN env var. Commands used (gmsaas 1.16): `config set android-sdk-path`, `recipes list`,
`instances start RECIPE_UUID NAME --max-run-duration N`, `instances adbconnect UUID`,
`instances stop UUID`, `instances list`, all with the global `--format json`.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .config import CLOUD_KEYS, Settings
from .device import find_adb

log = logging.getLogger("mqa.cloud")
_UUID_LEN = 36


class CloudError(RuntimeError):
    pass


def find_gmsaas() -> str:
    found = shutil.which("gmsaas")
    if found:
        return found
    scripts = Path(sys.executable).parent
    for name in ("gmsaas.exe", "gmsaas"):
        if (scripts / name).exists():
            return str(scripts / name)
    raise CloudError("gmsaas not found. Install it with: pip install gmsaas  (or pip install -e \".[cloud]\")")


class Gmsaas:
    def __init__(self, token: str, timeout: float = 600):
        self.bin = find_gmsaas()
        self.token = token
        self.timeout = timeout
        self._sdk_ready = False

    def run(self, *args: str, timeout: float | None = None, as_json: bool = True, retries: int = 3):
        """Run gmsaas. Network failures (gmsaas REQUEST_ERROR, e.g. "SSL failed") are retried with backoff;
        pass retries=0 for commands that must not run twice (instances start)."""
        for attempt in range(retries + 1):
            try:
                return self._run_once(*args, timeout=timeout, as_json=as_json)
            except CloudError as e:
                if attempt >= retries or not _is_network_error(str(e)):
                    raise
                wait_s = 3 * 2 ** attempt
                log.warning("gmsaas network error (%s); retrying in %ss", str(e)[:120], wait_s)
                print(f"  Genymotion: network error, retrying in {wait_s}s...")
                time.sleep(wait_s)

    def _run_once(self, *args: str, timeout: float | None = None, as_json: bool = True):
        if not self._sdk_ready and args[:1] != ("config",):
            self.setup()  # every gmsaas command except `config` needs the Android SDK path
        cmd = [self.bin, *(["--format", "json"] if as_json else []), *args]
        env = {**os.environ, "GENYMOTION_API_TOKEN": self.token} if self.token else None
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout or self.timeout, env=env)
        except subprocess.TimeoutExpired:
            raise CloudError(f"gmsaas timed out: {' '.join(args)}") from None
        if res.returncode != 0:
            msg = res.stderr.strip() or res.stdout.strip()
            try:  # JSON errors look like {"error": {"message": ...}, "exit_code_desc": "REQUEST_ERROR"}
                data = json.loads(msg)
                msg = data.get("error", {}).get("message", msg)
                if data.get("exit_code_desc") == "REQUEST_ERROR":
                    msg += " [REQUEST_ERROR]"
            except (json.JSONDecodeError, AttributeError):
                pass
            raise CloudError(f"gmsaas {' '.join(args)} failed: {msg}")
        if not as_json:
            return res.stdout
        try:
            return json.loads(res.stdout or "{}")
        except json.JSONDecodeError:
            raise CloudError(f"Unexpected gmsaas output: {res.stdout[:300]}") from None

    def setup(self) -> None:
        """Point gmsaas at the Android SDK that holds our adb.

        Authentication uses the GENYMOTION_API_TOKEN environment variable (set in run()),
        so the token never appears on a command line.
        """
        sdk = Path(find_adb()).resolve().parent.parent  # .../platform-tools/adb -> SDK root
        self.run("config", "set", "android-sdk-path", str(sdk))
        self._sdk_ready = True

    def resolve_recipe(self, recipe: str) -> str:
        if len(recipe) == _UUID_LEN and recipe.count("-") == 4:
            return recipe
        recipes = self.run("recipes", "list").get("recipes", [])
        exact = [r for r in recipes if r.get("name", "").lower() == recipe.lower()]
        partial = [r for r in recipes if recipe.lower() in r.get("name", "").lower()]
        matches = exact or partial
        if not matches:
            raise CloudError(f"No Genymotion recipe named '{recipe}'. Run `gmsaas recipes list` to see the names.")
        if len(matches) > 1 and not exact:
            names = ", ".join(r["name"] for r in matches[:8])
            raise CloudError(f"Recipe '{recipe}' is ambiguous ({names}). Use the full name or its UUID.")
        return matches[0]["uuid"]

    def start(self, recipe_uuid: str, name: str, max_minutes: int, attempts: int = 3) -> dict:
        """Start an instance. Never blindly re-runs `instances start` (that could create two billed devices):
        after a network error it first looks for an instance with our unique name and reuses it."""
        for attempt in range(attempts):
            try:
                return self.run("instances", "start", recipe_uuid, name, "--max-run-duration", str(max_minutes),
                                retries=0)["instance"]
            except CloudError as e:
                if not _is_network_error(str(e)) or attempt == attempts - 1:
                    raise
                time.sleep(5)
                existing = [i for i in self.list_instances()
                            if i.get("name") == name and i.get("state") not in ("DELETED", "DELETING")]
                if existing:
                    print("  Genymotion: the device was created despite the network error; using it.")
                    return existing[0]
                print("  Genymotion: network error while starting; trying again...")
        raise CloudError("unreachable")

    def wait_online(self, uuid: str, timeout: float = 420, poll: float = 5) -> dict:
        """Wait until the instance reports state ONLINE. `instances start` normally returns once the
        device is up, but an instance reused after a network error may still be booting."""
        deadline = time.monotonic() + timeout
        state = "unknown"
        while time.monotonic() < deadline:
            inst = next((i for i in self.list_instances() if i.get("uuid") == uuid), None)
            state = (inst or {}).get("state", "MISSING")
            if state == "ONLINE":
                return inst  # type: ignore[return-value]
            if state in ("DELETED", "DELETING", "ERROR", "MISSING", "RECYCLED"):
                raise CloudError(f"Genymotion instance {uuid} is {state}; it cannot be used")
            print(f"  Genymotion: device is {state.lower()}, waiting...")
            time.sleep(poll)
        raise CloudError(f"Genymotion instance {uuid} was not online after {int(timeout)} s (last state {state})")

    def adbconnect(self, uuid: str, attempts: int = 4) -> str:
        for attempt in range(attempts):
            try:
                inst = self.run("instances", "adbconnect", uuid, timeout=180)["instance"]
                break
            except CloudError as e:
                if "not started yet" not in str(e).lower() or attempt == attempts - 1:
                    raise
                print("  Genymotion: device not ready for ADB yet, retrying...")
                time.sleep(10)
        serial = inst.get("adb_serial") or ""
        if not serial or serial == "0":
            raise CloudError(f"adbconnect returned no ADB serial: {inst}")
        return serial

    def stop(self, uuid: str) -> None:
        self.run("instances", "stop", uuid, timeout=300)

    def list_instances(self) -> list[dict]:
        return self.run("instances", "list").get("instances", [])


@contextmanager
def cloud_device(settings: Settings, max_minutes: int = 15) -> Iterator[tuple[str, threading.Event]]:
    """Start a Genymotion instance, yield (adb_serial, expired_event), ALWAYS stop it afterwards.

    Two safety nets: gmsaas `--max-run-duration` (server side, +1 min of slack) and a local
    timer that stops the instance after `max_minutes` and sets `expired_event`.
    """
    settings.require(CLOUD_KEYS)
    gm = Gmsaas(settings.genymotion_api_token)
    gm.setup()
    recipe_uuid = gm.resolve_recipe(settings.genymotion_recipe)
    name = "mqa-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    print(f"Starting Genymotion instance '{name}' (recipe {settings.genymotion_recipe}); this takes a minute...")

    uuid: str | None = None
    started = time.monotonic()
    expired = threading.Event()
    stopped = threading.Lock()
    done = {"stopped": False}

    def stop_instance(reason: str) -> None:
        with stopped:
            if done["stopped"] or not uuid:
                return
            print(f"Stopping Genymotion instance {uuid} ({reason})...")
            try:
                gm.stop(uuid)
                done["stopped"] = True
            except CloudError as e:
                print(f"WARNING: could not stop instance {uuid}: {e}\n"
                      "Run `mqa cloud-stop-all` and check the Genymotion web console!", file=sys.stderr)

    def on_timeout() -> None:
        expired.set()
        stop_instance(f"--max-minutes {max_minutes} reached")

    timer = threading.Timer(max_minutes * 60, on_timeout)
    timer.daemon = True
    try:
        try:
            inst = gm.start(recipe_uuid, name, max_minutes + 1)
        except KeyboardInterrupt:
            # The start call may have created the instance before we got its UUID.
            _stop_by_name(gm, name)
            raise
        except CloudError:
            _stop_by_name(gm, name)
            raise
        uuid = inst["uuid"]
        timer.start()
        if inst.get("state") != "ONLINE":
            gm.wait_online(uuid)
        serial = gm.adbconnect(uuid)
        print(f"Cloud device ready: {serial}")
        yield serial, expired
    finally:
        timer.cancel()
        if uuid:
            stop_instance("run finished")
        minutes = (time.monotonic() - started) / 60
        print(f"Genymotion device time: {minutes:.1f} min")


def _is_network_error(msg: str) -> bool:
    m = msg.lower()
    return any(s in m for s in ("[request_error]", "ssl failed", "timed out", "connection", "temporarily unavailable"))


def _stop_by_name(gm: Gmsaas, name: str) -> None:
    try:
        for inst in gm.list_instances():
            if inst.get("name") == name:
                gm.stop(inst["uuid"])
    except CloudError as e:
        print(f"WARNING: cleanup failed ({e}). Run `mqa cloud-stop-all`.", file=sys.stderr)


def stop_all(settings: Settings) -> list[str]:
    settings.require(("GENYMOTION_API_TOKEN",))
    gm = Gmsaas(settings.genymotion_api_token)
    stopped = []
    for inst in gm.list_instances():
        if inst.get("state") not in ("DELETED", "DELETING"):
            gm.stop(inst["uuid"])
            stopped.append(f"{inst.get('name')} ({inst['uuid']})")
    return stopped
