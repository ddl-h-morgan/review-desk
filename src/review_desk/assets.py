"""Images in a packet directory, served same-origin at /p/<id>/asset/<relpath>.

What is servable:
  - .png .jpg .jpeg .webp .gif only, and only when the leading bytes match the extension (a script renamed to .png is
    refused). No SVG.
  - a regular file, or a symlink to one, that is named inside the packet directory. A symlink is how a packet author
    brings in an image from elsewhere: it is that explicit step that makes the file servable, and the bytes must still
    sniff as the image type the name claims. A symlinked *directory* is never followed, so nothing is reachable by
    naming a path under it.
  - the path matches ASSET_REL: segments of [A-Za-z0-9._-] that do not start with "." (no "..", no hidden files such as
    .git), no backslash, no encoded form (the route never decodes).

The packet-directory part of the path is opened component by component with O_NOFOLLOW from a directory descriptor, so a
component swapped for a symlink after any check cannot redirect the read: there is no check-then-open gap on that part.
"""
from __future__ import annotations

import errno
import os
import re
import stat
from pathlib import Path

MAX_ASSET_BYTES = 20 * 1024 * 1024
SEGMENT = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
ASSET_REL = rf"(?:{SEGMENT}/)*{SEGMENT}"
_REL_RE = re.compile(ASSET_REL)
EXT_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
_NOT_FOUND = (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES, errno.EINVAL, errno.ENAMETOOLONG)


class AssetError(Exception):
    def __init__(self, code: int, msg: str):
        super().__init__(msg)
        self.code, self.msg = code, msg


def servable_rel(rel: str) -> bool:
    """Is this relative path one the asset route could serve (by name; not whether the file exists)?"""
    return _REL_RE.fullmatch(rel) is not None and Path(rel).suffix.lower() in EXT_TYPES


def sniff(data: bytes) -> str | None:
    """Content type by magic bytes, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _open_final(dir_fd: int, name: str, dir_path: str) -> int:
    """Open the last component. A symlink there is followed once, by reading it and opening what it names (that is the
    packet author's opt-in); every other component was opened without following links."""
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
    try:
        return os.open(name, flags, dir_fd=dir_fd)
    except OSError as ex:
        if ex.errno != errno.ELOOP:
            raise
    target = os.path.realpath(os.path.join(dir_path, os.readlink(name, dir_fd=dir_fd)))
    return os.open(target, flags)


def read_asset(packet_dir: Path, rel: str) -> tuple[bytes, str]:
    """Bytes and content type of an image named inside packet_dir, or AssetError (404 for anything not servable)."""
    if not servable_rel(rel):
        raise AssetError(404, "no such image")
    ctype = EXT_TYPES[Path(rel).suffix.lower()]
    *dirs, name = rel.split("/")
    fds: list[int] = []
    try:
        dir_path = os.path.realpath(packet_dir)
        fd = os.open(dir_path, os.O_RDONLY | os.O_DIRECTORY)
        fds.append(fd)
        for d in dirs:
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            fds.append(fd)
            dir_path = os.path.join(dir_path, d)
        file_fd = _open_final(fd, name, dir_path)
        fds.append(file_fd)
        st = os.fstat(file_fd)
        if not stat.S_ISREG(st.st_mode):
            raise AssetError(404, "no such image")
        if st.st_size > MAX_ASSET_BYTES:
            raise AssetError(413, "image too large")
        with os.fdopen(os.dup(file_fd), "rb") as f:
            data = f.read(MAX_ASSET_BYTES + 1)
    except OSError as ex:
        if ex.errno in _NOT_FOUND or isinstance(ex, (FileNotFoundError, NotADirectoryError)):
            raise AssetError(404, "no such image")
        raise
    finally:
        for f in fds:
            os.close(f)
    if len(data) > MAX_ASSET_BYTES:
        raise AssetError(413, "image too large")
    if sniff(data) != ctype:
        raise AssetError(404, "no such image")
    return data, ctype
