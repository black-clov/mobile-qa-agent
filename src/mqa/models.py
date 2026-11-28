"""Shared data models: test specs and results."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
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
    # Resolve the APK path relative to the test file.
    if spec.app.apk and not Path(spec.app.apk).is_absolute():
        candidate = (path.parent / spec.app.apk).resolve()
        if candidate.exists() or not Path(spec.app.apk).exists():
            spec.app.apk = str(candidate)
    return spec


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
