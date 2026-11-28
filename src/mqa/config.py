"""Settings loaded from .env / environment variables."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError, field_validator

ENV_KEYS = (
    "LLM_PROVIDER",
    "LLM_API_KEY",
    "LLM_MODEL",
    "LLM_EFFORT",
    "GENYMOTION_API_TOKEN",
    "GENYMOTION_RECIPE",
    "DEVICE_MODE",
    "DEVICE_SERIAL",
)

# Keys needed for each kind of work.
LLM_KEYS = ("LLM_PROVIDER", "LLM_API_KEY", "LLM_MODEL")
CLOUD_KEYS = ("GENYMOTION_API_TOKEN", "GENYMOTION_RECIPE")


class ConfigError(RuntimeError):
    """Raised when configuration is missing or invalid."""


class Settings(BaseModel):
    llm_provider: str = "anthropic"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_effort: str = ""
    genymotion_api_token: str = ""
    genymotion_recipe: str = ""
    device_mode: Literal["local", "genymotion"] = "local"
    device_serial: str = ""

    @field_validator("device_mode", mode="before")
    @classmethod
    def _norm_mode(cls, v: str) -> str:
        return (v or "local").strip().lower()

    @field_validator("llm_provider", mode="before")
    @classmethod
    def _norm_provider(cls, v: str) -> str:
        return (v or "anthropic").strip().lower()

    @field_validator("llm_effort", mode="before")
    @classmethod
    def _norm_effort(cls, v: str) -> str:
        v = (v or "").strip().lower()
        if v and v not in {"low", "medium", "high", "xhigh", "max"}:
            raise ValueError("LLM_EFFORT must be one of low, medium, high, xhigh, max (or empty)")
        return v

    def require(self, keys: Iterable[str]) -> "Settings":
        missing = [k for k in keys if not str(getattr(self, k.lower(), "") or "").strip()]
        if missing:
            raise ConfigError(
                "Missing required setting(s): "
                + ", ".join(missing)
                + ". Copy .env.example to .env and fill them in (or set them as environment variables)."
            )
        return self


def load_settings(env_file: str | Path | None = ".env", require: Iterable[str] = ()) -> Settings:
    """Load settings from the .env file (if present) and the environment.

    Real environment variables win over .env values, so CI secrets work unchanged.
    """
    if env_file and Path(env_file).exists():
        load_dotenv(env_file, override=False)
    values = {k.lower(): os.environ.get(k, "") for k in ENV_KEYS}
    values = {k: v for k, v in values.items() if v != ""}
    try:
        settings = Settings(**values)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, err['loc'])).upper()}: {err['msg']}" for err in e.errors())
        raise ConfigError(f"Invalid configuration: {problems}") from None
    return settings.require(require)
