"""Inline packet images in a real browser (Playwright's Chromium). Skipped when Playwright or its Chromium isn't installed
(`uv sync && uv run playwright install chromium`; dev dependency). Set REVIEW_DESK_SHOT=<file.png> to keep a screenshot."""
import os
import struct
import zlib

import pytest
from conftest import make_packet

sync_api = pytest.importorskip("playwright.sync_api")


def png(w, h, rgb):
    def chunk(t, d):
        c = struct.pack(">I", len(d)) + t + d
        return c + struct.pack(">I", zlib.crc32(t + d))
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


DRAFT = """# Images

![inside](images/ok.png)

![symlinked in](linked.png)

![traversal](../secret.png)

![svg](images/x.svg)

![remote](https://example.invalid/x.png)

![hidden](.hidden.png)
"""


@pytest.fixture
def browser_page(desk, tmp_path):
    root = desk.packet
    make_packet(root, files={"first-draft.md": DRAFT, "sub/second.md": "second"})
    (root / "images").mkdir()
    (root / "images" / "ok.png").write_bytes(png(60, 30, (200, 40, 40)))
    (root / "images" / "x.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg' onload='alert(1)'/>")
    (root / ".hidden.png").write_bytes(png(10, 10, (0, 0, 0)))
    (tmp_path / "secret.png").write_bytes(png(10, 10, (0, 0, 0)))
    outside = tmp_path / "elsewhere" / "pic.png"
    outside.parent.mkdir()
    outside.write_bytes(png(80, 40, (40, 90, 200)))
    os.symlink(outside, root / "linked.png")
    with sync_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as ex:  # no browser binary installed
            pytest.skip(f"Chromium not available: {ex}")
        page = br.new_page(viewport={"width": 900, "height": 900})
        page.csp_violations, page.failed = [], []
        page.on("console", lambda m: page.csp_violations.append(m.text) if "Content Security Policy" in m.text else None)
        page.on("response", lambda r: page.failed.append((r.url, r.status)) if "/asset/" in r.url else None)
        page.goto(f"http://127.0.0.1:{desk.port}/p/{desk.pid}/")
        page.locator("details.draft summary").first.click()
        page.wait_for_selector(".draft-body img", state="attached")
        page.wait_for_timeout(500)
        yield page
        br.close()


def test_images_render_blocked_ones_do_not_and_click_opens_full_size(browser_page, desk):
    page = browser_page
    imgs = page.eval_on_selector_all(".draft-body img", """els => els.map(i => ({
        alt: i.alt, src: i.getAttribute('src'), loaded: i.complete && i.naturalWidth > 0, w: i.naturalWidth}))""")
    by = {i["alt"]: i for i in imgs}
    assert by["inside"]["loaded"] and by["inside"]["w"] == 60
    assert by["inside"]["src"] == f"/p/{desk.pid}/thumb/images/ok.png"  # the inline copy; click opens the original
    assert by["symlinked in"]["loaded"] and by["symlinked in"]["w"] == 80
    for alt in ("traversal", "svg", "hidden"):  # dropped by the rewrite: no src to load
        assert by[alt]["src"] is None and not by[alt]["loaded"], alt
    assert by["remote"]["src"] == "https://example.invalid/x.png" and not by["remote"]["loaded"]
    assert any("img-src" in m for m in page.csp_violations), page.csp_violations  # the CSP, not the network, stopped it
    assert all(st == 200 for _, st in page.failed), page.failed
    # no image is wider than the page column
    assert page.evaluate("[...document.querySelectorAll('.draft-body img')].every(i => i.getBoundingClientRect().width <= innerWidth)")
    shot = os.environ.get("REVIEW_DESK_SHOT")
    if shot:
        page.screenshot(path=shot, full_page=True)
    with page.expect_popup() as pop:
        page.locator('.draft-body img[alt="inside"]').click()
    popup = pop.value
    popup.wait_for_load_state()
    assert popup.url.endswith(f"/p/{desk.pid}/asset/images/ok.png")
    assert popup.evaluate("document.contentType") == "image/png"
    assert popup.evaluate("window.opener") is None  # noopener


def test_clicking_a_blocked_remote_image_opens_nothing(browser_page):
    page = browser_page
    opened = []
    page.context.on("page", lambda p: opened.append(p))
    page.locator('.draft-body img[alt="remote"]').click()
    page.wait_for_timeout(300)
    assert not opened
