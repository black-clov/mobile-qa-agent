"""Small ffmpeg helpers (joining recording segments). ffmpeg comes from PATH or the imageio-ffmpeg package."""
from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

log = logging.getLogger("mqa.video")


def find_ffmpeg() -> Optional[str]:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg  # optional: pip install "mobile-qa-agent[video]"

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def concat_videos(parts: list[Path], out: Path) -> bool:
    """Join same-codec mp4 segments without re-encoding. Returns False if ffmpeg is missing or fails."""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return False
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        for p in parts:
            f.write(f"file '{p.resolve().as_posix()}'\n")
        listfile = f.name
    try:
        res = subprocess.run(
            [ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", listfile, "-c", "copy", str(out)],
            capture_output=True, text=True, timeout=300,
        )
        if res.returncode != 0:
            log.warning("ffmpeg concat failed: %s", res.stderr.strip()[:300])
        return res.returncode == 0 and out.exists()
    finally:
        Path(listfile).unlink(missing_ok=True)
