"""Run YAML tests on a device and produce reports."""
from __future__ import annotations

import logging
import re
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterator, Optional

from .agent import run_test
from .config import Settings
from .device import AdbError, Device, pick_serial
from .llm import LLMClient, make_provider
from .models import StepRecord, TestResult, TestSpec
from .replay import load_replay, save_replay
from .report import write_report

log = logging.getLogger("mqa.runner")
RUNS_DIR = Path("runs")


def _slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", name).strip("-")[:60] or "test"


@contextmanager
def acquire_device(settings: Settings, max_minutes: int = 15) -> Iterator[tuple[Device, Optional[threading.Event]]]:
    """Yield a ready Device: the local emulator, or a Genymotion cloud instance."""
    if settings.device_mode == "genymotion":
        from .cloud import cloud_device

        with cloud_device(settings, max_minutes) as (serial, expired):
            yield Device(serial), expired
    else:
        yield Device(pick_serial(settings.device_serial)), None


def prepare_app(device: Device, test: TestSpec) -> None:
    device.collapse_panels()
    if test.app.apk:
        print(f"  Installing {Path(test.app.apk).name}...")
        device.install_apk(test.app.apk)
    if test.app.package:
        device.stop_app(test.app.package)
        if test.clear_data:
            device.clear_app_data(test.app.package)
        device.launch_app(test.app.package)
    else:
        device.press_home()


def run_one(
    device: Device,
    test: TestSpec,
    llm: Optional[LLMClient],
    model_name: str = "",
    use_replay: bool = True,
    expired: Optional[threading.Event] = None,
    on_step: Optional[Callable[[StepRecord], None]] = None,
) -> TestResult:
    run_dir = RUNS_DIR / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{_slug(test.name)}"
    safe_goal = test.redact(test.steps)  # ${VAR} placeholders, never the real values
    replay = load_replay(test.replay_path, safe_goal) if use_replay else None
    if replay:
        print(f"  Replay script found ({len(replay.steps)} steps); AI takes over if the app changed.")
    try:
        prepare_app(device, test)
    except AdbError as e:
        result = TestResult(name=test.name, status="error", verdict=f"Setup failed: {e}", run_dir=str(run_dir),
                            device=device.serial, model=model_name, goal=safe_goal,
                            test_file=str(test.path) if test.path else None)
        write_report(result)
        return result

    should_stop = (lambda: "Cloud time limit (--max-minutes) reached" if expired.is_set() else None) if expired else None
    result, recorded = run_test(device, test, llm, run_dir, replay=replay, model_name=model_name,
                                on_step=on_step, should_stop=should_stop)
    write_report(result)
    if result.status == "passed" and test.replay_path and recorded:
        save_replay(test.replay_path, test.name, safe_goal, recorded)
    return result


def run_tests(
    tests: list[TestSpec],
    settings: Settings,
    max_minutes: int = 15,
    use_replay: bool = True,
    on_step: Optional[Callable[[StepRecord], None]] = None,
) -> list[TestResult]:
    llm = LLMClient(make_provider(settings))
    results: list[TestResult] = []
    with acquire_device(settings, max_minutes) as (device, expired):
        for i, test in enumerate(tests, 1):
            if expired is not None and expired.is_set():
                print(f"Skipping '{test.name}': cloud time limit reached.")
                results.append(TestResult(name=test.name, status="error", verdict="Skipped: --max-minutes reached",
                                          run_dir="", device=device.serial, goal=test.steps))
                continue
            print(f"\n[{i}/{len(tests)}] {test.name}")
            results.append(run_one(device, test, llm, settings.llm_model, use_replay, expired, on_step))
    return results
