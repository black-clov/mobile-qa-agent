import io
from pathlib import Path

import pytest
from PIL import Image

FIXTURES = Path(__file__).parent / "fixtures"


def make_png(w=1080, h=2400, color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def settings_xml() -> str:
    return (FIXTURES / "settings_dump.xml").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Keep tests fast: the agent's settle/wait sleeps become no-ops."""
    import mqa.agent

    monkeypatch.setattr(mqa.agent.time, "sleep", lambda s: None)
