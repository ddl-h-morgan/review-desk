"""Inline copies of packet images that stay under INLINE_CAP bytes, served at /p/<id>/thumb/<relpath>.

Pillow is optional (`uv sync --extra images`, or any environment that has it). With it, an image over the cap, or wider
than SIDES[0], is shrunk (longest side 1600, then 1200, 900, 640, 480) and re-encoded until it fits: JPEG stays JPEG, WEBP
stays WEBP, PNG stays PNG while that fits and becomes JPEG when it has no transparency and PNG won't fit, and a GIF
becomes a still PNG. Without Pillow an image over the cap is refused (413, with a message the page shows in its place);
one under the cap is passed through. An image Pillow can't decode is passed through under the cap and refused (404) over it. The original is always available at the asset route (it opens on click).

Resized copies are cached under $REVIEW_DESK_STATE/thumbs/<sha256 of the original>.<ext>, pruned oldest-first past
CACHE_LIMIT. The cache name comes only from a hash, never from the request path.
"""
from __future__ import annotations

import errno
import hashlib
import io
import os
import tempfile
from pathlib import Path

try:
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 100_000_000  # beyond this Pillow raises DecompressionBombError for us to refuse
except Exception:  # not installed (or unusable): pass-through mode
    Image = ImageOps = None

INLINE_CAP = 2 * 1024 * 1024
SIDES = (1600, 1200, 900, 640, 480)
CACHE_LIMIT = 200 * 1024 * 1024
_EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
_TYPE = {v: k for k, v in _EXT.items()}


class ThumbError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def available() -> bool:
    return Image is not None


def _mb(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{n / 1024:.0f} KB"


def _cached(cache: Path, key: str):
    for ext, ctype in _TYPE.items():
        f = cache / (key + ext)
        try:
            data = f.read_bytes()
        except OSError:
            continue
        try:
            os.utime(f)  # recently used
        except OSError:
            pass
        return data, ctype
    return None


def _store(cache: Path, key: str, data: bytes, ctype: str) -> None:
    try:
        cache.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache, prefix=".t-", suffix=".tmp")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, cache / (key + _EXT[ctype]))
        files = sorted((p for p in cache.iterdir() if p.suffix in _TYPE), key=lambda p: p.stat().st_mtime)
        total = sum(p.stat().st_size for p in files)
        while files and total > CACHE_LIMIT:
            old = files.pop(0)
            total -= old.stat().st_size
            old.unlink(missing_ok=True)
    except OSError:
        pass  # the cache is an optimisation: a read-only or full state dir must not break the page


def _encode(im, ctype: str, q: int = 85):
    """(bytes, type) for the image in the format rules above, trying PNG before JPEG for a PNG."""
    out = io.BytesIO()
    if ctype == "image/webp":
        im.save(out, "WEBP", quality=q)
        return out.getvalue(), "image/webp"
    has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
    if ctype in ("image/png", "image/gif"):
        im.save(out, "PNG", optimize=True)
        if len(out.getvalue()) <= INLINE_CAP or has_alpha:
            return out.getvalue(), "image/png"
        out = io.BytesIO()
    im.convert("RGB").save(out, "JPEG", quality=q, optimize=True)
    return out.getvalue(), "image/jpeg"


def inline_copy(data: bytes, ctype: str, cache_dir: Path) -> tuple[bytes, str]:
    """The bytes and content type to show inline for an image whose original is `data`, or ThumbError."""
    if Image is None:
        if len(data) <= INLINE_CAP:
            return data, ctype
        raise ThumbError(413, f"image is {_mb(len(data))}, the inline cap is {_mb(INLINE_CAP)}: resize it, "
                              "or install Pillow (uv sync --extra images) so the desk can")
    key = hashlib.sha256(data).hexdigest()[:40]
    hit = _cached(Path(cache_dir), key)
    if hit:
        return hit
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Image.DecompressionBombError:
        raise ThumbError(413, "image has too many pixels to resize")
    except Exception:  # Pillow can't read it: a small one is passed through (the browser may still), a big one is refused
        if len(data) <= INLINE_CAP:
            return data, ctype
        raise ThumbError(404, "image can't be decoded, and it is over the inline cap")
    if len(data) <= INLINE_CAP and max(im.size) <= SIDES[0]:
        return data, ctype  # already small enough: show the original, animation and all
    im = ImageOps.exif_transpose(im)
    for side in SIDES:
        small = im.copy()
        small.thumbnail((side, side), Image.LANCZOS)
        out, out_type = _encode(small, ctype)
        if len(out) <= INLINE_CAP:
            _store(Path(cache_dir), key, out, out_type)
            return out, out_type
    raise ThumbError(413, f"image can't be reduced under {_mb(INLINE_CAP)}")
