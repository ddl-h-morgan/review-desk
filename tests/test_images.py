import os
import struct
import zlib

from conftest import make_packet
from review_desk import render
from review_desk.server import CSP

PNG = (b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
       + struct.pack(">I", 0) + b"IEND" + struct.pack(">I", 0))
CSP_CHECK = "img-src 'self' data:;"


def put(root, rel, data):
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


def test_serves_png(desk):
    put(desk.packet, "images/x.png", PNG)
    st, h, body = desk.get(f"/p/{desk.pid}/asset/images/x.png")
    assert st == 200 and body == PNG
    assert h["Content-Type"] == "image/png"
    assert h["X-Content-Type-Options"] == "nosniff"
    assert h["Cache-Control"] == "private, max-age=60" and h["Content-Security-Policy"] == CSP


def test_csp_unchanged():
    assert CSP_CHECK in CSP and "http" not in CSP.split("img-src")[1].split(";")[0]


def test_traversal_and_absolute(desk):
    (desk.packet.parent / "secret.png").write_bytes(PNG)
    put(desk.packet, "images/x.png", PNG)
    put(desk.packet, "x.png", PNG)  # so a decoded %78 would find a file
    for rel in ("../secret.png", "%2e%2e/secret.png", "images/..%2f..%2fsecret.png", "%2Fetc/x.png", "a//b.png",
                "..%5csecret.png", "images/%2e%2e/x.png", "images/x.png%00.txt", "images/x.png/", "%78.png", "images/%78.png", "images/./x.png"):
        assert desk.get(f"/p/{desk.pid}/asset/{rel}")[0] == 404, rel


def test_extension_allowlist_and_magic(desk):
    put(desk.packet, "a.svg", b"<svg onload=alert(1)/>")
    put(desk.packet, "b.png", b"<script>alert(1)</script>")
    put(desk.packet, "c.jpg", PNG)  # extension/magic mismatch
    for n in ("a.svg", "b.png", "c.jpg", "review.toml", "first-draft.md"):
        assert desk.get(f"/p/{desk.pid}/asset/{n}")[0] == 404, n


def test_symlinked_in_image_is_served(desk, tmp_path):
    """A symlink in the packet directory is the opt-in for an image that lives elsewhere."""
    outside = put(tmp_path / "out", "o.png", PNG)
    os.symlink(outside, desk.packet / "link.png")
    st, h, body = desk.get(f"/p/{desk.pid}/asset/link.png")
    assert st == 200 and body == PNG and h["Content-Type"] == "image/png"


def test_symlink_relative_and_chained(desk, tmp_path):
    outside = put(tmp_path / "out", "o.png", PNG)
    os.symlink(outside, tmp_path / "out" / "hop.png")
    os.symlink(tmp_path / "out" / "hop.png", desk.packet / "chain.png")
    put(desk.packet, "sub/real.png", PNG)
    os.symlink("real.png", desk.packet / "sub" / "rel.png")  # relative target, resolved beside the link
    assert desk.get(f"/p/{desk.pid}/asset/chain.png")[0] == 200
    assert desk.get(f"/p/{desk.pid}/asset/sub/rel.png")[0] == 200


def test_symlink_must_still_be_an_image(desk, tmp_path):
    """Pointing a .png name at a secret file leaks nothing: the bytes must sniff as the claimed image type."""
    secret = put(tmp_path / "out", "id_rsa", b"-----BEGIN OPENSSH PRIVATE KEY-----")
    os.symlink(secret, desk.packet / "key.png")
    os.symlink(tmp_path / "out", desk.packet / "dirlink.png")  # a directory
    os.symlink(tmp_path / "out" / "missing.png", desk.packet / "dangling.png")
    for n in ("key.png", "dirlink.png", "dangling.png"):
        assert desk.get(f"/p/{desk.pid}/asset/{n}")[0] == 404, n


def test_symlinked_directory_is_never_followed(desk, tmp_path):
    outside = put(tmp_path / "out", "o.png", PNG)
    os.symlink(outside.parent, desk.packet / "dirlink")
    put(desk.packet, "real/x.png", PNG)
    os.symlink(desk.packet / "real", desk.packet / "alias")  # even one that stays inside the packet
    assert desk.get(f"/p/{desk.pid}/asset/dirlink/o.png")[0] == 404
    assert desk.get(f"/p/{desk.pid}/asset/alias/x.png")[0] == 404
    assert desk.get(f"/p/{desk.pid}/asset/real/x.png")[0] == 200


