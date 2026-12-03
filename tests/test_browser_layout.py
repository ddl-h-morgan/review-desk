"""Layout in a real browser (Playwright's Chromium): wide drafts reflow into the reading column and never make the page
scroll sideways. Skipped when Playwright or its Chromium isn't installed (dev dependency; `uv run playwright install chromium`)."""
import pytest
from conftest import make_packet

sync_api = pytest.importorskip("playwright.sync_api")

COLS = 14
TABLE = ("| " + " | ".join(f"col{i}" for i in range(COLS)) + " |\n|" + "---|" * COLS + "\n| "
         + " | ".join("some wide cell text here" for _ in range(COLS)) + " |\n")
TOKEN = "a_very_long_unbroken_identifier_" * 8
DRAFT = (f"# Wide\n\n{TABLE}\nInline `{TOKEN}` in prose, and **`{TOKEN}`** in bold.\n\n"
         f"| id | value |\n|---|---|\n| {TOKEN} | ok |\n\n```\n{'x' * 400}\n```\n")


@pytest.fixture
def layout_page(desk):
    make_packet(desk.packet, files={"first-draft.md": DRAFT, "sub/second.md": "plain second draft"})
    with sync_api.sync_playwright() as pw:
        try:
            br = pw.chromium.launch()
        except Exception as ex:
            pytest.skip(f"Chromium not available: {ex}")
        yield lambda width: _open(br, desk, width)
        br.close()


def _open(br, desk, width):
    page = br.new_page(viewport={"width": width, "height": 900})
    page.goto(f"http://127.0.0.1:{desk.port}/p/{desk.pid}/")
    for s in page.locator("details.draft summary").all():
        s.click()
    page.wait_for_selector(".draft-body table", state="attached")
    page.wait_for_timeout(300)
    return page


MEASURE = """() => {
  const rect = e => e.getBoundingClientRect();
  const col = rect(document.querySelector('.wrap'));
  const cards = [...document.querySelectorAll('.card')].map(c => Math.round(rect(c).width));
  const tables = [...document.querySelectorAll('.draft-body table')];
  const pre = document.querySelector('.draft-body pre');
  return {page_overflow: document.documentElement.scrollWidth - innerWidth,
          card_widths: [...new Set(cards)],
          tables_past_card: tables.filter(t => rect(t).right > rect(t.closest('.card')).right + 1).length,
          table_scrolls: tables.filter(t => { const w = t.closest('.table-wrap'); return w.scrollWidth > w.clientWidth + 1; }).length,
          pre_scrolls_inside: pre.scrollWidth > pre.clientWidth, pre_past_card: rect(pre).right > rect(pre.closest('.card')).right + 1,
          wrap_width: Math.round(col.width)}
}"""


@pytest.mark.parametrize("width", [1400, 900, 600])
def test_wide_draft_fits_the_column_and_the_page_never_scrolls_sideways(layout_page, width):
    m = layout_page(width).evaluate(MEASURE)
    assert m["page_overflow"] <= 0, m          # no sideways scroll of the page
    assert len(m["card_widths"]) == 1, m       # one wide draft doesn't stretch the cards (every card is the column width)
    assert m["tables_past_card"] == 0 and m["table_scrolls"] == 0, m   # tables wrap into the column
    assert m["pre_scrolls_inside"] and not m["pre_past_card"], m       # a code block scrolls inside its own box


def test_card_width_is_the_same_with_and_without_an_open_wide_draft(layout_page):
    page = layout_page(1400)
    open_w = page.evaluate("Math.round(document.querySelector('.card').getBoundingClientRect().width)")
    page.evaluate("document.querySelectorAll('details.draft').forEach(d => d.open = false)")
    assert page.evaluate("Math.round(document.querySelector('.card').getBoundingClientRect().width)") == open_w
