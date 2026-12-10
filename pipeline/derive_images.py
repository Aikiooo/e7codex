#!/usr/bin/env python3
"""Display-sized WebP derivatives of the baked pose / hub-thumb PNGs.

`render/poses.js` and `render/thumbs.js` bake every rig at 3120 px tall (~4 MB
PNG) because the bake is the master copy. The site never paints them that large:

  - hub card thumb    `.thumb` is a 3:4 box, 223 px wide (6 columns of
                      `repeat(auto-fill,minmax(220px,1fr))` + 16 px gaps inside
                      `main`'s 1500 px / 30 px 40 px box) → 298 px tall, so
                      2× DPR needs 596 px. The wide-display `zoom` tiers
                      (`1.1`–`1.2` at the viewport sizes where 2× panels are
                      common) scale the painted box up to ~358 px → 716 px.
                      THUMB_H = 720 covers that.
  - detail pose       `.stage img{max-width:100%;max-height:78vh}` in the
                      `minmax(0,520px)` column: a 3:2-ish pose is ~830 px tall
                      at 520 px wide, so 2× DPR wants ~1660 device px.
                      POSE_H = 1600 caps it just under that; past 1600 the
                      bytes stop buying visible pixels and the PNG (kept as the
                      lightbox / "open full size" target) covers the rest.

So this step writes one resized WebP next to each PNG:

    site/assets/<slug>/thumb.png → site/assets/<slug>/thumb.webp  (720 px tall)
    site/assets/<slug>/pose.png  → site/assets/<slug>/pose.webp   (1600 px tall)

Pure resize + encode of the existing bake: no crop, no re-render, alpha kept
(lossy WebP carries the alpha plane). Quality 82 — the point is the byte size,
and the PNG stays available at full resolution.

Incremental: a derivative older than its source is rebuilt, everything else is
skipped (a full pass over the roster is otherwise ~20 min of encoding). Orphan
derivatives (source gone) are removed so the Pages upload does not grow.

Unreleased slugs need no special case here: a derivative lives inside the same
`site/assets/<slug>/` dir as its PNG, so `ops/deploy.ps1` holds the whole dir
aside for Pages / R2 exactly as it does the PNG (Step 4). Never ship a
derivative of a held slug on its own.

Run:
    python pipeline/derive_images.py              # site/assets of this repo
    python pipeline/derive_images.py --only c1019 c1002
    python pipeline/derive_images.py --force      # re-encode everything
    python pipeline/derive_images.py --check      # report, write nothing

Wired into `pipeline/build_index.py` (hence `e7.py build` and every sync).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from e7lib.bootstrap import add_source_dirs  # noqa: E402

add_source_dirs(_REPO)

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore

# Target height in px per kind (see the module docstring for the CSS math).
THUMB_H = 720
POSE_H = 1600
SIZES = {"thumb": THUMB_H, "pose": POSE_H}
QUALITY = 82
METHOD = 4          # libwebp effort: 0-6; 4 is the encoder default (fast enough
                    # for a full roster, ~1 s per 3120 px pose)


def _resize(im: "Image.Image", height: int) -> "Image.Image":
    """Scale to `height` px tall, aspect kept, never up."""
    w, h = im.size
    if h <= height:
        return im
    return im.resize((max(1, round(w * height / h)), height),
                     Image.LANCZOS, reducing_gap=3.0)


def derive(src: Path, height: int, quality: int = QUALITY,
           force: bool = False) -> Path | None:
    """Write `src`'s `.webp` sibling; None when it is already up to date."""
    dst = src.with_suffix(".webp")
    if not force:
        try:
            if dst.stat().st_mtime >= src.stat().st_mtime:
                return None
        except OSError:
            pass                                  # no derivative yet
    with Image.open(src) as im:
        im.load()
        out = _resize(im, height)
        if out.mode not in ("RGB", "RGBA"):
            out = out.convert("RGBA")            # P / LA / L -> alpha preserved
        tmp = dst.with_name(dst.name + ".tmp")
        out.save(tmp, "WEBP", quality=quality, method=METHOD)
    os.replace(tmp, dst)
    return dst


def derive_site_assets(site_assets: Path, only: set[str] | None = None,
                       force: bool = False) -> tuple[int, int]:
    """Build every `<slug>/thumb.webp` and `<slug>/pose.webp` under `site_assets`.

    Returns (written, up_to_date). `only` restricts the slugs touched."""
    if Image is None:
        raise SystemExit("Pillow is not installed — derivatives need it "
                         "(pip install pillow). The site falls back to the PNGs.")
    written = skipped = 0
    for kind, height in SIZES.items():
        name = f"{kind}.png"
        for src in sorted(site_assets.glob(f"*/{name}")):
            if only and src.parent.name not in only:
                continue
            if derive(src, height, force=force):
                written += 1
            else:
                skipped += 1
        # Orphan: the derivative outlived its source (a removed unit). Drop it
        # so it cannot inflate the Pages upload.
        for dst in sorted(site_assets.glob(f"*/{kind}.webp")):
            if only and dst.parent.name not in only:
                continue
            if not (dst.parent / name).exists():
                dst.unlink()
    print(f"webp derivatives: {written} written, {skipped} up to date "
          f"(thumb {THUMB_H} px, pose {POSE_H} px, q{QUALITY})")
    return written, skipped


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--site", default=str(_REPO / "site"),
                    help="site root (default: ./site)")
    ap.add_argument("--only", nargs="+", metavar="SLUG",
                    help="restrict to these staged slugs")
    ap.add_argument("--force", action="store_true",
                    help="re-encode even when the derivative is newer")
    ap.add_argument("--check", action="store_true",
                    help="report what would be rebuilt, write nothing")
    args = ap.parse_args(argv)

    assets = Path(args.site) / "assets"
    if not assets.is_dir():
        raise SystemExit(f"no {assets} — render the poses/thumbs first")
    if args.check:
        stale = 0
        for kind in SIZES:
            for src in assets.glob(f"*/{kind}.png"):
                dst = src.with_suffix(".webp")
                if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
                    stale += 1
        print(f"{stale} derivative(s) to rebuild")
        return 0

    derive_site_assets(assets, only=set(args.only) if args.only else None,
                       force=args.force)
    return 0


if __name__ == "__main__":
    sys.exit(main())
