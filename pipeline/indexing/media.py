"""Intrinsic pixel sizes of the images the detail page and hub lay out.

The frontend reserves each image's box before it loads (width/height
attributes, aspect-ratio) so nothing below it moves when the bytes arrive;
without the sizes, the mobile detail page shifted its whole info column down
by the pose height (Cloudflare RUM: CLS poor on 282 of 289 mobile views).

Sizes are read from the file headers only (PNG IHDR, WebP VP8/VP8L/VP8X,
WebM Tracks > Video), never by decoding, so this step stays fast on a full
roster.
"""
from __future__ import annotations

import struct
from pathlib import Path


def image_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of a PNG or WebP from its header, or None if unknown."""
    try:
        with open(path, "rb") as f:
            h = f.read(32)
    except OSError:
        return None
    if h[:8] == b"\x89PNG\r\n\x1a\n" and h[12:16] == b"IHDR":
        w, hh = struct.unpack(">II", h[16:24])
        return (w, hh) if w and hh else None
    if len(h) >= 30 and h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        kind = h[12:16]
        if kind == b"VP8X":                       # extended (animated, alpha)
            w = 1 + int.from_bytes(h[24:27], "little")
            hh = 1 + int.from_bytes(h[27:30], "little")
            return (w, hh)
        if kind == b"VP8 " and h[23:26] == b"\x9d\x01\x2a":   # lossy key frame
            w, hh = struct.unpack("<HH", h[26:30])
            return (w & 0x3FFF, hh & 0x3FFF)
        if kind == b"VP8L" and h[20] == 0x2F:     # lossless
            b = int.from_bytes(h[21:25], "little")
            return ((b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1)
    return None


def _vint(b: bytes, i: int, strip: bool) -> tuple[int, int]:
    """EBML variable-length integer at b[i] -> (value, next index)."""
    first = b[i]
    n = 1
    while n <= 8 and not first & (0x80 >> (n - 1)):
        n += 1
    if n > 8 or i + n > len(b):
        raise ValueError("bad vint")
    v = first & ((0x80 >> (n - 1)) - 1) if strip else first
    for k in range(1, n):
        v = (v << 8) | b[i + k]
    return v, i + n


def webm_size(path: Path) -> tuple[int, int] | None:
    """(PixelWidth, PixelHeight) of a WebM's first video track, or None."""
    try:
        with open(path, "rb") as f:
            b = f.read(256 * 1024)               # Tracks sits before the clusters
    except OSError:
        return None
    # Masters to descend into: Segment, Tracks, TrackEntry, Video.
    masters = {0x18538067, 0x1654AE6B, 0xAE, 0xE0}
    i, w, h = 0, None, None
    try:
        while i < len(b) - 2:
            eid, j = _vint(b, i, strip=False)
            size, k = _vint(b, j, strip=True)
            if eid in masters:
                i = k                             # step inside
                continue
            if eid in (0xB0, 0xBA):               # PixelWidth / PixelHeight
                v = int.from_bytes(b[k:k + size], "big")
                if eid == 0xB0: w = v
                else: h = v
                if w and h:
                    return (w, h)
            if eid == 0x1F43B675:                 # Cluster: past the headers
                break
            i = k + size
    except (ValueError, IndexError):
        return None
    return None


def media_size(path: Path) -> tuple[int, int] | None:
    return webm_size(path) if path.suffix.lower() == ".webm" else image_size(path)


def attach_media_sizes(site_root: Path, units: dict) -> int:
    """Set pose_wh / thumb_wh / intimacy_wh ([w, h]) and skills_wh /
    artworks_wh (lists parallel to skills / artworks, null where unknown) on
    every unit. Returns how many units got a pose size.

    Also the display-sized WebP derivatives of the pose and hub thumb
    (`pipeline/derive_images.py`): pose_webp / pose_webp_wh and thumb_webp /
    thumb_webp_wh. The frontend paints those and keeps the PNG as the
    full-resolution link, so both sizes are needed; when a derivative is
    missing the fields are omitted and the frontend falls back to the PNG."""
    n = 0
    for u in units.values():
        for key, out in (("pose", "pose_wh"), ("thumb", "thumb_wh"),
                         ("intimacy", "intimacy_wh")):
            rel = (u.get(key) or "").split("?")[0]   # intimacy carries ?v=
            wh = media_size(site_root / rel) if rel else None
            if wh:
                u[out] = list(wh)
                n += key == "pose"
            else:
                u.pop(out, None)
        for key, out, out_wh in (("pose", "pose_webp", "pose_webp_wh"),
                                 ("thumb", "thumb_webp", "thumb_webp_wh")):
            rel = u.get(key) or ""
            webp = rel[:-4] + ".webp" if rel.lower().endswith(".png") else ""
            wh = image_size(site_root / webp) if webp else None
            if wh:
                u[out], u[out_wh] = webp, list(wh)
            else:
                u.pop(out, None)
                u.pop(out_wh, None)
        for key, out in (("skills", "skills_wh"), ("artworks", "artworks_wh")):
            sizes = [image_size(site_root / s) for s in (u.get(key) or [])]
            if any(sizes):
                u[out] = [list(s) if s else None for s in sizes]
            else:
                u.pop(out, None)
    return n
