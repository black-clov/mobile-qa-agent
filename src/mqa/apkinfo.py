"""Read package name, version and SDK levels from an APK (no Android build tools needed).

The APK's AndroidManifest.xml is compiled "binary XML" (AXML). This reads just enough of it:
the string pool, the resource map, and the attributes of <manifest>, <uses-sdk> and <application>.
"""
from __future__ import annotations

import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

_STRING_POOL, _RESOURCE_MAP, _START_ELEMENT = 0x0001, 0x0180, 0x0102
# android:* attribute resource ids (used when the attribute name strings are stripped)
_ATTR_IDS = {0x0101021B: "versionCode", 0x0101021C: "versionName", 0x0101020C: "minSdkVersion",
             0x01010270: "targetSdkVersion", 0x01010001: "label"}


class ApkError(ValueError):
    pass


@dataclass
class ApkInfo:
    package: str
    version_name: str = ""
    version_code: str = ""
    min_sdk: str = ""
    target_sdk: str = ""
    label: str = ""          # often a resource reference (@0x7f...) in release builds


def _strings(buf: bytes, off: int) -> list[str]:
    _, header_size, _size, count, _styles, flags, strings_start, _ = struct.unpack_from("<HHIIIIII", buf, off)
    utf8 = bool(flags & 0x100)
    offsets = struct.unpack_from(f"<{count}I", buf, off + header_size)
    base = off + strings_start
    out = []
    for o in offsets:
        p = base + o
        if utf8:
            n = buf[p]; p += 2 if n & 0x80 else 1          # char count (skipped)
            n = buf[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p + 1]; p += 2
            else:
                p += 1
            out.append(buf[p:p + n].decode("utf-8", "replace"))
        else:
            n = struct.unpack_from("<H", buf, p)[0]; p += 2
            if n & 0x8000:
                n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", buf, p)[0]; p += 2
            out.append(buf[p:p + 2 * n].decode("utf-16-le", "replace"))
    return out


def parse_manifest(buf: bytes) -> dict[str, dict[str, str]]:
    """Return {element_name: {attr: value}} for manifest, uses-sdk and application."""
    if len(buf) < 8 or struct.unpack_from("<H", buf, 0)[0] != 0x0003:
        raise ApkError("AndroidManifest.xml is not compiled binary XML")
    strings: list[str] = []
    res_ids: list[int] = []
    found: dict[str, dict[str, str]] = {}
    off = struct.unpack_from("<H", buf, 2)[0]
    while off + 8 <= len(buf):
        ctype, header_size, size = struct.unpack_from("<HHI", buf, off)
        if size < 8:
            break
        if ctype == _STRING_POOL:
            strings = _strings(buf, off)
        elif ctype == _RESOURCE_MAP:
            res_ids = list(struct.unpack_from(f"<{(size - header_size) // 4}I", buf, off + header_size))
        elif ctype == _START_ELEMENT:
            _ns, name_i, attr_start, attr_size, attr_count = struct.unpack_from("<IIHHH", buf, off + 16)
            name = strings[name_i] if name_i < len(strings) else ""
            if name in ("manifest", "uses-sdk", "application") and name not in found:
                attrs = {}
                p = off + 16 + attr_start
                for _ in range(attr_count):
                    _ans, an, raw, _vs, _r0, dtype, data = struct.unpack_from("<IIIHBBI", buf, p)
                    p += attr_size
                    key = strings[an] if an < len(strings) and strings[an] else ""
                    if (not key or key not in _ATTR_IDS.values()) and an < len(res_ids):
                        key = _ATTR_IDS.get(res_ids[an], key)
                    if raw != 0xFFFFFFFF and raw < len(strings):
                        value = strings[raw]
                    elif dtype == 0x03 and data < len(strings):
                        value = strings[data]
                    elif dtype in (0x10, 0x11):
                        value = str(data)
                    elif dtype == 0x01:
                        value = f"@0x{data:08x}"
                    else:
                        value = str(data)
                    if key:
                        attrs[key] = value
                found[name] = attrs
        off += size
    if "manifest" not in found:
        raise ApkError("no <manifest> element found")
    return found


def read_apk(path: str | Path) -> ApkInfo:
    try:
        with zipfile.ZipFile(path) as z:
            buf = z.read("AndroidManifest.xml")
    except (zipfile.BadZipFile, KeyError, OSError) as e:
        raise ApkError(f"not a valid APK: {e}") from None
    m = parse_manifest(buf)
    man, sdk, app = m.get("manifest", {}), m.get("uses-sdk", {}), m.get("application", {})
    package: Optional[str] = man.get("package")
    if not package:
        raise ApkError("the manifest has no package name")
    return ApkInfo(package=package, version_name=man.get("versionName", ""), version_code=man.get("versionCode", ""),
                   min_sdk=sdk.get("minSdkVersion", ""), target_sdk=sdk.get("targetSdkVersion", ""),
                   label=app.get("label", ""))