def test_hidden_files_and_dirs_not_served(desk):
    put(desk.packet, ".hidden.png", PNG)
    put(desk.packet, ".git/x.png", PNG)
    assert desk.get(f"/p/{desk.pid}/asset/.hidden.png")[0] == 404
    assert desk.get(f"/p/{desk.pid}/asset/.git/x.png")[0] == 404


def test_not_a_regular_file(desk):
    os.mkfifo(desk.packet / "pipe.png")
    os.mkdir(desk.packet / "d.png")
    for n in ("pipe.png", "d.png"):
        assert desk.get(f"/p/{desk.pid}/asset/{n}")[0] == 404, n


def test_toctou_directory_swapped_for_symlink_after_start(tmp_path, monkeypatch):
    """The path is opened component by component without following links: a directory swapped for a symlink after
    the walk begins is refused, not followed."""
    import pytest
    from review_desk import assets
    root = tmp_path / "packet"
    outside = put(tmp_path / "out", "x.png", PNG)
    put(root, "sub/x.png", PNG)
    real_open, swapped = os.open, []

    def racing_open(path, flags, *a, **kw):
        if path == "sub" and not swapped:  # just before the component is opened
            swapped.append(1)
            (root / "sub" / "x.png").unlink()
            (root / "sub").rmdir()
            os.symlink(outside.parent, root / "sub")
        return real_open(path, flags, *a, **kw)

    monkeypatch.setattr(assets.os, "open", racing_open)
    with pytest.raises(assets.AssetError) as ex:
        assets.read_asset(root, "sub/x.png")
    assert swapped and ex.value.code == 404


def test_final_component_swapped_for_symlink_is_still_a_name_in_the_packet(tmp_path, monkeypatch):
    """A file swapped for a symlink at the last step is the allowed opt-in form, so it is read via the link's target
    with the same image checks (a non-image target is still refused)."""
    import pytest
    from review_desk import assets
    root = tmp_path / "packet"
    secret = put(tmp_path / "out", "id_rsa", b"-----BEGIN KEY-----")
    put(root, "x.png", PNG)
    real_open, swapped = os.open, []

    def racing_open(path, flags, *a, **kw):
        if path == "x.png" and not swapped:
            swapped.append(1)
            (root / "x.png").unlink()
            os.symlink(secret, root / "x.png")
        return real_open(path, flags, *a, **kw)

    monkeypatch.setattr(assets.os, "open", racing_open)
    with pytest.raises(assets.AssetError):
        assets.read_asset(root, "x.png")
    assert swapped


def test_no_path_resolve_gap(monkeypatch, tmp_path):
    """Pins the mechanism: containment comes from O_NOFOLLOW opens, not a resolve() check followed by an open."""
    from pathlib import Path
    from review_desk import assets
    (tmp_path / "a.png").write_bytes(PNG)
    monkeypatch.setattr(Path, "resolve", lambda *a, **k: (_ for _ in ()).throw(AssertionError("resolve used")))
    assert assets.read_asset(tmp_path, "a.png")[1] == "image/png"


def test_read_error_other_than_missing_is_not_swallowed(monkeypatch, tmp_path):
    import errno
    import pytest
    from review_desk import assets
    (tmp_path / "a.png").write_bytes(PNG)

    def boom(*a, **k):
        raise OSError(errno.EIO, "io")
    monkeypatch.setattr(assets.os, "fstat", boom)
    with pytest.raises(OSError):
        assets.read_asset(tmp_path, "a.png")


def test_etag_304(desk):
    put(desk.packet, "x.png", PNG)
    _, h, _ = desk.get(f"/p/{desk.pid}/asset/x.png")
    st, _, body = desk.get(f"/p/{desk.pid}/asset/x.png", headers={"If-None-Match": h["ETag"]})
    assert st == 304 and body == b""


def test_other_routes_still_no_store(desk):
    assert desk.get(f"/p/{desk.pid}/")[1]["Cache-Control"] == "no-store"


def test_unregistered_packet(desk):
    put(desk.packet, "x.png", PNG)
    assert desk.get("/p/nope/asset/x.png")[0] == 404


def test_size_cap(desk, monkeypatch):
    from review_desk import assets
    monkeypatch.setattr(assets, "MAX_ASSET_BYTES", 10)
    put(desk.packet, "big.png", PNG)
    assert desk.get(f"/p/{desk.pid}/asset/big.png")[0] == 413


def test_markdown_rewrite():
    h = render.md("![alt](images/x.png)", pid="pid1")
    assert 'src="/p/pid1/thumb/images/x.png"' in h and 'data-full="/p/pid1/asset/images/x.png"' in h and 'loading="lazy"' in h
    h = render.md("![a](x%20y.png)", pid="pid1", rel_dir="sub")
    assert "src=" not in h  # a space (or any %-escape) is not a name the asset route serves


