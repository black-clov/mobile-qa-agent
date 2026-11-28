import pytest

from mqa.config import ENV_KEYS, ConfigError, load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ENV_KEYS:
        monkeypatch.delenv(k, raising=False)


def test_missing_required_key_has_clear_message(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_settings(tmp_path / "none.env", require=("LLM_API_KEY", "LLM_MODEL"))
    assert "LLM_API_KEY" in str(e.value) and "LLM_MODEL" in str(e.value) and ".env" in str(e.value)


def test_loads_from_env_file(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("LLM_PROVIDER=Anthropic\nLLM_API_KEY=k\nLLM_MODEL=m\nDEVICE_MODE=GENYMOTION\n")
    s = load_settings(env, require=("LLM_API_KEY",))
    assert s.llm_provider == "anthropic" and s.device_mode == "genymotion" and s.llm_api_key == "k"
    for k in ENV_KEYS:  # load_dotenv wrote into os.environ
        monkeypatch.delenv(k, raising=False)


def test_invalid_device_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("DEVICE_MODE", "iphone")
    with pytest.raises(ConfigError, match="DEVICE_MODE"):
        load_settings(tmp_path / "none.env")
