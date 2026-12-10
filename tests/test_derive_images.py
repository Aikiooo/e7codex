"""pipeline/derive_images.py: display-sized WebP derivatives of the bakes.

The hub and the detail page paint these instead of the 3120 px PNGs, so a
wrong size (or a lost alpha plane, or a crop) is a site bug. Run from the repo
root:

    python -m pytest tests/test_derive_images.py -q
"""
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from e7lib.bootstrap import add_source_dirs  # noqa: E402

add_source_dirs(REPO)

from PIL import Image  # noqa: E402

from derive_images import POSE_H, SIZES, THUMB_H, derive, derive_site_assets  # noqa: E402
from indexing.media import image_size  # noqa: E402

W, H = 100, 300


def _png(path: Path, w: int = W, h: int = H) -> Path:
    """RGBA PNG with an opaque top half and a fully transparent bottom half."""
    im = Image.new("RGBA", (w, h), (200, 120, 40, 255))
    im.paste((0, 0, 0, 0), (0, h // 2, w, h))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path)
    return path


def test_sizes_are_the_display_targets():
    assert THUMB_H == 720      # 2x the ~298 px hub card box + zoom headroom
    assert POSE_H == 1600      # 2x the ~830 px detail stage, capped
    assert SIZES == {"thumb": THUMB_H, "pose": POSE_H}


def test_resize_keeps_aspect_and_alpha(tmp_path):
    src = _png(tmp_path / "c1" / "pose.png")
    dst = derive(src, 150)
    assert dst == src.with_suffix(".webp") and dst.exists()
    assert image_size(dst) == (50, 150)          # aspect kept, height exact
    with Image.open(dst) as im:
        assert im.mode == "RGBA"                 # lossy WebP carries the alpha
        top, bottom = im.getpixel((10, 10)), im.getpixel((10, im.height - 10))
    assert top[3] == 255 and bottom[3] == 0      # no crop: both halves survive


def test_never_upscales(tmp_path):
    src = _png(tmp_path / "c1" / "thumb.png", 40, 40)
    assert image_size(derive(src, THUMB_H)) == (40, 40)


def test_incremental(tmp_path):
    assets = tmp_path / "assets"
    src = _png(assets / "c1" / "pose.png")
    assert derive_site_assets(assets) == (1, 0)
    assert derive_site_assets(assets) == (0, 1)          # derivative is newer
    # A re-baked pose (newer source) is rebuilt; --force always re-encodes.
    os.utime(src, (src.stat().st_mtime + 10, src.stat().st_mtime + 10))
    assert derive_site_assets(assets) == (1, 0)
    assert derive_site_assets(assets, force=True) == (1, 0)


def test_orphan_derivative_is_removed(tmp_path):
    assets = tmp_path / "assets"
    _png(assets / "c1" / "thumb.png")
    stale = assets / "c2" / "thumb.webp"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"RIFF")                           # source gone
    derive_site_assets(assets)
    assert not stale.exists()
    assert (assets / "c1" / "thumb.webp").exists()


def test_only_restricts_slugs(tmp_path):
    assets = tmp_path / "assets"
    _png(assets / "c1" / "pose.png")
    _png(assets / "c2" / "pose.png")
    assert derive_site_assets(assets, only={"c1"}) == (1, 0)
    assert (assets / "c1" / "pose.webp").exists()
    assert not (assets / "c2" / "pose.webp").exists()
