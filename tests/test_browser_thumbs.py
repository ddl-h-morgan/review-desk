"""Inline copies in a real browser (Playwright's Chromium): a big image shows a smaller copy and opens the original on click;
an image the desk refuses is replaced by the reason. Skipped without Playwright and its Chromium."""
import pytest
from conftest import make_packet

from review_desk import thumbs
from test_browser_images import png

sync_api = pytest.importorskip("playwright.sync_api")


def _open(desk, md):
    make_packet(desk.packet, files={"first-draft.md": md, "sub/second.md": "second"})
    pw = sync_api.sync_playwright().start()
    try:
        br = pw.chromium.launch()
    except Exception as ex:
        pw.stop()
        pytest.skip(f"Chromium not available: {ex}")
    page = br.new_page(viewport={"width": 900, "height": 900})
    page.goto(f"http://127.0.0.1:{desk.port}/p/{desk.pid}/")
    page.locator("details.draft summary").first.click()
    page.wait_for_selector(".draft-body", state="attached")
    page.wait_for_timeout(800)
    return pw, br, page


@pytest.mark.skipif(not thumbs.available(), reason="Pillow not installed")
def test_big_image_shows_a_resized_copy_and_click_opens_the_original(desk):
    (desk.packet / "wide.png").write_bytes(png(3000, 40, (40, 90, 200)))
    pw, br, page = _open(desk, "![wide](wide.png)")
    try:
        img = page.locator('.draft-body img[alt="wide"]')
        info = img.evaluate("i => ({src: i.getAttribute('src'), full: i.getAttribute('data-full'), w: i.naturalWidth, ok: i.complete})")
        assert info["src"] == f"/p/{desk.pid}/thumb/wide.png" and info["full"] == f"/p/{desk.pid}/asset/wide.png"
        assert info["ok"] and 0 < info["w"] <= thumbs.SIDES[0]  # the copy, not the 3000 px original
        with page.expect_popup() as pop:
            img.click()
        popup = pop.value
        popup.wait_for_load_state()
        assert popup.url.endswith(f"/p/{desk.pid}/asset/wide.png")
        assert popup.evaluate("document.querySelector('img').naturalWidth") == 3000  # the original
    finally:
        br.close()
        pw.stop()


def test_refused_image_is_replaced_by_the_reason(desk, monkeypatch):
    monkeypatch.setattr(thumbs, "Image", None)       # no resizer
    monkeypatch.setattr(thumbs, "INLINE_CAP", 100)   # so even this small image is over the cap
    (desk.packet / "big.png").write_bytes(png(200, 200, (10, 10, 10)))
    pw, br, page = _open(desk, "![huge shot](big.png)\n\ntext after")
    try:
        note = page.locator(".draft-body .img-note")
        note.wait_for(timeout=5000)
        text = note.inner_text()
        assert "huge shot" in text and "inline cap" in text and "Pillow" in text
        assert page.locator('.draft-body img[alt="huge shot"]').count() == 0  # no broken-image icon left behind
    finally:
        br.close()
        pw.stop()
