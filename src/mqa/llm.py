"""Provider-agnostic LLM client that turns a screen into one structured Action."""
from __future__ import annotations

import base64
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Literal, Optional, Protocol

from pydantic import BaseModel, ValidationError, model_validator

from .config import Settings

log = logging.getLogger("mqa.llm")

ActionType = Literal["tap", "type", "swipe", "back", "wait", "done", "fail"]


class Action(BaseModel):
    type: ActionType
    element_index: Optional[int] = None
    x: Optional[float] = None
    y: Optional[float] = None
    text: Optional[str] = None
    direction: Optional[Literal["up", "down", "left", "right"]] = None
    submit: bool = False          # type: press Enter after typing
    reason: str = ""
    verdict: Optional[str] = None  # done / fail: final message

    @model_validator(mode="after")
    def _check(self) -> "Action":
        has_xy = self.x is not None and self.y is not None
        if self.type == "tap" and self.element_index is None and not has_xy:
            raise ValueError("tap needs element_index or x and y")
        if self.type == "type" and self.text is None:
            raise ValueError("type needs text")
        if self.type == "swipe" and self.direction is None:
            raise ValueError("swipe needs direction (up/down/left/right)")
        if self.type in ("done", "fail") and not (self.verdict or self.reason):
            raise ValueError(f"{self.type} needs a verdict message")
        return self


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "Usage") -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


@dataclass
class Decision:
    action: Action
    usage: Usage
    raw: str


class LLMError(RuntimeError):
    pass


SYSTEM_PROMPT = """You are a meticulous mobile QA tester driving an Android device to carry out a test.
Each turn you get the test goal, the actions taken so far, a screenshot, and a list of the
on-screen UI elements ("[index] Class text=... desc=... id=... flags @(x,y)"). Coordinates in the
list and in the screenshot use the same pixel space. Choose exactly ONE next action.

Reply with a single JSON object and nothing else:
{"type": "tap|type|swipe|back|wait|done|fail",
 "element_index": int or null, "x": number or null, "y": number or null,
 "text": string or null, "direction": "up|down|left|right" or null,
 "submit": bool, "reason": "short why", "verdict": string or null}

Rules:
- tap: prefer element_index from the list. Use x,y (screenshot pixels) only when the target is not in the list.
- type: set element_index to the field; it is tapped, its current text is DELETED, then "text" is typed
  (so type replaces the value; to clear a field, type ""). Set "submit": true to press Enter afterwards.
  Only ASCII text can be typed. If the goal needs non-ASCII text (e.g. Arabic), fail and say so.
- Coordinates (x,y) are always in the screenshot's pixel space shown to you, never real device pixels.
- swipe: "direction" is the way the FINGER moves, starting from the middle of the screen. "up" reveals content
  further down a list (and opens the app drawer on the home screen); "down" scrolls back toward the top;
  "left" shows the next page/tab, "right" the previous one.
- back: Android back button. wait: the screen is loading or animating.
- done: ONLY when the whole goal, including every check it mentions, is clearly satisfied on screen right now.
  Put a one-sentence verdict in "verdict".
- fail: the goal cannot be reached, an expected text/element is missing, the app shows an error or crashed,
  or you are stuck. Explain what was expected and what you saw in "verdict".
- If a permission dialog, system popup, rating prompt or tutorial overlay unrelated to the goal blocks the
  screen, dismiss it (allow permissions the app needs) and continue.
- Later steps only see the action history, not earlier screenshots. Whenever the current screen proves a
  check from the goal, say so in "reason" (e.g. "Verified: girl character shown. Now tapping Homme").
  Before "done", make sure every check in the goal is marked verified in the history or visible now.
- Do not repeat an action that already had no effect; try something else or fail.
- Never invent data that the goal does not give you.

Finding bugs (you are testing the app, not just completing the goal):
- Scroll before concluding. Before you fail because something is missing, or pass because something is gone
  (e.g. a deleted post no longer listed), swipe up through the whole list or screen to its end and check.
  "Not visible on the first screen" is NOT "gone": you may NOT reply "done" on a check that something was
  removed, deleted or is no longer shown unless the action history shows you swiped up to the end of that
  screen (or of the section the goal names, e.g. "Actus des clubs") after the removal.
- Report, never repair. If something the app should have kept is lost or changed (a saved value, a choice, a
  toggle, a status, a digit of a number), fail and say what was expected and what is shown. Do not enter it
  again or redo the action to make the test pass.
- Read the whole screen, not only the element you need. Visible text is a bug if it is clearly broken, even if
  the goal does not mention it: "undefined", "null", "NaN", "[object Object]", raw translation keys
  (e.g. tabs.home, profile.signOut), template placeholders ({{name}}, %s), a wrong number, or text in the wrong
  language. Look at list cards and summaries before opening them: a bug on the card counts even if the
  detail page is fine.
- Note bugs and keep going. When you see such a bug, write "BUG: <what you saw>" in "reason" and continue the
  goal if you still can (a raw key still tells you what it is: tabs.events is the Events tab), so later bugs
  are found too. Stop early only if the bug blocks the goal. At the end, if any BUG was noted, reply "fail"
  (not "done") and list every BUG in the verdict, even if the rest of the goal was reached.
- Compare labels. When an element's desc (accessibility label) contradicts its visible text (e.g. shows
  "Quitter" but desc says "Rejoindre"), fail and quote both.
- At step 1, if the app is already in a broken state before you act (error, wrong language, raw keys), say in
  the verdict that it was already like this when the test started (it may come from an earlier test).
- Dates: use TODAY from the message (the device's clock) for any relative date such as "in 7 days".
  The device clock can differ from the server by a few minutes: a time a few minutes off (e.g. a post dated
  18:39 when the device says 18:36) is NOT a bug. Only a clear error counts: an hour or more off, or the
  wrong day, month or year."""


