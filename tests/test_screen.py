from conftest import make_png

from mqa.screen import build_screen, downscale_png, parse_elements, screens_similar


def test_parse_elements_filters(settings_xml):
    els = parse_elements(settings_xml, screen_size=(1080, 2400))
    texts = [e.text or e.desc for e in els]
    assert "Settings" in texts and "Network & internet" in texts and "Dark theme" in texts
    assert "Zero size" not in texts and "Hidden" not in texts and "Off screen" not in texts
    assert [e.index for e in els] == list(range(len(els)))
    search = next(e for e in els if e.desc == "Search settings")
    assert search.clickable and search.center == (540, 523)
    edit = next(e for e in els if e.editable)
    assert edit.focused and edit.resource_id == "com.example:id/email"
    switch = next(e for e in els if e.desc == "Dark theme")
    assert switch.checked is False


def test_cap(settings_xml):
    assert len(parse_elements(settings_xml, max_elements=2)) == 2


def test_downscale_and_mapping(settings_xml):
    png = make_png(1080, 2400)
    small, scale, size = downscale_png(png)
    assert size == (1080, 2400) and abs(scale - 1024 / 2400) < 1e-9
    scr = build_screen(png, settings_xml)
    assert scr.to_real(540 * scale, 523 * scale) == (540, 523)
    assert scr.to_real(-5, 99999) == (0, 2399)
    line = next(l for l in scr.elements_text().splitlines() if "Search settings" in l)
    assert f"@({round(540 * scale)},{round(523 * scale)})" in line
    print("\n" + scr.elements_text())


def test_small_image_not_upscaled():
    _, scale, _ = downscale_png(make_png(500, 800))
    assert scale == 1.0


def test_bad_xml_falls_back():
    scr = build_screen(make_png(), "<not xml")
    assert not scr.xml_ok and "unavailable" in scr.elements_text()


def test_screens_similar():
    a, b = make_png(color=(255, 255, 255)), make_png(color=(0, 0, 0))
    assert screens_similar(a, a) and not screens_similar(a, b)
