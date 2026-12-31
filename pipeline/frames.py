"""Build the profile-frame catalog for the avatar + frame compositor (TASKS.md #32).

Everything comes from the game's own files, so a new pack's frames appear with
no hand work (`private/ingest/sync.py` runs this as stage 5.7):

  - the list, order and image of each frame: `db/item_material.db`, rows of type
    `border`; the category: `db/item_material_border.db` + `..._category.db`;
  - names, descriptions, category names: `text/<lang>/text.db`;
  - where the portrait sits in the frame: `wnd/mob_icon.csb`, the layout
    `UIUtil.getUserIcon` -> `UIUtil.getRewardIcon` fills for a player's icon. It
    draws `frame_bg`, then `face`, then `frame`, each at its native size times
    the node's scale. All frames share that one layout: there is no per-frame
    adjustment, in the game or here.

A frame is published only when the game ships its image AND its English name and
description. The client carries the next season's art months early, with the text
still missing: those stay held (printed, never staged) until the text arrives.
Images no `border` row points at (skin card borders, unused art) are not profile
frames and are left out. The story/battle rings and portrait backgrounds are
offered too, because the same layout draws them.

Outputs
  - `site/data/frames.json` (committed): layout, categories, frames (English)
  - `site/data/frames_lang/<lang>.json` (committed): the other languages
  - `site/assets/_frames/` (gitignored, uploaded with Pages): bit-exact copies
  - `site/assets/_frames/sheets/`: the same frames as WebP contact sheets, for the
    menu's thumbnails only (one request per 64 frames). Preview and download
    always use the bit-exact PNG.

Usage:
  python pipeline/frames.py
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from e7lib.bootstrap import add_source_dirs  # noqa: E402
add_source_dirs(_REPO)
from e7lib import csb, dbcrypto  # noqa: E402
from e7lib.config import IMG_DIR, RAW_DIR  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

from PIL import Image  # noqa: E402

SITE = _REPO / "site"
DATA_OUT = SITE / "data" / "frames.json"
LANG_OUT = SITE / "data" / "frames_lang"
ASSET_OUT = SITE / "assets" / "_frames"
LAYOUT = "wnd/mob_icon.csb"
# getRewardIcon's `frame_bg` sprites: allies and players, enemies, and the unknown
# (question mark) icon. Same node, so same offset and scale; all are native size.
BACKGROUNDS = {"ally": "_hero_s_bg_ally", "enemy": "_hero_s_bg_enemy", "unknown": "cm_hero_cirbg_none"}
# The two rings the same function puts on the `frame` node when there is no
# profile frame. Drawn at native size (126 px) like every frame, never rescaled.
RINGS = {"ally": ("_hero_s_frame_ally", "Ally portrait"), "enemy": ("_hero_s_frame_enemy", "Enemy portrait")}
RING_CATEGORY = {"id": "ring", "name": "Story & battle"}
GAME_LANGS = ["de", "es", "fr", "ja", "ko", "pt", "th", "zhs", "zht"]

SHEET_COLS = 8                                         # 8 x 8 cells of one canvas each

# item_material columns (rows of type `border`).
COL_ID, COL_NAME, COL_SORT, COL_TYPE, COL_ICON, COL_DESC = 0, 2, 3, 6, 17, 30


def file_tag(stem: str) -> str:
    """Season / rank from the file name, because many seasons reuse one frame name.
    "" when the file name says nothing a visitor would understand."""
    s = re.sub(r"^icon_border_", "", stem)
    for rx, text in (
        (r"^pvp_season(\d+)_rank_n$", r"Season \1 · participation"),
        (r"^pvp_season(\d+)_rank_(\d+)$", r"Season \1 · rank \2"),
        (r"^pvp_season(\d+)_shop_(\d+)$", r"Season \1 · shop"),
        (r"^ss(\d+)_rta0*(\d+)$", r"RTA season \1 · tier \2"),
        (r"^seasonpass_season_?(\d+)$", r"Epic Pass \1"),
        (r"^clan_tournament_(\d+)_(\d+)$", r"Guild War \1-\2"),
    ):
        if re.match(rx, s):
            return re.sub(rx, text, s)
    return ""


def layout() -> dict:
    """Portrait and background boxes in frame pixels (origin top-left)."""
    nodes = {}
    for n in csb.load_nodes(RAW_DIR / LAYOUT):
        if n["depth"] == 1 and n["cls"] == "Sprite":
            nodes.setdefault(n["name"], n)
    missing = [k for k in ("frame", "face", "frame_bg") if k not in nodes]
    if missing:
        raise SystemExit(f"[frames] {LAYOUT}: node(s) {missing} not found — layout changed, re-read it")
    frame = nodes["frame"]
    for n in (frame, nodes["face"], nodes["frame_bg"]):
        if tuple(n["anchor"]) != (0.5, 0.5) or abs(n["scale"][0] - n["scale"][1]) > 1e-6:
            raise SystemExit(f"[frames] {LAYOUT}: unexpected anchor/scale on {n['name']}")

    def rel(n):
        k = frame["scale"][0]
        return {"dx": round((n["pos"][0] - frame["pos"][0]) / k, 3),
                "dy": round((frame["pos"][1] - n["pos"][1]) / k, 3),      # cocos y is up
                "scale": round(n["scale"][0] / k, 5)}
    return {"source": f"{LAYOUT} (UIUtil.getUserIcon)",
            "face": rel(nodes["face"]),
            "bg": {**rel(nodes["frame_bg"]),
                   "images": {k: f"assets/_frames/portrait_bg_{k}.png" for k in BACKGROUNDS}}}


def _texts(job: tuple[str, list[str]]) -> tuple[str, dict[str, str]]:
    lang, keys = job
    table = dbcrypto.decode_text(dbcrypto.load_keymap(), RAW_DIR / "text" / lang / "text.db")
    return lang, {k: clean(table[k]) for k in keys if table.get(k)}


def clean(s: str) -> str:
    s = re.sub(r"<[^<>]*>", "", s.replace("\\n", "\n"))
    return "\n".join(line.strip() for line in s.split("\n") if line.strip())


def write_sheets(frames: list[dict], canvas: int) -> list[str]:
    """Contact sheets in catalog order: frame i is cell i % 64 of sheet i // 64.

    A cell is one canvas with the frame centred at native size. The file name
    carries the content hash, so a cached sheet can never pair with a newer list."""
    out = ASSET_OUT / "sheets"
    out.mkdir(parents=True, exist_ok=True)
    per, paths = SHEET_COLS ** 2, []
    for start in range(0, len(frames), per):
        sheet = Image.new("RGBA", (SHEET_COLS * canvas,) * 2)
        for i, f in enumerate(frames[start:start + per]):
            with Image.open(SITE / f["path"]) as im:
                im = im.convert("RGBA")
                sheet.paste(im, (i % SHEET_COLS * canvas + (canvas - im.width) // 2,
                                 i // SHEET_COLS * canvas + (canvas - im.height) // 2))
        buf = io.BytesIO()
        sheet.save(buf, "WEBP", quality=82, method=6)
        name = f"{hashlib.sha256(buf.getvalue()).hexdigest()[:12]}.webp"
        if not (out / name).is_file():
            (out / name).write_bytes(buf.getvalue())
        paths.append(f"assets/_frames/sheets/{name}")
    for p in out.iterdir():
        if f"assets/_frames/sheets/{p.name}" not in paths:
            p.unlink()
    return paths


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def build() -> dict:
    keymap = dbcrypto.load_keymap()
    db = RAW_DIR / "db"
    rows = [r for r in dbcrypto.decode_db_rows(db / "item_material.db", keymap) if r[COL_TYPE] == "border"]
    cat_of = {r[0]: r[1] for r in dbcrypto.decode_db_rows(db / "item_material_border.db", keymap)}
    cat_rows = sorted(dbcrypto.decode_db_rows(db / "item_material_border_category.db", keymap),
                      key=lambda r: int(r[2]))
    if not rows or not cat_rows:
        raise SystemExit("[frames] the border tables decoded empty — nothing written")

    keys = [r[1] for r in cat_rows] + [r[c] for r in rows for c in (COL_NAME, COL_DESC)]
    with ProcessPoolExecutor(max_workers=4) as pool:
        texts = dict(pool.map(_texts, [(lang, keys) for lang in ["en", *GAME_LANGS]]))
    en = texts["en"]

    frames, held, size = [], [], None
    sources: dict[str, Path] = {
        f"portrait_bg_{k}.png": IMG_DIR / "img" / f"{stem}.png" for k, stem in BACKGROUNDS.items()}
    text_keys: dict[str, tuple[str, str]] = {}
    for r in sorted(rows, key=lambda r: int(r[COL_SORT])):
        src = IMG_DIR / "item" / f"{r[COL_ICON]}.png"
        fid = src.stem
        if "/zhs/" in r[COL_ICON] or fid.endswith("_zl"):
            continue                                   # China-server twin of a global frame
        if not src.is_file() or not en.get(r[COL_NAME]) or not en.get(r[COL_DESC]):
            held.append(fid)
            continue
        with Image.open(src) as im:
            size = size or im.size
            if im.size != size or im.size[0] != im.size[1]:
                raise SystemExit(f"[frames] {src.name} is {im.size}, the others are {size}")
        cat = cat_of.get(r[COL_ID])
        if cat not in {c[0] for c in cat_rows}:
            raise SystemExit(f"[frames] {r[COL_ID]} has no known category ({cat!r})")
        if fid in text_keys:
            raise SystemExit(f"[frames] two rows use {fid}")
        text_keys[fid] = (r[COL_NAME], r[COL_DESC])
        sources[f"{fid}.png"] = src
        frames.append({"id": fid, "path": f"assets/_frames/{fid}.png", "name": en[r[COL_NAME]],
                       "tag": file_tag(fid), "desc": en[r[COL_DESC]], "category": cat})
    frames.reverse()                                   # newest first
    for key, (stem, name) in RINGS.items():
        fid = stem.lstrip("_")
        sources[f"{fid}.png"] = IMG_DIR / "img" / f"{stem}.png"
        frames.append({"id": fid, "path": f"assets/_frames/{fid}.png", "name": name, "tag": "",
                       "desc": "", "category": RING_CATEGORY["id"]})

    # Staged copies are bit-exact; whatever is no longer in the catalog goes, so
    # a held or dropped frame can never ride along with the Pages upload.
    ASSET_OUT.mkdir(parents=True, exist_ok=True)
    wrote = 0
    for name, src in sources.items():
        dst, data = ASSET_OUT / name, src.read_bytes()
        if not dst.is_file() or dst.read_bytes() != data:
            shutil.copy2(src, dst)
            wrote += 1
    stale = sorted(p for p in ASSET_OUT.iterdir() if p.is_file() and p.name not in sources)
    for p in stale:
        p.unlink()

    used = {f["category"] for f in frames}
    cats = [c for c in cat_rows if c[0] in used]
    payload = {"version": 17, "canvas": size[0], "layout": layout(),
               "sheets": {"cols": SHEET_COLS, "images": write_sheets(frames, size[0])},
               "categories": [{"id": c[0], "name": en[c[1]]} for c in cats] + [RING_CATEGORY],
               "count": len(frames), "frames": frames}
    write_json(DATA_OUT, payload)
    for lang in GAME_LANGS:
        t = texts[lang]
        write_json(LANG_OUT / f"{lang}.json", {
            "categories": {c[0]: t[c[1]] for c in cats if c[1] in t},
            "frames": {fid: [t.get(n, ""), t.get(d, "")]
                       for fid, (n, d) in text_keys.items() if n in t or d in t}})

    print(f"[frames] {len(frames)} frames -> {DATA_OUT.relative_to(_REPO)} + {len(GAME_LANGS)} languages")
    print("[frames] " + ", ".join(f"{c[0]}={sum(f['category'] == c[0] for f in frames)}" for c in cats))
    print(f"[frames] staged {wrote} new/changed, removed {len(stale)}: {', '.join(p.name for p in stale) or '-'}")
    print(f"[frames] held (no art or no official text yet): {', '.join(held) or '-'}")
    return payload


if __name__ == "__main__":
    build()
