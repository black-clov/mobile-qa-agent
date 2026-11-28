"""Turn a uiautomator dump and a screenshot into compact LLM input."""
from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from PIL import Image, ImageChops

MAX_ELEMENTS = 150
MAX_IMAGE_SIDE = 1024
_BOUNDS = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")


@dataclass
class Element:
    index: int
    cls: str
    text: str
    desc: str
    resource_id: str
    clickable: bool
    bounds: tuple[int, int, int, int]
    focused: bool = False
    checked: bool | None = None
    editable: bool = False

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bounds
        return (x1 + x2) // 2, (y1 + y2) // 2

    @property
    def short_class(self) -> str:
        return self.cls.rsplit(".", 1)[-1]

    def signature(self) -> dict:
        """Stable identity used by replay (no coordinates)."""
        return {"resource_id": self.resource_id, "text": self.text, "desc": self.desc, "cls": self.cls}

    def to_line(self, scale: float = 1.0) -> str:
        cx, cy = self.center
        parts = [f"[{self.index}] {self.short_class}"]
        if self.text:
            parts.append(f'text="{_clip(self.text)}"')
        if self.desc:
            parts.append(f'desc="{_clip(self.desc)}"')
        if self.resource_id:
            parts.append(f"id={self.resource_id.split(':id/')[-1]}")
        flags = []
        if self.clickable:
            flags.append("clickable")
        if self.editable:
            flags.append("editable")
        if self.focused:
            flags.append("focused")
        if self.checked is not None:
            flags.append("checked" if self.checked else "unchecked")
        if flags:
            parts.append(",".join(flags))
        parts.append(f"@({round(cx * scale)},{round(cy * scale)})")
        return " ".join(parts)


@dataclass
class Screen:
    """One observation: the scaled screenshot plus the parsed elements."""
    png: bytes                 # original screenshot
    llm_png: bytes             # downscaled screenshot sent to the LLM
    scale: float               # llm pixels = real pixels * scale
    size: tuple[int, int]      # real screenshot size (w, h)
    elements: list[Element] = field(default_factory=list)
    xml_ok: bool = True

    def elements_text(self) -> str:
        if not self.xml_ok:
            return "(UI tree unavailable for this screen - use x,y coordinates from the screenshot)"
        if not self.elements:
            return "(no interactive elements found)"
        return "\n".join(e.to_line(self.scale) for e in self.elements)

    def to_real(self, x: float, y: float) -> tuple[int, int]:
        """Map LLM-image coordinates back to real screen pixels (clamped to the screen)."""
        w, h = self.size
        rx = min(max(int(round(x / self.scale)), 0), w - 1)
        ry = min(max(int(round(y / self.scale)), 0), h - 1)
        return rx, ry

    def element(self, index: int) -> Element | None:
        for e in self.elements:
            if e.index == index:
                return e
        return None


def _clip(s: str, n: int = 60) -> str:
    s = " ".join(s.split()).replace('"', "'")
    return s if len(s) <= n else s[: n - 1] + "…"


def _parse_bounds(b: str) -> tuple[int, int, int, int] | None:
    m = _BOUNDS.match(b or "")
    return tuple(int(v) for v in m.groups()) if m else None  # type: ignore[return-value]


def parse_elements(xml: str, max_elements: int = MAX_ELEMENTS, screen_size: tuple[int, int] | None = None) -> list[Element]:
    """Parse uiautomator XML into visible elements worth showing the model.

    Keeps nodes that are interactive or carry text/description; drops invisible,
    zero-size and off-screen nodes.
    """
    root = ET.fromstring(xml)
    out: list[Element] = []
    for node in root.iter("node"):
        a = node.attrib
        bounds = _parse_bounds(a.get("bounds", ""))
        if not bounds:
            continue
        x1, y1, x2, y2 = bounds
        if x2 - x1 <= 0 or y2 - y1 <= 0:
            continue
        if a.get("visible-to-user", "true") == "false":
            continue
        if screen_size:
            w, h = screen_size
            if x2 <= 0 or y2 <= 0 or x1 >= w or y1 >= h:
                continue
        clickable = a.get("clickable") == "true" or a.get("long-clickable") == "true"
        cls = a.get("class", "")
        editable = "EditText" in cls
        checkable = a.get("checkable") == "true"
        text = a.get("text", "")
        desc = a.get("content-desc", "")
        interesting = clickable or editable or checkable or a.get("scrollable") == "true" or text.strip() or desc.strip()
        if not interesting:
            continue
        out.append(
            Element(
                index=len(out),
                cls=cls,
                text=text.strip(),
                desc=desc.strip(),
                resource_id=a.get("resource-id", ""),
                clickable=clickable or editable,
                bounds=bounds,
                focused=a.get("focused") == "true",
                checked=(a.get("checked") == "true") if checkable else None,
                editable=editable,
            )
        )
        if len(out) >= max_elements:
            break
    return out


def downscale_png(png: bytes, max_side: int = MAX_IMAGE_SIDE) -> tuple[bytes, float, tuple[int, int]]:
    """Return (png_bytes, scale, original_size). scale <= 1; llm_px = real_px * scale."""
    img = Image.open(io.BytesIO(png))
    w, h = img.size
    scale = min(1.0, max_side / max(w, h))
    if scale < 1.0:
        img = img.convert("RGB").resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), scale, (w, h)
    return png, 1.0, (w, h)


def build_screen(png: bytes, xml: str | None) -> Screen:
    llm_png, scale, size = downscale_png(png)
    elements: list[Element] = []
    xml_ok = xml is not None
    if xml is not None:
        try:
            elements = parse_elements(xml, screen_size=size)
        except ET.ParseError:
            xml_ok = False
    return Screen(png=png, llm_png=llm_png, scale=scale, size=size, elements=elements, xml_ok=xml_ok)


def screens_similar(png_a: bytes, png_b: bytes, threshold: float = 0.01) -> bool:
    """True when two screenshots are (almost) identical. Ignores the status bar (top 6%)."""
    try:
        a = Image.open(io.BytesIO(png_a)).convert("L")
        b = Image.open(io.BytesIO(png_b)).convert("L")
    except Exception:
        return False
    if a.size != b.size:
        return False
    w, h = a.size
    box = (0, int(h * 0.06), w, h)
    a = a.crop(box).resize((72, 128))
    b = b.crop(box).resize((72, 128))
    diff = ImageChops.difference(a, b)
    changed = sum(diff.histogram()[25:])  # pixels whose brightness changed by more than 24
    return changed / (72 * 128) <= threshold