def test_markdown_rejects_bad_images():
    for src in ("../x.png", "/etc/x.png", "javascript:alert(1)", "x.png?a=1", "data:image/svg+xml;base64,AAAA", "data:text/html;base64,AAAA", ".hidden.png", "a b.png", "x.svg"):
        assert "src=" not in render.md(f"![a]({src})", pid="pid1"), src
    assert "src=" not in render.md("![a](x.png)")  # no packet context
    assert 'src="data:image/png;base64,AAAA"' in render.md("![a](data:image/png;base64,AAAA)", pid="p")
    assert 'src="https://e.com/x.png"' in render.md("![a](https://e.com/x.png)", pid="p")  # CSP blocks loading


def test_draft_in_subdir_and_page(desk):
    put(desk.packet, "sub/pic.png", PNG)
    (desk.packet / "sub" / "second.md").write_text("![p](pic.png)")
    st, _, body = desk.get(f"/api/p/{desk.pid}/drafts/second-draft")
    assert f"/p/{desk.pid}/asset/sub/pic.png" in body.decode()


def test_data_image_must_end_at_the_end(  ):
    from review_desk.render import _image_src
    assert _image_src("data:image/png;base64,AAAA", {}) is not None
    assert _image_src("data:image/png;base64,AAAA\n", {}) is None


def test_route_pattern_itself_refuses_dots_and_escapes():
    """The route table (not just the handler) never routes a dot segment, an encoded character or a backslash."""
    from review_desk.server import ROUTES_GET
    pat = next(r for r, name in ROUTES_GET if name == "asset")
    assert pat.match("/p/pid/asset/images/x.png")
    for rel in ("../x.png", "a/../x.png", ".hidden.png", ".git/x.png", "a/%2e%2e/x.png", "%78.png", "a%2fb.png",
                "a\\b.png", "a b.png", "a//b.png", "a/", ""):
        assert not pat.match(f"/p/pid/asset/{rel}"), rel


def test_every_open_after_the_root_refuses_links(tmp_path, monkeypatch):
    """Pins O_NOFOLLOW on each component and on the symlink target: record the flags of every os.open."""
    import os as _os
    from review_desk import assets
    put(tmp_path / "packet", "sub/x.png", PNG)
    put(tmp_path / "out", "o.png", PNG)
    os.symlink(tmp_path / "out" / "o.png", tmp_path / "packet" / "sub" / "l.png")
    calls, real = [], _os.open
    monkeypatch.setattr(assets.os, "open", lambda p, f, *a, **k: (calls.append(f), real(p, f, *a, **k))[1])
    assets.read_asset(tmp_path / "packet", "sub/x.png")
    assets.read_asset(tmp_path / "packet", "sub/l.png")
    assert calls[0] & _os.O_NOFOLLOW == 0  # the packet directory itself may be reached through a link (e.g. /tmp)
    # call 1: root, sub, file. call 2: root, sub, the link itself (ELOOP), then the link's target.
    rest = [c for i, c in enumerate(calls) if i not in (0, 3)]
    assert len(calls) == 7 and all(c & _os.O_NOFOLLOW for c in rest), calls


def test_read_is_bounded_even_if_the_size_check_was_raced(monkeypatch, tmp_path):
    """A file that grows after fstat is still capped."""
    import pytest
    from review_desk import assets
    (tmp_path / "a.png").write_bytes(PNG)
    monkeypatch.setattr(assets, "MAX_ASSET_BYTES", 10)
    real = os.fstat

    class Small:
        def __init__(self, st):
            self.st_mode, self.st_size = st.st_mode, 0
    monkeypatch.setattr(assets.os, "fstat", lambda fd: Small(real(fd)))
    with pytest.raises(assets.AssetError) as ex:
        assets.read_asset(tmp_path, "a.png")
    assert ex.value.code == 413


def test_read_asks_for_at_most_the_cap_plus_one(monkeypatch, tmp_path):
    """The memory bound: never a bare read() of whatever the file has become."""
    from review_desk import assets
    (tmp_path / "a.png").write_bytes(PNG)
    asked, real = [], os.fdopen

    class Spy:
        def __init__(self, f):
            self.f = f
        def __enter__(self):
            return self
        def __exit__(self, *a):
            self.f.close()
        def read(self, n=-1):
            asked.append(n)
            return self.f.read(n)
    monkeypatch.setattr(assets.os, "fdopen", lambda *a, **k: Spy(real(*a, **k)))
    assets.read_asset(tmp_path, "a.png")
    assert asked == [assets.MAX_ASSET_BYTES + 1]
