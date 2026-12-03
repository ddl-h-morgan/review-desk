"""The floating decision box in a real browser (Playwright's Chromium): while a draft is open and its Approve/Revise/Drop/
Clear buttons and note field have scrolled off the top, they float just under the sticky bar. Skipped without Playwright
and its Chromium (dev dependency; `uv run playwright install chromium`)."""
import pytest
from conftest import make_packet

sync_api = pytest.importorskip("playwright.sync_api")

LONG = "\n\n".join(f"Paragraph {i}: " + "words and more words to fill a line of the reading column. " * 3 for i in range(70))


@pytest.fixture
def page(desk):
    make_packet(desk.packet, files={"first-draft.md": "# First\n\n" + LONG, "sub/second.md": "# Second\n\n" + LONG})
    with sync_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as ex:
            pytest.skip(f"Chromium not available: {ex}")
        pg = br.new_page(viewport={"width": 900, "height": 700})
        pg.goto(f"http://127.0.0.1:{desk.port}/p/{desk.pid}/")
        pg.wait_for_selector(".card")
        yield pg
        br.close()


def open_draft(page, n):
    page.locator("details.draft summary").nth(n).click()
    page.wait_for_timeout(200)


def scroll_to(page, y):
    page.evaluate(f"window.scrollTo(0, {y})")
    page.wait_for_timeout(250)


def into_draft(page, n, depth=500):
    """Scroll so the n-th card's draft is on screen and its own buttons are well above the window."""
    y = page.evaluate(f"document.querySelectorAll('.card')[{n}].querySelector('.draft-body').getBoundingClientRect().top + scrollY")
    scroll_to(page, y + depth)


FLOATING = ".note-box.floating"
INFO = """() => { const b = document.querySelector('.note-box.floating'); if (!b) return null;
  const r = b.getBoundingClientRect(), bar = document.getElementById('bar').getBoundingClientRect();
  return {card: b.closest('.card').dataset.id, top: r.top, bar_bottom: bar.bottom, bottom: r.bottom, height: window.innerHeight,
          buttons: [...b.querySelectorAll('button[data-decision]')].map(x => x.dataset.decision)} }"""


def test_floats_under_the_bar_with_the_four_buttons_without_focusing_the_note(page):
    open_draft(page, 0)
    assert page.locator(FLOATING).count() == 0  # buttons are in view at the top
    into_draft(page, 0)
    info = page.evaluate(INFO)
    assert info and info["card"] == "first-draft"
    assert abs(info["top"] - (info["bar_bottom"] + 8)) <= 2, info          # just under the sticky bar, not at the bottom
    assert info["bottom"] < info["height"] / 2, info
    assert sorted(info["buttons"]) == ["", "approve", "drop", "revise"], info


def test_does_not_float_while_its_buttons_are_visible_or_the_draft_is_closed(page):
    open_draft(page, 0)
    scroll_to(page, 0)
    assert page.locator(FLOATING).count() == 0
    page.locator("details.draft summary").nth(0).click()  # close it
    page.wait_for_timeout(200)
    scroll_to(page, 600)
    assert page.locator(FLOATING).count() == 0


def test_the_card_does_not_change_height_when_its_box_floats(page):
    open_draft(page, 0)
    h = lambda: page.evaluate("document.querySelector('.card').getBoundingClientRect().height")
    before = h()
    into_draft(page, 0)
    assert page.locator(FLOATING).count() == 1 and abs(h() - before) <= 1


def test_deciding_from_the_floating_box_saves_the_decision(page, desk):
    open_draft(page, 0)
    into_draft(page, 0)
    page.locator(f"{FLOATING} button[data-decision='approve']").click()
    page.wait_for_function("document.querySelector('.card [data-status]').textContent.toLowerCase().includes('approved')")
    st, _, body = desk.get(f"/api/p/{desk.pid}/state")
    import json
    assert json.loads(body)["first-draft"]["decision"] == "approve"
    assert page.locator(f"{FLOATING} button[data-decision='approve']").get_attribute("aria-pressed") == "true"  # same element, in sync


def test_at_most_one_box_floats_while_scrolling_across_two_open_drafts(page):
    open_draft(page, 0)
    open_draft(page, 1)
    total = page.evaluate("document.documentElement.scrollHeight")
    seen = set()
    for y in range(0, total, 180):
        scroll_to(page, y)
        n = page.locator(FLOATING).count()
        assert n <= 1, (y, n)
        info = page.evaluate(INFO)
        if info:
            seen.add(info["card"])
    assert seen == {"first-draft", "second-draft"}  # each card's box took its turn


def test_note_is_one_row_until_it_has_focus(page):
    open_draft(page, 0)
    ta = lambda: page.evaluate("document.querySelector('.card textarea[data-note]').getBoundingClientRect().height")
    normal = ta()
    into_draft(page, 0)
    one_row = ta()
    assert one_row < normal
    page.locator(f"{FLOATING} textarea").focus()
    page.wait_for_timeout(150)
    assert ta() >= normal - 1


def test_the_box_follows_the_bar_when_it_changes_height_and_while_scrolling(page):
    open_draft(page, 0)
    into_draft(page, 0)
    page.mouse.wheel(0, 40)  # another scroll event while it is already floating
    page.wait_for_timeout(250)
    info = page.evaluate(INFO)
    assert abs(info["top"] - (info["bar_bottom"] + 8)) <= 2, info
    page.set_viewport_size({"width": 420, "height": 700})  # the bar wraps onto more lines
    page.wait_for_timeout(400)
    narrow = page.evaluate(INFO)
    assert narrow["bar_bottom"] > info["bar_bottom"], (info, narrow)
    assert abs(narrow["top"] - (narrow["bar_bottom"] + 8)) <= 2, narrow
