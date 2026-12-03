import io
import os
import random

import pytest
from conftest import make_packet

from review_desk import thumbs
from test_images import PNG, put

PIL = pytest.importorskip("PIL", reason="Pillow is the optional resizer") if False else None
try:
    from PIL import Image
except Exception:  # pragma: no cover
    Image = None
needs_pillow = pytest.mark.skipif(Image is None, reason="Pillow not installed")


def noisy_png(w=800, h=600, alpha=False):
    rnd = random.Random(7)
    im = Image.new("RGBA" if alpha else "RGB", (w, h))
    im.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256)) + ((200,) if alpha else ()) for _ in range(w * h)])
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()


def encode(fmt, size=(300, 200), color=(120, 30, 30)):
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt)
    return out.getvalue()


@pytest.fixture
def small_cap(monkeypatch):
    monkeypatch.setattr(thumbs, "INLINE_CAP", 300_000)


# ---- without Pillow: pass through under the cap, refuse over it ----

@pytest.fixture
def no_pillow(monkeypatch):
    monkeypatch.setattr(thumbs, "Image", None)


def test_without_pillow_small_passes_over_cap_is_refused(no_pillow, tmp_path):
    assert thumbs.inline_copy(PNG, "image/png", tmp_path) == (PNG, "image/png")
    big = PNG + b"\0" * (thumbs.INLINE_CAP + 1)
    with pytest.raises(thumbs.ThumbError) as ex:
        thumbs.inline_copy(big, "image/png", tmp_path)
    assert ex.value.code == 413 and "2.0 MB" in ex.value.msg and "Pillow" in ex.value.msg


def test_without_pillow_over_cap_thumb_is_413_text_but_original_still_served(no_pillow, desk, monkeypatch):
    monkeypatch.setattr(thumbs, "INLINE_CAP", 100)
    put(desk.packet, "big.png", PNG + b"\0" * 500)
    st, h, body = desk.get(f"/p/{desk.pid}/thumb/big.png")
    assert st == 413 and h["Content-Type"].startswith("text/plain") and b"inline cap" in body
    assert h["X-Content-Type-Options"] == "nosniff"
    st, _, body = desk.get(f"/p/{desk.pid}/asset/big.png")
    assert st == 200 and body.startswith(b"\x89PNG")


# ---- with Pillow ----

@needs_pillow
def test_resized_png_fits_the_cap_and_decodes(small_cap, tmp_path):
    data = noisy_png()
    assert len(data) > thumbs.INLINE_CAP
    out, ctype = thumbs.inline_copy(data, "image/png", tmp_path)
    assert len(out) <= thumbs.INLINE_CAP and ctype in ("image/jpeg", "image/png")
    im = Image.open(io.BytesIO(out))
    assert max(im.size) < 800  # smaller than the original


@needs_pillow
def test_formats_keep_their_kind(small_cap, tmp_path):
    big_jpeg = io.BytesIO()
    Image.frombytes("RGB", (800, 600), os.urandom(800 * 600 * 3)).save(big_jpeg, "JPEG", quality=95)
    out, ctype = thumbs.inline_copy(big_jpeg.getvalue(), "image/jpeg", tmp_path)
    assert ctype == "image/jpeg" and len(out) <= thumbs.INLINE_CAP
    big_webp = io.BytesIO()
    Image.frombytes("RGB", (800, 600), os.urandom(800 * 600 * 3)).save(big_webp, "WEBP", quality=95)
    out, ctype = thumbs.inline_copy(big_webp.getvalue(), "image/webp", tmp_path)
    assert ctype == "image/webp" and len(out) <= thumbs.INLINE_CAP
    gif = io.BytesIO()
    Image.frombytes("RGB", (800, 600), os.urandom(800 * 600 * 3)).convert("P").save(gif, "GIF")
    assert len(gif.getvalue()) > thumbs.INLINE_CAP
    out, ctype = thumbs.inline_copy(gif.getvalue(), "image/gif", tmp_path)
    assert ctype in ("image/png", "image/jpeg") and len(out) <= thumbs.INLINE_CAP


