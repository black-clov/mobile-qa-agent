"""Shared data models: test specs and results."""
from __future__ import annotations

import os
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, ValidationError


class AppSpec(BaseModel):
    apk: Optional[str] = None
    package: Optional[str] = None


class TestSpec(BaseModel):
    name: str
    app: AppSpec = Field(default_factory=AppSpec)
    steps: str
    max_steps: int = 25
    clear_data: bool = False   # wipe app data before the test (fresh install state)
    path: Optional[Path] = None  # where the YAML file lives (set by the loader)
    goal_template: str = ""      # steps before ${VAR} expansion: safe to write to disk
    secrets: dict[str, str] = Field(default_factory=dict)  # expanded value -> "${NAME}"

    def redact(self, text: str) -> str:
        """Put ${NAME} placeholders back in place of values that came from the environment."""
        known = {**_ALL_SECRETS, **self.secrets}  # values from every loaded test, not just this one
        for value in sorted(known, key=len, reverse=True):
            text = text.replace(value, known[value])
        return text

    def expand(self, text: str) -> str:
        """Inverse of redact: fill ${NAME} placeholders with the values used for this run."""
        for value, placeholder in self.secrets.items():
            text = text.replace(placeholder, value)
        return text

    @property
    def replay_path(self) -> Optional[Path]:
        if not self.path:
            return None
        return self.path.with_name(self.path.stem + ".replay.yaml")


def load_test(path: str | Path) -> TestSpec:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: invalid YAML: {e}") from None
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a mapping with name/app/steps")
    data.setdefault("name", path.stem)
    try:
        spec = TestSpec(**data)
    except ValidationError as e:
        msg = "; ".join(f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors())
        raise ValueError(f"{path}: {msg}") from None
    spec.path = path
    _expand_vars(spec, path)
    # Resolve the APK path relative to the test file.
    if spec.app.apk and not Path(spec.app.apk).is_absolute():
        candidate = (path.parent / spec.app.apk).resolve()
        if candidate.exists() or not Path(spec.app.apk).exists():
            spec.app.apk = str(candidate)
    return spec


_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
# Built-in: a value that is unique per mqa process (same for every test in one run), e.g. for sign-up emails.
RUN_ID = datetime.now().strftime("%m%d%H%M%S") + secrets.token_hex(2)
_BUILTINS = {"MQA_RUN_ID": RUN_ID}
# Every ${VAR} value expanded in this process, so a test that shows the email on screen without
# referencing ${MQA_TEST_EMAIL} itself still has it hidden in its files.
_ALL_SECRETS: dict[str, str] = {}


def _expand_vars(spec: TestSpec, path: Path) -> None:
    """Replace ${NAME} in steps with environment / .env values (keeps credentials out of test files)."""
    spec.goal_template = spec.steps
    missing: list[str] = []

    def sub(m: re.Match) -> str:
        value = os.environ.get(m.group(1), "") or _BUILTINS.get(m.group(1), "")
        if not value:
            missing.append(m.group(1))
            return m.group(0)
        spec.secrets[value] = m.group(0)
        _ALL_SECRETS[value] = m.group(0)
        return value

    spec.steps = _VAR.sub(sub, spec.steps)
    if missing:
        raise ValueError(f"{path}: set {', '.join(sorted(set(missing)))} in .env (or the environment) for this test")


def discover_tests(target: str | Path) -> list[TestSpec]:
    target = Path(target)
    if target.is_file():
        return [load_test(target)]
    if not target.is_dir():
        raise FileNotFoundError(f"No test file or folder at {target}")
    files = sorted(
        p for p in list(target.glob("*.yaml")) + list(target.glob("*.yml"))
        if not p.name.endswith((".replay.yaml", ".replay.yml"))
    )
    return [load_test(p) for p in files]


@dataclass
class StepRecord:
    n: int
    mode: Literal["ai", "replay"]
    action: dict
    description: str
    reason: str = ""
    tokens: int = 0
    cost_usd: float = 0.0
    duration_s: float = 0.0
    screenshot: str = ""   # path relative to the run folder
    note: str = ""
    elements: str = ""     # path of this step's elements.txt (the numbered list the AI saw)
    target: Optional[int] = None  # index of the element the step acted on (None: coordinates or no target)


@dataclass
class TestResult:
    name: str
    status: Literal["passed", "failed", "error"]
    verdict: str
    run_dir: str
    steps: list[StepRecord] = field(default_factory=list)
    duration_s: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    video: Optional[str] = None
    model: str = ""
    device: str = ""
    test_file: Optional[str] = None
    goal: str = ""

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def replayed_steps(self) -> int:
        return sum(1 for s in self.steps if s.mode == "replay")

    def to_dict(self) -> dict:
        d = asdict(self)
        d["total_tokens"] = self.total_tokens
        d["replayed_steps"] = self.replayed_steps
        return d
