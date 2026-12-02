"""Genymotion wrapper: SDK setup, network retries, and never starting two devices (gmsaas is faked)."""
import json
import subprocess

import pytest

import mqa.cloud as cloud
from mqa.cloud import CloudError, Gmsaas

SSL_FAIL = json.dumps({"error": {"message": "Error: SSL failed"}, "exit_code": 15, "exit_code_desc": "REQUEST_ERROR"})


class FakeGmsaas:
    """Scripted gmsaas: maps the command (without --format json) to a queue of (returncode, stdout)."""

    def __init__(self, script):
        self.script = {k: list(v) for k, v in script.items()}
        self.calls = []

    def __call__(self, cmd, **kw):
        args = [a for a in cmd[1:] if a not in ("--format", "json")]
        key = " ".join(args[:2])
        self.calls.append(key)
        queue = self.script.get(key, [(0, "{}")])
        code, out = queue.pop(0) if len(queue) > 1 else queue[0]
        return subprocess.CompletedProcess(cmd, code, stdout=out if code == 0 else "", stderr=out if code else "")


@pytest.fixture
def gm(monkeypatch):
    monkeypatch.setattr(cloud, "find_gmsaas", lambda: "gmsaas")
    monkeypatch.setattr(cloud, "find_adb", lambda: "C:/sdk/platform-tools/adb.exe")
    monkeypatch.setattr(cloud.time, "sleep", lambda s: None)
    return Gmsaas("tok")


def test_sdk_path_set_before_first_command(gm, monkeypatch):
    fake = FakeGmsaas({"instances list": [(0, '{"instances": []}')]})
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    assert gm.list_instances() == []
    assert fake.calls == ["config set", "instances list"]
    gm.list_instances()
    assert fake.calls.count("config set") == 1


def test_network_errors_are_retried(gm, monkeypatch):
    fake = FakeGmsaas({"instances list": [(15, SSL_FAIL), (15, SSL_FAIL), (0, '{"instances": [{"uuid": "u1"}]}')]})
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    assert gm.list_instances() == [{"uuid": "u1"}]
    assert fake.calls.count("instances list") == 3


def test_other_errors_are_not_retried(gm, monkeypatch):
    bad = json.dumps({"error": {"message": "Invalid token"}, "exit_code_desc": "AUTH_ERROR"})
    fake = FakeGmsaas({"recipes list": [(1, bad)]})
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    with pytest.raises(CloudError, match="Invalid token"):
        gm.run("recipes", "list")
    assert fake.calls.count("recipes list") == 1


def test_start_reuses_instance_created_despite_network_error(gm, monkeypatch):
    fake = FakeGmsaas({
        "instances start": [(15, SSL_FAIL)],
        "instances list": [(0, json.dumps({"instances": [{"uuid": "u9", "name": "mqa-x", "state": "BOOTING"}]}))],
    })
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    inst = gm.start("recipe", "mqa-x", 11)
    assert inst["uuid"] == "u9" and fake.calls.count("instances start") == 1


def test_wait_online_then_adbconnect_retries_not_started(gm, monkeypatch):
    listing = lambda state: (0, json.dumps({"instances": [{"uuid": "u5", "state": state}]}))  # noqa: E731
    fake = FakeGmsaas({
        "instances list": [listing("BOOTING"), listing("BOOTING"), listing("ONLINE")],
        "instances adbconnect": [(1, json.dumps({"error": {"message": "Error: instance 'u5' is not started yet."}})),
                                 (0, json.dumps({"instance": {"uuid": "u5", "adb_serial": "localhost:5555"}}))],
    })
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    assert gm.wait_online("u5")["state"] == "ONLINE"
    assert fake.calls.count("instances list") == 3
    assert gm.adbconnect("u5") == "localhost:5555"
    assert fake.calls.count("instances adbconnect") == 2


def test_wait_online_gives_up_on_dead_instance(gm, monkeypatch):
    fake = FakeGmsaas({"instances list": [(0, json.dumps({"instances": [{"uuid": "u6", "state": "ERROR"}]}))]})
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    with pytest.raises(CloudError, match="ERROR"):
        gm.wait_online("u6")


def test_start_retries_only_when_no_instance_exists(gm, monkeypatch):
    fake = FakeGmsaas({
        "instances start": [(15, SSL_FAIL), (0, json.dumps({"instance": {"uuid": "u2", "name": "mqa-y"}}))],
        "instances list": [(0, '{"instances": []}')],
    })
    monkeypatch.setattr(cloud.subprocess, "run", fake)
    assert gm.start("recipe", "mqa-y", 11)["uuid"] == "u2"
    assert fake.calls.count("instances start") == 2
