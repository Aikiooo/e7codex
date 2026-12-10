"""pipeline/indexing/media.py: pixel sizes read from file headers.

The frontend reserves image boxes from these sizes (units.json pose_wh,
thumb_wh, intimacy_wh, skills_wh, artworks_wh), so a wrong size is a layout
bug. Run from the repo root:

    python -m pytest tests/test_media_sizes.py -q
"""
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from e7lib.bootstrap import add_source_dirs  # noqa: E402

add_source_dirs(REPO)

from indexing.media import attach_media_sizes, image_size, media_size, webm_size  # noqa: E402


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", w, h) + b"\x08\x06\x00\x00\x00"


def _riff(chunk, payload):
    body = b"WEBP" + chunk + struct.pack("<I", len(payload)) + payload
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _webp_vp8x(w, h):
    return _riff(b"VP8X", b"\x10\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little"))


def _webp_vp8(w, h):
    return _riff(b"VP8 ", b"\x00\x00\x00" + b"\x9d\x01\x2a" + struct.pack("<HH", w, h) + b"\x00" * 4)


def _webp_vp8l(w, h):
    bits = (w - 1) | ((h - 1) << 14)
    return _riff(b"VP8L", b"\x2f" + bits.to_bytes(4, "little") + b"\x00" * 12)


def _ebml(eid: bytes, payload: bytes) -> bytes:
    n = len(payload)
    assert n < 0x7F
    return eid + bytes([0x80 | n]) + payload


def _webm(w, h):
    header = _ebml(b"\x1a\x45\xdf\xa3", _ebml(b"\x42\x82", b"webm"))
    video = _ebml(b"\xe0", _ebml(b"\xb0", w.to_bytes(2, "big")) + _ebml(b"\xba", h.to_bytes(2, "big")))
    track = _ebml(b"\xae", _ebml(b"\xd7", b"\x01") + video)
    tracks = _ebml(b"\x16\x54\xae\x6b", track)
    info = _ebml(b"\x15\x49\xa9\x66", _ebml(b"\x2a\xd7\xb1", b"\x0f\x42\x40"))
    # Segment with "unknown" size (all ones), as live-muxed WebMs carry.
    segment = b"\x18\x53\x80\x67" + b"\x01\xff\xff\xff\xff\xff\xff\xff" + info + tracks
    return header + segment


def test_png(tmp_path):
    p = tmp_path / "a.png"; p.write_bytes(_png(1950, 3120))
    assert image_size(p) == (1950, 3120)


def test_webp_variants(tmp_path):
    for name, data, wh in (("x.webp", _webp_vp8x(1280, 723), (1280, 723)),
                           ("y.webp", _webp_vp8(1580, 720), (1580, 720)),
                           ("z.webp", _webp_vp8l(112, 112), (112, 112))):
        p = tmp_path / name; p.write_bytes(data)
        assert image_size(p) == wh, name


def test_webm(tmp_path):
    p = tmp_path / "v.webm"; p.write_bytes(_webm(2364, 1080))
    assert webm_size(p) == (2364, 1080)
    assert media_size(p) == (2364, 1080)


def test_unknown_and_missing(tmp_path):
    p = tmp_path / "n.png"; p.write_bytes(b"not an image")
    assert image_size(p) is None
    assert image_size(tmp_path / "missing.png") is None
    assert webm_size(p) is None


def test_attach_media_sizes(tmp_path):
    a = tmp_path / "assets" / "c1"; a.mkdir(parents=True)
    (a / "pose.png").write_bytes(_png(100, 160))
    (a / "pose.webp").write_bytes(_webp_vp8x(52, 83))     # display derivative
    (a / "s1.webp").write_bytes(_webp_vp8x(1280, 720))
    (a / "intimacy.webm").write_bytes(_webm(2048, 1040))
    units = {"c1": {"pose": "assets/c1/pose.png", "thumb": "assets/c1/gone.png",
                    "skills": ["assets/c1/s1.webp", "assets/c1/gone.webp"],
                    "artworks": ["assets/c1/gone.png"],
                    "intimacy": "assets/c1/intimacy.webm?v=123",
                    "thumb_wh": [1, 1]}}
    assert attach_media_sizes(tmp_path, units) == 1
    u = units["c1"]
    assert u["pose_wh"] == [100, 160]
    assert "thumb_wh" not in u                       # stale value dropped
    assert u["skills_wh"] == [[1280, 720], None]     # parallel to skills
    assert "artworks_wh" not in u                    # nothing known
    assert u["intimacy_wh"] == [2048, 1040]          # ?v= ignored
    # Display-sized WebP derivative: its own path + size (the frontend paints it
    # and keeps pose.png as the full-resolution link).
    assert u["pose_webp"] == "assets/c1/pose.webp"
    assert u["pose_webp_wh"] == [52, 83]
    assert "thumb_webp" not in u                     # no derivative for c1/thumb


def test_no_derivative_clears_webp_fields(tmp_path):
    """A rebuild after the derivative step stopped running drops the fields,
    so the frontend falls back to the PNG instead of a 404."""
    a = tmp_path / "assets" / "c1"; a.mkdir(parents=True)
    (a / "thumb.png").write_bytes(_png(80, 120))
    units = {"c1": {"thumb": "assets/c1/thumb.png",
                    "thumb_webp": "assets/c1/thumb.webp", "thumb_webp_wh": [9, 9]}}
    attach_media_sizes(tmp_path, units)
    u = units["c1"]
    assert u["thumb_wh"] == [80, 120]
    assert "thumb_webp" not in u and "thumb_webp_wh" not in u