@needs_pillow
def test_transparent_png_stays_png(monkeypatch, tmp_path):
    """Measured while writing this: the 1000x700 PNG is 1.15 MB (900 px: 0.88 MB, 640 px: 0.40 MB) and its full-size JPEG is
    34 KB. With a 500 KB cap only a smaller PNG fits; a JPEG would fit at full size but would drop the transparency."""
    rnd = random.Random(5)
    w, h = 1000, 700
    im = Image.new("RGBA", (w, h))
    im.putdata([(min(255, x * 255 // w + rnd.randrange(8)), min(255, y * 255 // h + rnd.randrange(8)),
                 min(255, (x + y) * 255 // (w + h) + rnd.randrange(8)), 180) for y in range(h) for x in range(w)])
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    monkeypatch.setattr(thumbs, "INLINE_CAP", 500_000)
    assert len(buf.getvalue()) > thumbs.INLINE_CAP
    out, ctype = thumbs.inline_copy(buf.getvalue(), "image/png", tmp_path)
    assert ctype == "image/png" and len(out) <= thumbs.INLINE_CAP and Image.open(io.BytesIO(out)).mode == "RGBA"


@needs_pillow
def test_small_enough_is_passed_through_unchanged(tmp_path):
    data = encode("PNG")
    assert thumbs.inline_copy(data, "image/png", tmp_path) == (data, "image/png")
    assert not list(tmp_path.iterdir())  # nothing cached for a pass-through


@needs_pillow
def test_wider_than_the_side_limit_is_resized_even_when_under_the_cap(tmp_path):
    data = encode("PNG", size=(2400, 20))
    assert len(data) < thumbs.INLINE_CAP
    out, ctype = thumbs.inline_copy(data, "image/png", tmp_path)
    assert max(Image.open(io.BytesIO(out)).size) <= thumbs.SIDES[0] and out != data


@needs_pillow
def test_cache_is_used_named_by_hash_and_pruned(small_cap, tmp_path, monkeypatch):
    data = noisy_png()
    out1, _ = thumbs.inline_copy(data, "image/png", tmp_path)
    files = [p for p in tmp_path.iterdir()]
    assert len(files) == 1 and files[0].stem == __import__("hashlib").sha256(data).hexdigest()[:40]
    monkeypatch.setattr(thumbs.Image, "open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("decoded again")))
    assert thumbs.inline_copy(data, "image/png", tmp_path)[0] == out1  # from the cache, no decode
    monkeypatch.undo()
    monkeypatch.setattr(thumbs, "INLINE_CAP", 300_000)
    monkeypatch.setattr(thumbs, "CACHE_LIMIT", len(out1) + 10)
    thumbs.inline_copy(noisy_png(820, 610), "image/png", tmp_path)
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) <= len(out1) + 10 and len(list(tmp_path.iterdir())) == 1


@needs_pillow
def test_unwritable_cache_does_not_break_the_image(small_cap, tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    out, _ = thumbs.inline_copy(noisy_png(), "image/png", blocker / "thumbs")
    assert len(out) <= thumbs.INLINE_CAP


@needs_pillow
def test_too_many_pixels_and_undecodable(monkeypatch, tmp_path):
    monkeypatch.setattr(thumbs.Image, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(thumbs.ThumbError) as ex:
        thumbs.inline_copy(encode("PNG", size=(300, 200)), "image/png", tmp_path)
    assert ex.value.code == 413 and "pixels" in ex.value.msg
    monkeypatch.undo()
    junk = PNG[:20] + b"garbage" * 10
    assert thumbs.inline_copy(junk, "image/png", tmp_path) == (junk, "image/png")  # small: passed through
    with pytest.raises(thumbs.ThumbError) as ex:
        thumbs.inline_copy(junk + b"\0" * (thumbs.INLINE_CAP + 1), "image/png", tmp_path)  # big: refused
    assert ex.value.code == 404


@needs_pillow
def test_cannot_shrink_enough_is_413(monkeypatch, tmp_path):
    monkeypatch.setattr(thumbs, "INLINE_CAP", 10)
    with pytest.raises(thumbs.ThumbError) as ex:
        thumbs.inline_copy(noisy_png(200, 200), "image/png", tmp_path)
    assert ex.value.code == 413 and "reduced" in ex.value.msg


# ---- the route ----

@needs_pillow
def test_thumb_route_serves_a_resized_copy_with_the_image_headers(desk, small_cap, state_dir):
    put(desk.packet, "images/big.png", noisy_png())
    st, h, body = desk.get(f"/p/{desk.pid}/thumb/images/big.png")
    assert st == 200 and len(body) <= thumbs.INLINE_CAP and h["Content-Type"] in ("image/jpeg", "image/png")
    assert h["X-Content-Type-Options"] == "nosniff" and h["Cache-Control"] == "private, max-age=60" and "ETag" in h
    st, _, orig = desk.get(f"/p/{desk.pid}/asset/images/big.png")
    assert st == 200 and len(orig) > len(body)  # the original is still there
    assert (state_dir / "thumbs").is_dir()
    st, _, b2 = desk.get(f"/p/{desk.pid}/thumb/images/big.png", headers={"If-None-Match": h["ETag"]})
    assert st == 304 and b2 == b""


def test_thumb_route_uses_the_asset_rules(desk, tmp_path):
    put(desk.packet, "images/x.png", PNG)
    (desk.packet.parent / "secret.png").write_bytes(PNG)
    secret = put(tmp_path / "out", "id_rsa", b"-----BEGIN KEY-----")
    os.symlink(secret, desk.packet / "key.png")
    os.symlink(put(tmp_path / "out", "o.png", PNG), desk.packet / "link.png")
    assert desk.get(f"/p/{desk.pid}/thumb/images/x.png")[0] == 200
    assert desk.get(f"/p/{desk.pid}/thumb/link.png")[0] == 200  # symlink opt-in
    for rel in ("../secret.png", "%2e%2e/secret.png", ".hidden.png", "a%20b.png", "key.png", "images/x.svg", "images/%78.png"):
        assert desk.get(f"/p/{desk.pid}/thumb/{rel}")[0] == 404, rel
    assert desk.get("/p/nope/thumb/images/x.png")[0] == 404


def test_thumb_route_pattern_matches_the_asset_pattern():
    from review_desk.server import ROUTES_GET
    pat = next(r for r, n in ROUTES_GET if n == "thumb")
    assert pat.match("/p/pid/thumb/images/x.png")
    for rel in ("../x.png", ".hidden.png", "a/%2e%2e/x.png", "a b.png", "a//b.png", ""):
        assert not pat.match(f"/p/pid/thumb/{rel}"), rel


def test_markdown_shows_the_thumb_and_opens_the_original():
    from review_desk import render
    h = render.md("![a](images/x.png)", pid="p1")
    assert 'src="/p/p1/thumb/images/x.png"' in h and 'data-full="/p/p1/asset/images/x.png"' in h
    h = render.md("![a](https://e.com/x.png)", pid="p1")
    assert "data-full" not in h and "/thumb/" not in h  # remote and data: images are left alone


@needs_pillow
def test_pixel_limit_is_set_at_import():
    assert thumbs.Image.MAX_IMAGE_PIXELS == 100_000_000
