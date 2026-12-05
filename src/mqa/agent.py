"""The agent loop: observe -> decide -> act -> settle -> repeat."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Callable, Optional

from .device import AdbError, Device
from .llm import Action, LLMClient, LLMError, Usage
from .models import StepRecord, TestResult, TestSpec
from .replay import ReplayScript, ReplayStep, make_replay_step, resolve_replay_step
from .screen import Element, Screen, build_screen, screens_similar

log = logging.getLogger("mqa.agent")

STUCK_LIMIT = 3          # identical screens in a row (after non-wait actions) -> fail
SETTLE_MAX_S = 2.0
SETTLE_POLL_S = 0.4


class StepError(RuntimeError):
    """The chosen action could not be applied (e.g. a bad element index)."""


def observe(device: Device) -> Screen:
    png = device.screenshot()
    try:
        xml: Optional[str] = device.ui_dump()
    except AdbError as e:
        log.warning("UI dump unavailable, using screenshot only: %s", e)
        xml = None
    return build_screen(png, xml)


def wait_for_settle(device: Device, max_s: float = SETTLE_MAX_S) -> None:
    """Wait until two consecutive screenshots match, or max_s passes."""
    deadline = time.monotonic() + max_s
    time.sleep(SETTLE_POLL_S)
    try:
        prev = device.screenshot()
        while time.monotonic() < deadline:
            time.sleep(SETTLE_POLL_S)
            cur = device.screenshot()
            if screens_similar(prev, cur):
                return
            prev = cur
    except AdbError:
        time.sleep(max(0.0, deadline - time.monotonic()))


def _target_point(screen: Screen, action: Action) -> tuple[Optional[Element], tuple[int, int]]:
    if action.element_index is not None:
        el = screen.element(action.element_index)
        if el is not None:
            return el, el.center
        if action.x is None or action.y is None:
            raise StepError(f"element_index {action.element_index} is not in the element list")
    if action.x is None or action.y is None:
        raise StepError("no target: give element_index or x,y")
    return None, screen.to_real(action.x, action.y)


def execute(device: Device, screen: Screen, action: Action) -> tuple[str, Optional[Element], Optional[tuple[int, int]]]:
    """Run one action. Returns (description, target element, real tap point)."""
    w, h = screen.size
    if action.type == "tap":
        el, (x, y) = _target_point(screen, action)
        device.tap(x, y)
        label = f"[{el.index}] {el.text or el.desc or el.short_class}" if el else "coordinates"
        return f"tap {label} at ({x},{y})", el, (x, y)
    if action.type == "type":
        el, pt = None, None
        if action.element_index is not None or (action.x is not None and action.y is not None):
            el, pt = _target_point(screen, action)
            device.tap(*pt)
            time.sleep(0.4)
            if el is not None and el.editable and el.text:
                device.clear_text(len(el.text) + 2)  # type REPLACES the field's content
        device.type_text(action.text or "")
        if action.submit:
            device.press_enter()
        where = f" into [{el.index}] {el.text or el.desc or el.short_class}" if el else ""
        return f'type "{action.text}"{where}' + (" + Enter" if action.submit else ""), el, pt
    if action.type == "swipe":
        cx, cy = w // 2, h // 2
        el = None
        if action.element_index is not None:
            el = screen.element(action.element_index)
            if el:
                cx, cy = el.center
        dy, dx = int(h * 0.25), int(w * 0.3)
        # direction = the way the finger moves, as phone users say it ("swipe up" scrolls a list down).
        vectors = {
            "up": (cx, cy + dy, cx, cy - dy),
            "down": (cx, cy - dy, cx, cy + dy),
            "left": (cx + dx, cy, cx - dx, cy),
            "right": (cx - dx, cy, cx + dx, cy),
        }
        x1, y1, x2, y2 = vectors[action.direction or "up"]
        clamp = lambda v, m: min(max(v, 1), m - 2)  # noqa: E731
        device.swipe(clamp(x1, w), clamp(y1, h), clamp(x2, w), clamp(y2, h), 400)
        return f"swipe {action.direction}", el, None
    if action.type == "back":
        device.press_back()
        return "back", None, None
    if action.type == "wait":
        time.sleep(1.5)
        return "wait", None, None
    return action.type, None, None


def _fingerprint(screen: Screen) -> str:
    return screen.elements_text() if screen.xml_ok and screen.elements else str(hash(screen.llm_png))


def run_test(
    device: Device,
    test: TestSpec,
    llm: Optional[LLMClient],
    run_dir: Path,
    replay: Optional[ReplayScript] = None,
    max_steps: Optional[int] = None,
    model_name: str = "",
    on_step: Optional[Callable[[StepRecord], None]] = None,
    should_stop: Optional[Callable[[], Optional[str]]] = None,
) -> tuple[TestResult, list[ReplayStep]]:
    """Run one test. Returns the result and the replay steps (meaningful only if passed)."""
    max_steps = max_steps or test.max_steps
    run_dir.mkdir(parents=True, exist_ok=True)
    result = TestResult(
        name=test.name, status="error", verdict="", run_dir=str(run_dir), model=model_name,
        device=device.serial, test_file=str(test.path) if test.path else None, goal=test.redact(test.steps),
    )
    hide = test.redact  # ${VAR} values (e.g. passwords) never reach reports or replay files
    replay_queue = list(replay.steps) if replay else []
    recorded: list[ReplayStep] = []
    history: list[str] = []
    usage = Usage()
    started = time.monotonic()
    last_fp, same_count = None, 0

    try:  # the device's date, so the model can check relative dates ("in 7 days")
        today = device.shell("date '+%A %Y-%m-%d %H:%M'", timeout=10).strip()
    except Exception:  # optional: never fail a test because the date is unavailable
        today = ""

    try:
        device.start_recording(run_dir / "recording.mp4")
    except AdbError as e:
        log.warning("Screen recording unavailable: %s", e)

    try:
        for n in range(1, max_steps + 1):
            if should_stop:
                reason = should_stop()
                if reason:
                    result.status, result.verdict = "error", reason
                    break
            t0 = time.monotonic()
            screen = observe(device)
            step_dir = run_dir / f"step_{n:02d}"
            step_dir.mkdir(exist_ok=True)
            (step_dir / "screenshot.png").write_bytes(screen.png)
            (step_dir / "elements.txt").write_text(test.redact(screen.elements_text()), encoding="utf-8")

            # Progress detection: the same screen again after a real action.
            fp = _fingerprint(screen)
            if fp == last_fp and history and not history[-1].split(". ", 1)[-1].startswith("wait"):
                same_count += 1
            else:
                same_count = 0
            last_fp = fp

            mode, note, decision_usage, action = "ai", "", Usage(), None
            if replay_queue:
                rs = replay_queue[0]
                if test.secrets:  # fill ${VAR} placeholders back in before matching the live screen
                    rs = rs.model_copy(update={
                        "target": {k: test.expand(v) for k, v in rs.target.items()} if rs.target else None,
                    })
                action, why = resolve_replay_step(rs, screen, hide)
                if action is not None:
                    replay_queue.pop(0)
                    mode = "replay"
                    if action.text:
                        action.text = test.expand(action.text)
                else:
                    note = f"Replay stopped ({why}); switched to AI"
                    log.info(note)
                    replay_queue.clear()

            if action is None:
                if same_count >= STUCK_LIMIT:
                    action = Action(type="fail", verdict=f"No progress: the screen did not change after {STUCK_LIMIT} actions.")
                else:
                    if llm is None:
                        raise LLMError("No LLM configured and no usable replay for this step")
                    decision = llm.decide_next_action(test.steps, history, screen.llm_png, screen.elements_text(), n, max_steps,
                                                      today=today)
                    action, decision_usage = decision.action, decision.usage
                    usage.add(decision_usage)

            shown = {k: hide(v) if isinstance(v, str) else v for k, v in action.model_dump(exclude_none=True).items()}
            record = StepRecord(
                n=n, mode=mode, action=shown, description=action.type,
                reason=hide(action.reason), tokens=decision_usage.total_tokens, cost_usd=decision_usage.cost_usd,
                screenshot=f"step_{n:02d}/screenshot.png", note=hide(note),
                elements=str(step_dir / "elements.txt"),
            )

            if action.type in ("done", "fail"):
                result.status = "passed" if action.type == "done" else "failed"
                result.verdict = hide(action.verdict or action.reason)
                record.description = f"{action.type}: {result.verdict}"
            else:
                try:
                    desc, target, pt = execute(device, screen, action)
                    record.description = hide(desc)
                    record.target = target.index if target is not None else None
                    if action.type != "wait":
                        step = make_replay_step(action, screen, target, pt, hide)
                        step.action = {k: hide(v) if isinstance(v, str) else v for k, v in step.action.items()}
                        if step.target:
                            step.target = {k: hide(v) for k, v in step.target.items()}
                        recorded.append(step)
                    history.append(f"{n}. {desc} - {action.reason}" if action.reason else f"{n}. {desc}")
                except StepError as e:
                    record.description = hide(f"invalid action: {e}")
                    history.append(f"{n}. INVALID {action.type}: {e}. Choose from the element list.")

            record.duration_s = round(time.monotonic() - t0, 2)
            (step_dir / "action.json").write_text(
                json.dumps({**record.action, "mode": mode, "executed": record.description, "note": note,
                            "tokens": record.tokens, "cost_usd": record.cost_usd}, indent=2),
                encoding="utf-8",
            )
            result.steps.append(record)
            if on_step:
                on_step(record)
            if action.type in ("done", "fail"):
                break
            wait_for_settle(device)
        else:
            result.status, result.verdict = "failed", f"Reached max_steps ({max_steps}) before the goal was met."
    except (AdbError, LLMError) as e:
        result.status, result.verdict = "error", f"{type(e).__name__}: {e}"
        log.error(result.verdict)
    except KeyboardInterrupt:
        result.status, result.verdict = "error", "Interrupted by user"
        raise
    finally:
        try:
            video = device.stop_recording()
            result.video = video.name if video else None
        except Exception as e:  # never mask the real outcome
            log.warning("Could not save recording: %s", e)
        result.duration_s = round(time.monotonic() - started, 2)
        result.input_tokens, result.output_tokens = usage.input_tokens, usage.output_tokens
        result.cost_usd = round(usage.cost_usd, 6)
    return result, recorded