def build_user_text(goal: str, history: list[str], elements_text: str, step: int, max_steps: int,
                    today: str = "") -> str:
    hist = "\n".join(history[-15:]) if history else "(none yet)"
    return (
        f"TEST GOAL:\n{goal}\n\n"
        + (f"TODAY (device clock): {today}\n\n" if today else "")
        + f"STEP {step} of at most {max_steps}.\n\n"
        f"ACTIONS SO FAR:\n{hist}\n\n"
        f"UI ELEMENTS:\n{elements_text}\n\n"
        "Reply with the JSON object for the next action."
    )


def parse_action(text: str) -> Action:
    """Extract and validate the JSON action from a model reply."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1)
    else:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("no JSON object found in reply")
        cleaned = cleaned[start:end + 1]
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON: {e}") from None
    if not isinstance(data, dict):
        raise ValueError("reply must be a JSON object")
    try:
        return Action.model_validate(data)
    except ValidationError as e:
        raise ValueError(f"action does not match the schema: {e.errors()[0]['msg']}") from None


# USD per million tokens (input, output). Unknown models report cost 0.
PRICING: dict[str, tuple[float, float]] = {
    "claude-fable-5-2": (8.0, 40.0),
    "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0),
    "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5": (1.0, 5.0),
}


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    price = PRICING.get(model)
    if not price:
        return 0.0
    return input_tokens / 1e6 * price[0] + output_tokens / 1e6 * price[1]


class Provider(Protocol):
    """One request -> reply text + usage. Add new providers by implementing this."""

    def complete(self, system: str, user_text: str, image_png: bytes) -> tuple[str, Usage]: ...


# Models that accept the server-side refusal fallback (`fallbacks: "default"`).
_FALLBACK_MODELS = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}


class AnthropicProvider:
    def __init__(self, api_key: str, model: str, effort: str = "", max_tokens: int = 16000):
        import anthropic

        self._anthropic = anthropic
        # 60 s per request: one screenshot + a short JSON reply never needs longer, and a dead
        # connection should fail fast and be retried rather than hang the test.
        self.client = anthropic.Anthropic(api_key=api_key, max_retries=3, timeout=60.0)
        self.network_backoff: tuple[float, ...] = (5, 10, 20, 40)
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens

    def complete(self, system: str, user_text: str, image_png: bytes) -> tuple[str, Usage]:
        content = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(image_png).decode()},
            },
            {"type": "text", "text": user_text},
        ]
        kwargs: dict = dict(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            messages=[{"role": "user", "content": content}],
        )
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}
        if self.model in _FALLBACK_MODELS:
            # On a safety decline, the API re-runs the request on a fallback model in the same call.
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["fallbacks"] = "default"
            create = self.client.beta.messages.create
        else:
            create = self.client.messages.create
        a = self._anthropic
        transient = (a.APIConnectionError, a.RateLimitError, a.InternalServerError)  # timeouts are connection errors
        for wait_s in (*self.network_backoff, None):
            try:
                resp = create(**kwargs)
                break
            except transient as e:
                # The SDK already retried quickly; ride out longer network drops before giving up.
                if wait_s is None:
                    raise LLMError(f"{type(e).__name__}: {e}") from None
                log.warning("%s; retrying in %ss", type(e).__name__, wait_s)
                time.sleep(wait_s)
            except a.APIError as e:
                # Other API errors fail this test, not the whole run.
                raise LLMError(f"{type(e).__name__}: {e}") from None

        u = resp.usage
        in_tok = (u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0) + (getattr(u, "cache_creation_input_tokens", 0) or 0)
        usage = Usage(in_tok, u.output_tokens or 0, estimate_cost(self.model, in_tok, u.output_tokens or 0))
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            raise LLMError(f"model declined the request ({getattr(details, 'category', None)}): {getattr(details, 'explanation', '')}")
        text = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
        if resp.stop_reason == "max_tokens" and not text:
            raise LLMError("model hit max_tokens before replying")
        return text, usage


def make_provider(settings: Settings) -> Provider:
    settings.require(("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL"))
    if settings.llm_provider == "anthropic":
        return AnthropicProvider(settings.llm_api_key, settings.llm_model, settings.llm_effort)
    raise LLMError(f"LLM_PROVIDER '{settings.llm_provider}' is not implemented yet (supported: anthropic)")


class LLMClient:
    def __init__(self, provider: Provider):
        self.provider = provider

    def decide_next_action(
        self,
        goal: str,
        history: list[str],
        screenshot_png: bytes,
        elements_text: str,
        step: int = 1,
        max_steps: int = 25,
        today: str = "",
    ) -> Decision:
        user_text = build_user_text(goal, history, elements_text, step, max_steps, today)
        total = Usage()
        text, usage = self.provider.complete(SYSTEM_PROMPT, user_text, screenshot_png)
        total.add(usage)
        log.info("LLM call: %d in / %d out tokens ($%.4f)", usage.input_tokens, usage.output_tokens, usage.cost_usd)
        try:
            return Decision(parse_action(text), total, text)
        except ValueError as err:
            log.warning("Invalid action from model (%s); retrying once", err)
            retry_text = (
                user_text
                + f"\n\nYour previous reply was invalid: {err}\nPrevious reply: {text[:500]}\n"
                "Reply again with ONLY one valid JSON object."
            )
            text2, usage2 = self.provider.complete(SYSTEM_PROMPT, retry_text, screenshot_png)
            total.add(usage2)
            log.info("LLM retry: %d in / %d out tokens ($%.4f)", usage2.input_tokens, usage2.output_tokens, usage2.cost_usd)
            try:
                return Decision(parse_action(text2), total, text2)
            except ValueError as err2:
                raise LLMError(f"model returned an invalid action twice: {err2}") from None
