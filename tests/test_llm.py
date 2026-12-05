import pytest

from mqa.llm import Action, LLMClient, LLMError, Usage, estimate_cost, parse_action


def test_parse_plain_and_fenced():
    assert parse_action('{"type":"tap","element_index":3,"reason":"x"}').element_index == 3
    a = parse_action('Sure!\n```json\n{"type": "back", "reason": "r"}\n```')
    assert a.type == "back"


@pytest.mark.parametrize("bad", ["no json", '{"type":"tap"}', '{"type":"fly"}', '{"type":"type"}', "[1]",
                                 '{"type":"swipe"}', '{"type":"done"}'])
def test_parse_invalid(bad):
    with pytest.raises(ValueError):
        parse_action(bad)


class FakeProvider:
    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def complete(self, system, user_text, image_png):
        self.prompts.append(user_text)
        return self.replies.pop(0), Usage(100, 10, 0.001)


def test_retry_once_on_invalid():
    p = FakeProvider(["oops", '{"type":"done","verdict":"ok"}'])
    d = LLMClient(p).decide_next_action("goal", ["1. tap"], b"png", "[0] Button")
    assert d.action.type == "done" and d.usage.input_tokens == 200
    assert "invalid" in p.prompts[1]


def test_fails_after_second_invalid():
    with pytest.raises(LLMError):
        LLMClient(FakeProvider(["x", "y"])).decide_next_action("g", [], b"", "")


def test_prompt_contains_goal_history_elements():
    p = FakeProvider(['{"type":"wait","reason":"loading"}'])
    LLMClient(p).decide_next_action("Log in", ["1. tap Login"], b"", '[0] Button text="Go"', 2, 9)
    assert "Log in" in p.prompts[0] and "1. tap Login" in p.prompts[0] and 'text="Go"' in p.prompts[0]
    assert "STEP 2 of at most 9" in p.prompts[0]


def test_cost():
    assert estimate_cost("claude-opus-5-5", 1_000_000, 1_000_000) == 24.0
    assert estimate_cost("unknown", 10, 10) == 0.0


def test_tap_needs_target():
    with pytest.raises(ValueError):
        Action(type="tap")
    assert Action(type="tap", x=1, y=2).x == 1


class _Resp:
    def __init__(self, text, stop="end_turn"):
        from types import SimpleNamespace as NS
        self.content = [NS(type="thinking", thinking=""), NS(type="text", text=text)]
        self.usage = NS(input_tokens=1200, output_tokens=80, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        self.stop_reason = stop
        self.stop_details = NS(category="cyber", explanation="declined") if stop == "refusal" else None


def test_anthropic_provider_request_shape(monkeypatch):
    from mqa.llm import AnthropicProvider

    captured = {}
    prov = AnthropicProvider("sk-test", "claude-opus-5-5", effort="low")
    monkeypatch.setattr(prov.client.beta.messages, "create", lambda **kw: captured.update(kw) or _Resp('{"type":"back"}'))
    text, usage = prov.complete("sys", "hello", b"\x89PNG")
    assert text == '{"type":"back"}' and usage.input_tokens == 1200
    assert abs(usage.cost_usd - (1200 * 4 + 80 * 20) / 1e6) < 1e-12
    assert captured["fallbacks"] == "default" and captured["output_config"] == {"effort": "low"}
    img = captured["messages"][0]["content"][0]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/png"


def test_anthropic_provider_network_error_becomes_llmerror(monkeypatch):
    import anthropic
    import httpx

    from mqa.llm import AnthropicProvider

    prov = AnthropicProvider("sk-test", "claude-haiku-5-5")

    def boom(**kw):
        raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))

    monkeypatch.setattr(prov.client.messages, "create", boom)
    monkeypatch.setattr("mqa.llm.time.sleep", lambda s: None)
    with pytest.raises(LLMError, match="APIConnectionError"):
        prov.complete("sys", "hello", b"")


def test_anthropic_provider_recovers_after_network_drop(monkeypatch):
    import anthropic
    import httpx

    from mqa.llm import AnthropicProvider

    prov = AnthropicProvider("sk-test", "claude-haiku-5-5")
    calls = {"n": 0}

    def flaky(**kw):
        calls["n"] += 1
        if calls["n"] < 3:
            raise anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
        return _Resp('{"type":"back"}')

    sleeps = []
    monkeypatch.setattr(prov.client.messages, "create", flaky)
    monkeypatch.setattr("mqa.llm.time.sleep", sleeps.append)
    text, _ = prov.complete("sys", "hello", b"")
    assert text == '{"type":"back"}' and calls["n"] == 3 and sleeps == [5, 10]


def test_anthropic_provider_plain_model_and_refusal(monkeypatch):
    from mqa.llm import AnthropicProvider

    captured = {}
    prov = AnthropicProvider("sk-test", "claude-haiku-5-5")
    monkeypatch.setattr(prov.client.messages, "create", lambda **kw: captured.update(kw) or _Resp("", "refusal"))
    with pytest.raises(LLMError, match="declined"):
        prov.complete("sys", "hello", b"")
    assert "fallbacks" not in captured and "output_config" not in captured


def test_user_text_includes_device_date_only_when_known():
    from mqa.llm import build_user_text
    assert "TODAY (device clock): Friday 2026-12-04" in build_user_text("g", [], "", 1, 9, "Friday 2026-12-04")
    assert "TODAY" not in build_user_text("g", [], "", 1, 9)


def test_prompt_has_bug_finding_rules():
    from mqa.llm import SYSTEM_PROMPT
    for rule in ("Scroll before concluding", "Report, never repair", "Read the whole screen", "Compare labels"):
        assert rule in SYSTEM_PROMPT


def test_prompt_tolerates_small_clock_differences():
    from mqa.llm import SYSTEM_PROMPT
    assert "a few minutes" in SYSTEM_PROMPT and "an hour or more off" in SYSTEM_PROMPT
