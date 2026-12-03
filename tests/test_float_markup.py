"""The card markup the floating box relies on (render.py): the decision buttons, the dependency confirm and the note all sit
inside the one note-box that page.js floats."""
from conftest import make_packet
from review_desk import render
from review_desk.manifest import load

MANIFEST = '''title = "t"
[[items]]
id = "a"
title = "A"
[[items]]
id = "b"
title = "B"
depends_on = ["a"]
'''


def _card(html, item):
    start = html.index(f'<article class="card" data-id="{item}"')
    return html[start:html.index("</article>", start)]


def test_buttons_confirm_and_note_share_the_floating_box(tmp_path):
    html = render.packet_page("pid", load(make_packet(tmp_path / "p", MANIFEST, files={})))
    for item in ("a", "b"):
        card = _card(html, item)
        slot = card[card.index('<div class="note-slot">'):card.index('<details class="earlier"')]
        box = slot[slot.index('<div class="note-box">'):]
        assert box.index('class="decide"') < box.index("<textarea")
        assert box.count('data-decision="') == 4
    b = _card(html, "b")
    box = b[b.index('<div class="note-box">'):b.index('<details class="earlier"')]
    assert box.index('class="decide"') < box.index("data-dep-confirm") < box.index("<textarea")  # the confirm floats with them
    assert 'class="decide"' not in b[:b.index('<div class="note-slot">')]  # and nothing else holds a second set of buttons
