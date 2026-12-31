#!/usr/bin/env python3
"""The static asset catalog behind `site/assets.html` (the "Data packs" page).

Epic Seven's site has no server, so the 7ds-codex Assets explorer (a Python
server reading its own catalog) is reproduced here as a handful of JSON files
next to the images they describe. The contract is
`docs/reference/assets_page.md`; the reference implementation is
`7ds-stack/7ds-codex/web/src/routes/assets/` + its `asset-catalog.md`.

WHAT IS CATALOGUED — the files the SITE publishes, plus the decoded game
images the raw dump holds (`_walk_game_images`, uploaded as `raw/<path>`):

    site/assets/<slug>/pose.png, thumb.png, face_*.png, skill_*.webp,
                        <slug>.{json,atlas,png}, combat/*.{json,atlas,png}
    site/assets/_artifacts, _wallpapers, _emotes, _updates,
                _frames, _bg_field_out, _illust/{posters,videos}
    site/voice/<lang>/voc_*.ogg
    <dump>/extracted_data/img_output/**/*.{png,jpg,jpeg,webp}   (raw/)

Walked-out on purpose (not published, or WIP behind a deploy gate):
`_bg`, `_bg_src`, `_bg_field`, `_bg_packs`, `_story`, `_artifacts_unreleased`
(local-only / bake inputs), `_patches` (the retired pack-card previews, kept on
disk only), `combat/fx/` (-IncludeSkillFx gate),
`combat/rigs.json`, `*.bak_*` / `*.legacy` bakes, `_cinema/**/fhd` (over the
25 MiB Pages cap, held aside by deploy) and every extension outside the
allowlist (`.timeline` cue sheets, `.scsp`, …). Each exclusion is counted in the
run report, never applied silently.

FAIL CLOSED on unreleased content. An owned item exists only when BOTH hold:
  * its unit/artifact resolves through the site's own public data
    (`site/data/units.json` / `artifacts.json`), and
  * its slug is not held by the DMCA guard (`pipeline/indexing/unreleased.py`,
    the same list deploy Step 2b and `ops/leak_check.py` use).
Loose art (`_patches`, `_wallpapers`, …) has no owner, so it is filtered by the
same filename-token scan deploy runs: a held slug token anywhere in the file's
path drops the file. A raw dump file has no owner either, so `raw_hold_reason`
runs the same token scan plus the held units' MODEL names
(`data_external/model_map_from_db.json`) and the unit codes the game DB knows:
an unknown code holds the file. Everything excluded is counted under
`held` / `unresolved`.

`first_pack` needs PROOF, never a mention (see `date_items`): the file itself is
in that pack's ADDED list (mapped from the raw pack path), or the owner is new
in that pack (its `released`/`new_since` date falls in the pack's window). A pack
that merely CHANGED a file dates nothing; a hero the pack only mentions (an old
hero's voice line touched by a new pack) stays "No pack recorded". The same
raw→published mapping run over a pack's CHANGED list gives `modified_items`: the
published files whose own source that pack rewrote (the Data packs page's
"Modified" view).

BUILD SHAPE — small and sharded, never one file per asset:

    index.json                 counts, tree, shard/patch/search lists, sizes
    assets-<cat>.json          the items, split at 4000 items / 2 MB
    patch-<pack>.json          ids first seen in one data pack
    patch-<pack>-modified.json ids whose own source that pack CHANGED
    search.json (+ search-2)   [id, name, asset_name, shard, owner] rows
    owners.json                one row per owner: code, base code, name, files

plus `<root>/r2_raw_files.txt`, the dump-relative path of every catalogued raw
image, one per line (sorted): the manifest `ops/deploy.ps1` uploads as `raw/`
and `ops/leak_check.py --raw-manifest` gates.

The index carries a `fingerprint` of every input it read; an unchanged tree
writes nothing ("up to date"), which keeps the golden net green and `built_at`
honest. `--force` rebuilds regardless.

Run:
    python e7.py build                     # build_index.py, then this
    python pipeline/assets_catalog.py      # alone
    python pipeline/assets_catalog.py --force
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from collections import Counter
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

from indexing.media import image_size  # noqa: E402
from indexing.slugs import split_variant  # noqa: E402
from indexing.unreleased import load_guard  # noqa: E402
from roster import load_roster  # noqa: E402

SCHEMA = "e7-asset-catalog/1"
GENERATOR = "pipeline/assets_catalog.py"
SHARD_MAX_ITEMS = 4000
SHARD_MAX_BYTES = 2_000_000
SEARCH_MAX_BYTES = 3_500_000
# The owners table's row keys: code, base code, kind, English name, localized
# names, file count (docs/reference/assets_page.md §2).
OWNER_FIELDS = ["code", "base", "kind", "name", "names", "files"]

# Extensions the site publishes as browsable assets. Everything else is a bake
# input or a rig intermediate (.timeline cue sheets, .scsp/.sct sources, …).
EXT_TYPE = {
    ".png": "texture", ".jpg": "texture", ".jpeg": "texture",
    ".webp": "texture", ".gif": "texture",
    ".ogg": "audio", ".mp3": "audio",
    ".webm": "video", ".mp4": "video",
    ".json": "spine", ".atlas": "atlas",
}
IMAGE_EXTS = {".png", ".webp", ".jpg", ".jpeg"}

# Categories whose published file is a straight copy of a raw pack file (same
# basename: emotes, wallpapers, update art, artifacts …), so a basename hit in a
# pack's ADDED list proves that exact file is new in that pack. The unit dirs are
# deliberately absent: their files are named after the unit, not after the raw
# source, and get the explicit rig rules in Catalog._file_evidence.
LOOSE_CATEGORY_PREFIXES = ("Artifacts/", "Wallpapers/", "Updates/", "Emotes",
                           "Illustrations/", "Backgrounds/", "Profile frames")

# Rig sources: a published file and the raw pack file it is made from.
RIG_SOURCE = {".json": ".scsp", ".atlas": ".atlas", ".png": ".sct"}

# A Spine rig is published as three files (`<stem>.json` + `.atlas` + `.png`)
# that one directory holds together: they are ONE asset to a reader, so the
# catalog groups them (§1 of docs/reference/assets_page.md).
RIG_CATEGORIES = ("Heroes/Spine rigs", "Heroes/Combat rigs")
RIG_PART_EXTS = ("json", "atlas", "png")

# Top-level asset dirs that never publish (deploy holds them aside). Naming each
# one here is the point: docs/reference/assets_page.md repeats the reasons.
LOCAL_ONLY_TOP = {
    "_bg": "battle-background tab removed (local-only plates)",
    "_bg_src": "background merged-skeleton build input",
    "_bg_field": "background pack bake intermediate",
    "_bg_packs": "bg_frames.json bake intermediate",
    "_story": "story book is local-only",
    "_artifacts_unreleased": "held-artifact preview art",
    "_patches": "retired pack-card previews (no longer generated or published)",
}

# Artifact ids are `art####` (art0001) or `art<d>_<n>` (art3_10) — the same
# shapes as pipeline/indexing/artifacts.py:ARTI_ID_RE. The file form is anchored
# so a path that merely contains "art" can never be taken for one.
ART_FILE_RE = re.compile(r"^(art\d+(?:_\d+)?)_(fu\.png|l\.jpg)$", re.I)
C_SLUG_RE = re.compile(r"^(c\d{4})")

# ── the decoded raw dump (Game files/…) ─────────────────────────────────────
# Every decoded image of the dump is browsable, uploaded to R2 under `raw/`.
# `IMG_DIR` (e7lib/config.py) is the configured dump root; the walk defaults to
# the same place relative to `--root` so a test site never reads the real dump.
RAW_IMAGES_DEFAULT = Path("data") / "extracted_data" / "img_output"
# Codes a file references: a c-code that may carry a suffix (`c6023a0` → c6023).
RAW_CODE_RE = re.compile(r"(?<![a-z0-9])(c\d{4})(?!\d)")
RAW_TOKEN_RE = re.compile(r"[^a-z0-9]+")
# Top-level dump folders that are named after models, not units: with no model
# map nothing there can be proven released, so all three are held.
RAW_MODEL_DIRS = frozenset({"model", "camera", "spani"})
# `c0000` is the game's template code, not a unit (`skill/sk_c0000_0.png` is
# a placeholder skill icon): no unreleased hero can hide behind it.
RAW_TEMPLATE_CODES = frozenset({"c0000"})


def token_runs(tokens: list[str], seq: tuple[str, ...]) -> bool:
    """Does `seq` appear as a CONSECUTIVE run of `tokens`?"""
    if not seq or len(seq) > len(tokens):
        return False
    for index, token in enumerate(tokens):
        if token == seq[0] and tuple(tokens[index:index + len(seq)]) == seq:
            return True
    return False


# ── small readers ───────────────────────────────────────────────────────────
def _load(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def jpeg_size(path: Path) -> tuple[int, int] | None:
    """(width, height) from a JPEG's SOF marker; None when unknown.

    `indexing/media.py` reads PNG/WebP headers only, and the artifact lobby art
    and illustration posters are JPEGs — the grid still needs their box size, so
    the header is parsed here instead of decoding anything."""
    try:
        with open(path, "rb") as handle:
            if handle.read(2) != b"\xff\xd8":
                return None
            while True:
                marker = handle.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    return None
                kind = marker[1]
                while kind == 0xFF:                    # fill bytes
                    kind = handle.read(1)[0]
                if kind in (0xD8, 0xD9) or 0xD0 <= kind <= 0xD7:
                    continue
                raw = handle.read(2)
                if len(raw) < 2:
                    return None
                length = int.from_bytes(raw, "big")
                if kind in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    handle.seek(1, 1)                  # sample precision
                    size = handle.read(4)
                    if len(size) < 4:
                        return None
                    height = int.from_bytes(size[0:2], "big")
                    width = int.from_bytes(size[2:4], "big")
                    return (width, height) if width and height else None
                handle.seek(length - 2, 1)
    except OSError:
        return None


def pixel_size(path: Path) -> tuple[int, int] | None:
    """Header-only pixel size for the formats the site ships."""
    if path.suffix.lower() in (".jpg", ".jpeg"):
        return jpeg_size(path)
    return image_size(path)


def stable_id(rel: str) -> str:
    """`e7a` + sha1 of the site-relative path: stable across builds, categories,
    names and packs (only a renamed/moved file changes it).

    The `e7a` prefix is load-bearing, not decoration: `ops/leak_check.py` matches
    a single-token held slug as a token PREFIX, so an id written `a_<hex>` or a
    bare hex hash can start with a held slug by chance (`c2190…`). No slug starts
    with `e7a`, so the fused token can never collide."""
    return "e7a" + hashlib.sha1(f"asset|{rel}".encode("utf-8")).hexdigest()[:20]


def pack_key(pack: str):
    """Sort key for a pack id ("2026-09-17_2" -> (2026, 9, 17, 2))."""
    date, _, sub = pack.partition("_")
    try:
        year, month, day = (int(x) for x in date.split("-"))
    except ValueError:
        return (0, 0, 0, 0)
    return (year, month, day, int(sub) if sub.isdigit() else 0)


def pretty_stem(stem: str) -> str:
    """A readable fallback name: 'banner__bg_popup_ep6_p' -> 'bg popup ep6 p'."""
    return re.sub(r"\s+", " ", stem.replace("__", " ").replace("_", " ")).strip()


def cat_slug(category: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", category.lower()).strip("-")


def _weight(item: dict) -> int:
    return len(json.dumps(item, ensure_ascii=False, separators=(",", ":")))


# ── the catalog ─────────────────────────────────────────────────────────────
class Catalog:
    def __init__(self, root: Path, site: Path, raw_images: Path | None = None):
        self.root = root
        self.site = site
        # The decoded image dump (`--raw-images`, default <root>/data/extracted_data/
        # img_output — where e7lib/config.py:IMG_DIR points on a default layout).
        # A missing dir is not an error: the walk records it and lists nothing.
        self.raw_dir = (Path(raw_images) if raw_images is not None
                        else root / RAW_IMAGES_DEFAULT)
        self.items: list[dict] = []
        # Set by `group_rigs`: every walked item as it was (a rig's three parts
        # included) and, per folded part id, the rig item it became.
        self.parts: list[dict] | None = None
        self.rig_of: dict[str, str] = {}
        self.rig_items: dict[str, dict] = {}
        self.held = 0
        self.unresolved = 0
        self.excluded: dict[str, int] = {}
        self._dims: dict[str, tuple[int, int] | None] = {}

        data = site / "data"
        self.units = _load(data / "units.json", []) or []
        self.artifacts = _load(data / "artifacts.json", []) or []
        self.patches = _load(data / "patches.json", []) or []
        self.updates = _load(data / "updates.json", {}) or {}
        self.wallpapers = _load(data / "wallpapers.json", []) or []
        frames = _load(data / "frames.json", {}) or {}
        self.frames = frames.get("frames", [])
        self.frame_categories = {c["id"]: c["name"] for c in frames.get("categories", [])}
        self.bg_frames = _load(data / "bg_frames.json", []) or []
        self.lobby_anims = _load(data / "lobby_anims.json", []) or []
        self.voices_audio = _load(data / "voices_audio.json", {}) or {}
        self.lang = {p.stem: _load(p, {}) or {}
                     for p in sorted((data / "lang").glob("*.json")) if p.stem != "en"}

        self.guard = load_guard(root)
        # Held artifacts live in the roster, not in unreleased_units.json: their
        # art is already absent from artifacts.json, so without this they would
        # be counted as "unresolved" instead of "held" in the report.
        roster = load_roster(root / "data_external" / "roster.json")
        self.held_artifacts = roster.unreleased_artifacts()
        self.roster_units = dict(roster._entries("units"))
        # The raw dump guard's own tables (see `raw_hold_reason`): the c-slug →
        # model-name map, the unit codes the game DB knows, and the fused form of
        # every held slug (`c6023` → the token `c6023a0`). A MISSING model map is
        # a configuration failure (`None`), never "no held models".
        self.model_map = _load(root / "data_external" / "model_map_from_db.json")
        self.names_map = _load(root / "data_external" / "names_from_db.json", {}) or {}
        self.known_codes = self._known_codes()
        self.held_model_seqs = [
            tuple(t for t in RAW_TOKEN_RE.split(str(model).lower()) if t)
            for slug, model in (self.model_map or {}).items()
            if model and self.guard.is_held(str(slug))]
        self.held_fused = {slug.replace("_", "").lower()
                           for slug in self.guard.slugs if slug.strip("_")}
        self.held_artifact_digits = {aid[3:].lower() for aid in self.held_artifacts
                                     if aid[:3].lower() == "art"}
        self.unit_by_id = {u["id"]: u for u in self.units}
        self.public_ids = set(self.unit_by_id)
        self.public_bases = {u["base_id"] for u in self.units}
        self.public_slugs = self.public_ids | self.public_bases
        self.artifact_by_id = {a["id"]: a for a in self.artifacts}
        # A staged dir can be a base with no units.json row of its own
        # (`assets/c1191` is c1191_1's backdrop rig): its label comes from the
        # first unit built on that base.
        self.base_label: dict[str, str] = {}
        for unit in self.units:
            label = unit.get("hero_name") or unit.get("name")
            if label and unit.get("base_id"):
                self.base_label.setdefault(unit["base_id"], label)

        # Pack history (site/data/patches.json): the changelog's own dates, the
        # order `first_pack` is proven in, and each pack's ADDED rows by path.
        # Only "added" rows date anything — a "changed" row means the file
        # already existed. Both lists are kept: the changed one feeds the
        # `modified` view (same raw→published mapping, see `modified_items`).
        self.packs = sorted({p["id"] for p in self.patches}, key=pack_key)
        self.pack_date = {pack["id"]: (pack.get("date") or pack["id"])
                          for pack in self.patches if pack.get("id")}
        self.pack_order = {pid: index
                           for index, pid in enumerate(sorted(
                               self.packs, key=lambda pid: (self.pack_date.get(pid, pid),
                                                            pack_key(pid))))}
        self.pack_rows: dict[str, dict[str, dict[str, list[dict]]]] = {}
        for pack in self.patches:
            pid = pack.get("id")
            if not pid:
                continue
            buckets: dict[str, dict[str, list[dict]]] = {"added": {}, "changed": {}}
            for rows in (pack.get("groups") or {}).values():
                for row in rows:
                    path = row.get("path")
                    change = row.get("change")
                    if path and change in buckets:
                        buckets[change].setdefault(path, []).append(row)
            self.pack_rows[pid] = buckets
        # (date, order, id) oldest first: the windows `first_pack` is proven in.
        self.pack_windows = sorted(((self.pack_date.get(pid, pid), self.pack_order[pid], pid)
                                    for pid in self.packs))

        self.event_by_codename = {}
        for title, event in self.updates.items():
            if isinstance(event, dict) and event.get("codename"):
                self.event_by_codename[event["codename"]] = title
        self.wp_name = {w.get("file"): w.get("name") for w in self.wallpapers if w.get("file")}
        self.bg_by_file: dict[str, dict] = {}
        for frame in self.bg_frames:
            for key in ("file", "thumb", "portrait", "portrait_thumb"):
                if frame.get(key):
                    self.bg_by_file[frame[key]] = frame
        self.anim_by_stem = {a.get("id"): a for a in self.lobby_anims if a.get("id")}

    # ── resolution / guard ──────────────────────────────────────────────────
    def resolves(self, slug: str | None) -> str | None:
        """The public unit slug a staged dir or filename stem belongs to.

        A dir can be the bare base (`c1189` as c1189_1's backdrop), a variant
        (`c1046_s02`), a child portrait rig (`c1189_2`) or an extra; all are
        public when their base is in units.json. Unknown slugs return None and
        the caller drops the file (fail closed) — `c1084`, the nameless Eligos
        lobby rig, is the live example."""
        if not slug:
            return None
        if slug in self.public_slugs:
            return slug
        base, _, _ = split_variant(slug)
        if base in self.public_slugs:
            return base
        match = C_SLUG_RE.match(slug)
        if match and match.group(1) in self.public_slugs:
            return match.group(1)
        return None

    def _prefix_owner(self, text: str) -> str | None:
        """The public owner slug a filename stem starts with (longest match)."""
        parts = text.split("_")
        for i in range(len(parts), 0, -1):
            owner = self.resolves("_".join(parts[:i]))
            if owner:
                return owner
        return None

    def loose_held(self, rel: str) -> bool:
        """Deploy Step 2b's loose-art rule: a held slug token in the path
        (never a substring — '_c5190_' has no word boundary)."""
        if self.guard.refs(rel):
            self.held += 1
            self.exclude("held filename token (deploy Step 2b rule)", 1)
            return True
        return False

    def _known_codes(self) -> set[str]:
        """Every unit code the game DB knows: a key of the model map or of
        names_from_db (or its base, `c0001_s01` → `c0001`), or a units.json id.
        A `c####` outside this set is an unknown unit (fail closed)."""
        codes: set[str] = set()

        def add(code: str) -> None:
            code = code.lower()
            codes.add(code)
            codes.add(code.split("_")[0])

        for source in (self.model_map or {}, self.names_map):
            for key in source:
                add(str(key))
        for unit in self.units:
            if unit.get("id"):
                add(str(unit["id"]))
        # Nameless DB rows the roster declares public (c1084 = Eligos' lobby
        # rig) have no name and no model, so nothing above knows them; a HELD
        # roster entry is never added (it stays unknown and the guard holds it).
        for slug, rec in self.roster_units.items():
            if rec.get("status") != "held":
                add(str(slug))
        return codes | RAW_TEMPLATE_CODES

    def raw_hold_reason(self, rel: str) -> str | None:
        """Why a decoded dump file must NOT be catalogued, or None.

        `rel` is the path inside the image dump. The rule is deliberately blunt:
        a file that might reference unreleased content is held, and an
        over-blocked background texture costs nothing while a leaked hero's art
        is unrecoverable. In order:

        a. "held unit" — a held slug token anywhere in the path (`Guard.refs`,
           deploy Step 2b's rule), a held slug's token SEQUENCE as a consecutive
           run (`c1111_1`), or a token that starts with a held slug written
           without separators (the fused form: held `c6023` flags `c6023a0`);
        b. "held unit model" — a model name of a held slug (from
           `data_external/model_map_from_db.json`) as a consecutive token run:
           `cm_<model>_sk1.png` carries no unit code at all. A MISSING map is a
           configuration failure: every file in `model/`, `camera/`, `spani/` is
           held ("model map missing");
        c. "held artifact" — a token equal to a held artifact id (`art0193`), or,
           inside `item_arti/`, equal to its digits (`0193_fu.png`);
        d. "unknown unit code" — a `c####` (may carry a suffix: `c6023a0`) that is
           not a known code (`_known_codes`). Released heroes and monsters are
           keys of the game DB, so they pass.
        """
        tokens = [t for t in RAW_TOKEN_RE.split(rel.lower()) if t]
        # a. a held unit, by token / by sequence / by fused prefix
        if self.guard.refs(rel):
            return "held unit"
        if any(token_runs(tokens, seq) for seq in self.guard.held_sequences()):
            return "held unit"
        if any(token.startswith(slug) for token in tokens
               for slug in self.held_fused):
            return "held unit"
        top = rel.split("/", 1)[0].lower()
        # b. a held unit's model name (no model map = nothing is provable)
        if self.model_map is None:
            if top in RAW_MODEL_DIRS:
                return "model map missing"
        elif any(token_runs(tokens, seq) for seq in self.held_model_seqs):
            return "held unit model"
        # c. a held artifact
        for token in tokens:
            if token in self.held_artifacts:
                return "held artifact"
            if top == "item_arti" and token in self.held_artifact_digits:
                return "held artifact"
        # d. a unit code the game DB does not know
        for code in RAW_CODE_RE.findall(rel.lower()):
            if code not in self.known_codes:
                return "unknown unit code"
        return None

    # ── first_pack: proof, never a mention ──────────────────────────────────
    def pack_for_date(self, when: str | None) -> str | None:
        """The pack whose window contains `when`: (previous pack's date, pack's
        date]. The oldest retained pack only matches an exact date — before it
        the changelog has no record, so nothing can be proven new in it."""
        if not when:
            return None
        for index, (day, _, pid) in enumerate(self.pack_windows):
            if index:
                if self.pack_windows[index - 1][0] < when <= day:
                    return pid
            elif when == day:
                return pid
        return None

    def date_items(self) -> None:
        """Set `first_pack` only where a pack proves the file is new in it.

        a. the file's own raw source is in that pack's ADDED list (`_file_evidence`);
        b. else the owner itself is new in that pack — its `released`/`new_since`
           date falls in the pack's window (`_owner_packs`), and the file belongs
           to that owner;
        c. else nothing: "No pack recorded". A pack that only changed or merely
           mentioned a file never dates it.

        The earliest proof wins, so a rig re-added in a later pack keeps the
        first pack the file is known in.
        """
        evidence = self._file_evidence("added")
        unit_pack, base_pack = self._owner_packs()
        order = self.pack_order
        for item in self.items:
            proofs: list[str] = []
            pid = evidence.get(item["path"])
            if pid:
                proofs.append(pid)
            code = item.get("source")
            if code:
                # A base dir or a voice filename keys on the base code (`c1191`
                # for Mei Lin's c1191_1); a real unit id must own its own date —
                # an old hero's skin-carrying base never borrows the skin's pack.
                pid = (unit_pack.get(code) if code in self.unit_by_id
                       else base_pack.get(code))
                if pid:
                    proofs.append(pid)
            if proofs:
                item["first_pack"] = min(proofs, key=lambda pid: order.get(pid, 0))

    def modified_items(self) -> dict[str, list[dict]]:
        """{pack id: the published items whose own raw source that pack CHANGED}.

        The same exact raw→published mapping as `first_pack` (§2.1 of
        docs/reference/assets_page.md), run over each pack's CHANGED rows instead
        of its ADDED ones: a file the pack rewrote in place (a re-exported rig, a
        re-compressed banner) — never a file the pack merely mentions. Derived
        from the walked items, so the fail-closed owner/guard filter already ran:
        a held unit's changed raw file has no item and can never be listed.

        Read over `self.parts` when `group_rigs` has run: a pack that rewrote only
        the texture (`.sct`) or the regions (`.atlas`) of a rig modified that rig,
        so every folded part maps back to its one item and is deduped there.

        A file can be modified in several packs; each pack keeps its own list.
        """
        evidence = self._file_evidence("changed")
        by_pack: dict[str, list[dict]] = {}
        seen: dict[str, set[str]] = {}
        for item in (self.parts if self.parts is not None else self.items):
            pid = evidence.get(item["path"])
            if not pid:
                continue
            rig_id = self.rig_of.get(item["id"])
            if rig_id:
                item = self.rig_items[rig_id]
            if item["id"] in seen.setdefault(pid, set()):
                continue
            seen[pid].add(item["id"])
            by_pack.setdefault(pid, []).append(item)
        return dict(sorted(by_pack.items(), key=lambda entry: self.pack_order.get(entry[0], 0)))

    def _owner_packs(self) -> tuple[dict[str, str], dict[str, str]]:
        """({unit id: pack}, {base id: earliest pack of its units}).

        The window comes from the game's own release dates, so only a unit that
        first appeared inside a retained pack window is dated. An old hero a
        recent pack happens to touch has no window at all."""
        unit_pack: dict[str, str] = {}
        base_pack: dict[str, str] = {}
        for unit in self.units:
            pid = self.pack_for_date(unit.get("released") or unit.get("new_since"))
            if not pid:
                continue
            unit_pack.setdefault(unit["id"], pid)
            base = unit.get("base_id")
            if base:
                current = base_pack.get(base)
                if current is None or self.pack_order[pid] < self.pack_order[current]:
                    base_pack[base] = pid
        return unit_pack, base_pack

    def _file_evidence(self, change: str = "added") -> dict[str, str]:
        """{published path: the oldest pack that proves it via `change`}, file by file.

        Only mappings that are exact are used: the published file is a copy of
        the raw one (same basename, or the same stem re-encoded to WebP), or it
        is made from exactly that raw source (`portrait/<slug>.scsp` → the rig
        JSON and its pose/thumb bakes, `portrait/<slug>.sct` → the texture,
        `model/<stem>.scsp` → the combat rig, `face/<stem>.png` → `face_<stem>`,
        `cut/fhd/<name>` → `skill_<name>`).

        `change` is the changelog row kind this proof reads: "added" for
        `first_pack`, "changed" for the `modified` list. Same mapping either way,
        so the two can never disagree about which published file a raw file is.
        Read over the walked items (rig parts included, see `group_rigs`): the
        texture and atlas of a rig have their own raw source even once the three
        files are one catalogue item."""
        order = self.pack_order
        by_path: dict[str, str] = {}
        by_basename: dict[str, str] = {}
        by_stem: dict[str, str] = {}
        by_dir_stem: dict[tuple[str, str], str] = {}
        portrait: dict[tuple[str, str], str] = {}
        combat: dict[tuple[str, str], str] = {}
        face: dict[str, str] = {}
        still: dict[str, str] = {}

        def keep(bucket: dict, key, pid: str) -> None:
            current = bucket.get(key)
            if current is None or order.get(pid, 0) < order.get(current, 0):
                bucket[key] = pid

        for pid in self.packs:
            rows_by_path = self.pack_rows.get(pid, {}).get(change, {})
            for path, rows in rows_by_path.items():
                top, _, rest = path.partition("/")
                name = rest.rsplit("/", 1)[-1].lower() if rest else path.lower()
                stem, ext = os.path.splitext(name)
                keep(by_basename, name, pid)
                keep(by_path, path.lower(), pid)
                if ext in IMAGE_EXTS:
                    keep(by_stem, stem, pid)
                if ext in IMAGE_EXTS or ext == ".sct":
                    # A raw dump image dates from the row of its own directory
                    # and stem: the decoded `buff/x.png` from `buff/x.png` or
                    # `buff/x.sct` (the texture it was decoded out of).
                    directory = path.lower().rsplit("/", 1)[0] if "/" in path else ""
                    keep(by_dir_stem, (directory, stem), pid)
                if ext in (".scsp", ".atlas", ".sct") and rest:
                    slug = "c" + stem if stem.isdigit() else stem
                    if top == "portrait":
                        keep(portrait, (slug, ext), pid)
                    elif top == "model":
                        for row in rows:
                            if row.get("slug"):
                                keep(combat, (row["slug"], ext), pid)
                elif top == "face" and rest:
                    keep(face, stem, pid)
                elif top == "cut" and rest.startswith("fhd/"):
                    keep(still, stem, pid)

        evidence: dict[str, str] = {}
        for item in (self.parts if self.parts is not None else self.items):
            rel = item["path"]
            category = item["category"]
            name = rel.rsplit("/", 1)[-1]
            base = name.lower()
            stem = item["asset_name"].lower()
            ext = os.path.splitext(base)[1]
            pid = None
            if category.startswith("Game files/"):
                # A raw dump file: its own changelog row (exact path, case
                # insensitive), else a row of the same directory and stem that is
                # an image or the `.sct` it was decoded from.
                raw = rel[4:] if rel.startswith("raw/") else rel
                lower = raw.lower()
                pid = by_path.get(lower)
                if pid is None:
                    directory = lower.rsplit("/", 1)[0] if "/" in lower else ""
                    stem = os.path.splitext(lower.rsplit("/", 1)[-1])[0]
                    pid = by_dir_stem.get((directory, stem))
            elif category.startswith(LOOSE_CATEGORY_PREFIXES):
                pid = by_basename.get(base)
                if pid is None and ext in IMAGE_EXTS:
                    pid = by_stem.get(stem)
            elif category in ("Heroes/Spine rigs", "Heroes/Combat rigs"):
                slug = rel.split("/")[1] if rel.count("/") > 1 else ""
                source = RIG_SOURCE.get(ext)
                if source and base == f"{slug}{ext}":
                    table = portrait if category == "Heroes/Spine rigs" else combat
                    pid = table.get((slug, source))
            elif category in ("Heroes/Poses", "Heroes/Thumbnails"):
                slug = rel.split("/")[1] if rel.count("/") > 1 else ""
                if base in ("pose.png", "thumb.png"):
                    pid = portrait.get((slug, ".scsp"))   # the bake's rig source
            elif category == "Heroes/Faces" and stem.startswith("face_"):
                pid = face.get(stem[5:])
            elif category == "Heroes/Skill stills" and stem.startswith("skill_"):
                pid = still.get(stem[6:])
            if pid:
                evidence[rel] = pid
        return evidence

    # ── rig grouping ────────────────────────────────────────────────────────
    def group_rigs(self) -> None:
        """Fold each complete rig trio into ONE catalogue item.

        A Spine rig is published as three files that sit together in one
        directory — `<stem>.json` (the rig data), `<stem>.atlas` (the regions)
        and `<stem>.png` (the texture) — which are one asset to a reader, not
        three. Used by `write()` AFTER `date_items`, so the parts already carry
        their own `first_pack` and the rig can keep the oldest of them.

        Only a FULL trio in "Heroes/Spine rigs" / "Heroes/Combat rigs" is
        grouped: a JSON without its atlas and texture (`pose_trim.json`,
        `s3.json`, a lone combat JSON) is not a rig and stays an ordinary item —
        the old behaviour, fail closed. Nothing is added or renamed here, so the
        fail-closed owner/guard filter of the walks still decides what exists.

        `self.parts` keeps the walked items (the folded parts included) and
        `self.rig_of` maps each part id to its rig id, so `modified_items` can
        still name the rig when a pack rewrote one of its three sources.
        """
        if self.parts is not None:
            return                                  # already grouped, never twice
        parts = list(self.items)
        self.parts = parts
        trios: dict[tuple[str, str, str], dict[str, dict]] = {}
        for item in parts:
            if item["category"] not in RIG_CATEGORIES:
                continue
            directory, _, name = item["path"].rpartition("/")
            stem, _, ext = name.rpartition(".")
            if ext.lower() in RIG_PART_EXTS:
                trios.setdefault((item["category"], directory, stem), {})[ext.lower()] = item
        complete = {key: trio for key, trio in trios.items()
                    if all(ext in trio for ext in RIG_PART_EXTS)}
        if not complete:
            return
        items: list[dict] = []
        for item in parts:
            directory, _, name = item["path"].rpartition("/")
            stem, _, ext = name.rpartition(".")
            trio = (complete.get((item["category"], directory, stem))
                    if ext.lower() in RIG_PART_EXTS else None)
            if trio is None:
                items.append(item)
                continue
            if ext.lower() != "json":
                continue                        # folded into the rig below
            rig = self._rig_item(trio)
            self.rig_items[rig["id"]] = rig
            for part in trio.values():
                self.rig_of[part["id"]] = rig["id"]
            items.append(rig)
        self.items = items

    def _rig_item(self, trio: dict[str, dict]) -> dict:
        """The one item a `json`/`atlas`/`png` trio becomes.

        Based on the JSON entry, so `id`, `path`, `category`, `source*` and
        `names` stay the JSON's (the rig's own identity); the PNG supplies the
        tile (`preview`, `width`/`height`), the sizes are summed, `files` lists
        the three parts in that order, and `first_pack` is the OLDEST pack any
        part proves (a rig re-added later keeps its first known pack)."""
        rig = dict(trio["json"])
        name = rig["name"]
        if name.endswith(".json"):
            rig["name"] = name[:-5]
        rig["type"] = "spine"
        rig["preview"] = trio["png"]["path"]
        rig.pop("width", None)
        rig.pop("height", None)
        dims = (trio["png"].get("width"), trio["png"].get("height"))
        files: list[dict] = []
        for ext in RIG_PART_EXTS:
            part = trio[ext]
            entry = {"path": part["path"], "type": part["type"], "size": part["size"]}
            if ext == "png" and all(dims):
                entry["width"], entry["height"] = dims
            files.append(entry)
        if all(dims):
            rig["width"], rig["height"] = dims
        rig["size"] = sum(part["size"] for part in trio.values())
        rig["files"] = files
        packs = [part["first_pack"] for part in trio.values() if part.get("first_pack")]
        if packs:
            rig["first_pack"] = min(packs, key=lambda pid: self.pack_order.get(pid, 0))
        else:
            rig.pop("first_pack", None)
        return rig

    # ── names ───────────────────────────────────────────────────────────────
    def _base_of(self, slug: str) -> str:
        unit = self.unit_by_id.get(slug)
        return unit["base_id"] if unit else split_variant(slug)[0]

    def base_of(self, code: str, kind: str = "unit") -> str:
        """The base code an owner folds onto: a unit's `base_id` (`c1191_1` →
        `c1191`), an artifact's own id (there are no artifact variants)."""
        return self._base_of(code) if kind == "unit" else code

    def unit_label(self, slug: str) -> str:
        unit = self.unit_by_id.get(slug)
        if unit:
            return unit.get("hero_name") or unit.get("name") or slug
        return slug

    def owner_name(self, code: str, kind: str = "unit") -> str:
        """The English display name of an owner row.

        `unit_label` covers every id units.json lists; a base that only appears
        as some unit's `base_id` (`c1191`) borrows that unit's label instead of
        showing its bare code."""
        if kind == "artifact":
            return (self.artifact_by_id.get(code) or {}).get("name") or code
        label = self.unit_label(code)
        if label != code:
            return label
        return self.base_label.get(code) or code

    def localized(self, kind: str, owner_id: str | None, english: str) -> dict:
        """{lang: localized name} for the owner, minus the identical ones.

        Read from the `data/lang/<l>.json` overlays the site already ships, so
        the catalog never invents a second translation table."""
        if not owner_id:
            return {}
        out = {}
        for lang, overlay in self.lang.items():
            if kind == "artifact":
                value = (overlay.get("artifacts") or {}).get(owner_id)
            else:
                names = overlay.get("names") or {}
                value = names.get(owner_id) or names.get(self._base_of(owner_id))
            if value and value != english:
                out[lang] = value
        return out

    # ── item emission ───────────────────────────────────────────────────────
    def pixels(self, rel: str, file: Path | None = None) -> tuple[int, int] | None:
        """(width, height) of a published file… or of `file`, an absolute one.

        The raw dump's images are not under `self.site`, so the walk passes the
        on-disk path while `rel` stays the catalog path (the cache key)."""
        if rel not in self._dims:
            self._dims[rel] = pixel_size(file if file is not None else self.site / rel)
        return self._dims[rel]

    def image_dims(self, rel: str, type_: str,
                   file: Path | None = None) -> tuple[int, int] | None:
        return self.pixels(rel, file) if type_ == "texture" else None

    def add(self, *, rel: str, category: str, name: str, type_: str,
            asset_name: str | None = None, owner: str | None = None,
            owner_kind: str = "unit", owner_name: str | None = None,
            preview: str | None = None,
            cdn: str | None = None, dims: tuple[int, int] | None = None,
            localized_name: bool = True, file: Path | None = None) -> None:
        """Add one item; `file` reads size/pixels from an absolute path instead of
        `self.site / rel` (the raw dump walk — the item's `path` stays `raw/…`)."""
        path = file if file is not None else self.site / rel
        try:
            size = path.stat().st_size
        except OSError:
            return
        item = {
            "id": stable_id(rel),
            "name": name,
            "asset_name": asset_name or Path(rel).stem,
            "category": category,
            "type": type_,
            "path": rel,
            "size": size,
        }
        if dims is None:
            dims = self.image_dims(rel, type_, file)
        if dims:
            item["width"], item["height"] = dims
        if owner:
            item["source"] = owner
            item["source_kind"] = owner_kind
            if owner_name:
                item["source_name"] = owner_name
            if localized_name:
                english_owner = owner_name or self.unit_label(owner)
                names = self.localized(owner_kind, owner, english_owner)
                if names:
                    item["names"] = names
        if preview and preview != rel:
            item["preview"] = preview
        elif preview is None and type_ == "texture":
            item["preview"] = rel
        if cdn:
            item["cdn"] = cdn
        self.items.append(item)

    def exclude(self, reason: str, count: int = 1) -> None:
        self.excluded[reason] = self.excluded.get(reason, 0) + count

    def files_in(self, directory: Path) -> int:
        return sum(len(files) for _, _, files in os.walk(directory))

    # ── the walks ───────────────────────────────────────────────────────────
    def walk(self) -> None:
        self._walk_units()
        self._walk_artifacts()
        self._walk_backgrounds()
        self._walk_wallpapers()
        self._walk_emotes()
        self._walk_updates()
        self._walk_frames()
        self._walk_illustrations()
        self._walk_voices()
        self._walk_game_images()

    def _walk_game_images(self) -> None:
        """Every decoded game image of the raw dump, as `Game files/<folder>`.

        The dump (`--raw-images`, default `<root>/data/extracted_data/img_output`)
        is the game's own image tree, uploaded to R2 under `raw/<path>`, so each
        file is ONE item whose `path` is that R2 path and whose size/pixels are
        read from the dump file itself. No owner: a dump file's unit is a code in
        its name, not a staged slug — `raw_hold_reason` is what decides whether
        that code (or model name) may be listed at all, fail closed.

        A missing dump is not an error: nothing is walked and the run report
        says so. Non-image files are counted, never listed."""
        root = self.raw_dir
        if not root.is_dir():
            self.exclude("raw image dump not found", 1)
            return
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for name in sorted(filenames):
                file = Path(dirpath) / name
                ext = file.suffix.lower()
                if ext not in IMAGE_EXTS:
                    self.exclude(f"raw dump: not an image ({ext[1:] or 'none'})")
                    continue
                rel = file.relative_to(root).as_posix()
                reason = self.raw_hold_reason(rel)
                if reason:
                    self.held += 1
                    self.exclude(f"raw image: {reason}", 1)
                    continue
                folder = rel.split("/", 1)[0] if "/" in rel else "(root)"
                self.add(rel=f"raw/{rel}", category=f"Game files/{folder}",
                         name=os.path.splitext(rel)[0], type_="texture",
                         asset_name=file.stem, file=file,
                         # Its own path IS the preview; passing it keeps the
                         # `preview` key off the item (the page paints `path`).
                         preview=f"raw/{rel}")

    def _walk_units(self) -> None:
        root = self.site / "assets"
        if not root.is_dir():
            return
        for directory in sorted(root.iterdir()):
            if not directory.is_dir():
                continue
            slug = directory.name
            if slug.startswith("_"):
                if slug in LOCAL_ONLY_TOP:
                    self.exclude(f"local-only: {LOCAL_ONLY_TOP[slug]}", self.files_in(directory))
                continue
            owner = self.resolves(slug)
            if self.guard.is_held(slug):
                self.held += self.files_in(directory)
                self.exclude("held unit dir (roster / Unknown Hero)", self.files_in(directory))
                continue
            if owner is None:
                self.unresolved += self.files_in(directory)
                self.exclude("unit dir not in units.json (unresolved)", self.files_in(directory))
                continue
            label = self.unit_label(slug)
            atlas_png = directory / f"{slug}.png"
            pose_fallback = self._unit_preview(directory, slug)
            for file in sorted(directory.iterdir()):
                if file.is_dir():
                    if file.name == "combat":
                        self._walk_combat(file, slug, owner, label)
                    else:
                        self.exclude(f"unpublished unit subdir ({file.name})",
                                     self.files_in(file))
                    continue
                ext = file.suffix.lower()
                if ext not in EXT_TYPE:
                    self.exclude(f"extension not published ({ext[1:] or 'none'})")
                    continue
                rel = f"assets/{slug}/{file.name}"
                type_ = EXT_TYPE[ext]
                # pipeline/derive_images.py writes pose.webp / thumb.webp next to
                # the PNG master. Don't list the derivative as a second asset:
                # it is the same picture, smaller, and its only job is to be the
                # preview (the PNG stays the download / full-size target).
                if file.stem in ("pose", "thumb") and ext == ".webp" \
                        and (directory / f"{file.stem}.png").is_file():
                    self.exclude("display derivative of a PNG master (used as its preview)")
                    continue
                derivative = directory / f"{file.stem}.webp"
                if file.name == "pose.png":
                    category, name = "Heroes/Poses", f"{label} · pose"
                elif file.name == "thumb.png":
                    category, name = "Heroes/Thumbnails", f"{label} · thumb"
                elif file.name.startswith("face_"):
                    category, name = "Heroes/Faces", f"{label} · face {file.stem[5:]}"
                elif file.name.startswith("skill_"):
                    category, name = "Heroes/Skill stills", f"{label} · still {file.stem[6:]}"
                else:
                    category, name = "Heroes/Spine rigs", f"{label} · {file.name}"
                if type_ == "texture":
                    preview = rel
                elif atlas_png.is_file():
                    preview = f"assets/{slug}/{slug}.png"
                else:
                    preview = pose_fallback
                if file.stem in ("pose", "thumb") and derivative.is_file():
                    preview = f"assets/{slug}/{file.stem}.webp"
                self.add(rel=rel, category=category, name=name, type_=type_,
                         asset_name=file.stem, owner=owner,
                         owner_name=self.unit_label(owner), preview=preview)

    def _unit_preview(self, directory: Path, slug: str) -> str:
        """The smallest existing rendered image of a unit: the hub thumb's WebP
        derivative when derive_images.py has produced it, else the PNGs."""
        for name in ("thumb.webp", "thumb.png", "pose.webp", "pose.png"):
            if (directory / name).is_file():
                return f"assets/{slug}/{name}"
        return f"assets/{slug}/pose.png"

    def _parse_voice(self, stem: str):
        """(candidate, owner, event, take) for `voc_<slug>_<event>_<take>`.

        The slug itself can carry underscores (`c1046_s02`) and events can too
        (`skill3_1`), so the split is resolved against the data instead of
        guessed: a candidate wins when the rest of the stem starts with one of
        the event keys `voices_audio.json` lists for it. A held slug is returned
        as a candidate too (with `owner` None), so the caller can report it as
        held instead of merely unresolved. Returns None when nothing matches."""
        parts = stem.split("_")
        body = parts[1:] if parts and parts[0] == "voc" else parts
        fallback = None
        for i in range(1, len(body)):
            candidate = "_".join(body[:i])
            owner = self.resolves(candidate)
            if not owner and not self.guard.is_held(candidate):
                continue
            rest = body[i:]
            if not rest:
                continue
            events = self.voices_audio.get(owner or candidate) or {}
            event = None
            for take in range(len(rest), 0, -1):
                key = "_".join(rest[:take])
                if key in events:
                    event = key
                    break
            if event:
                tail = rest[len(event.split("_")):]
                return candidate, owner, event, (tail[-1] if tail else "")
            if fallback is None:
                fallback = (candidate, owner, rest[0], rest[1] if len(rest) > 1 else "")
        return fallback

    def _walk_combat(self, directory: Path, slug: str, owner: str, label: str) -> None:
        rig_png = f"assets/{slug}/combat/{slug}.png"
        for file in sorted(directory.rglob("*")):
            if not file.is_file():
                continue
            rel_from_combat = file.relative_to(directory).as_posix()
            if rel_from_combat.startswith("fx/"):
                self.exclude("combat/fx (skill-FX deploy gate is off)")
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            if file.name == "rigs.json":
                self.exclude("combat/rigs.json is not a rig")
                continue
            if ".bak" in file.name or ".legacy" in file.name or ".pre_" in file.name:
                self.exclude("WIP bake backup")
                continue
            rel = f"assets/{slug}/combat/{rel_from_combat}"
            type_ = EXT_TYPE[ext]
            preview = rel if type_ == "texture" else (
                rig_png if (self.site / rig_png).is_file() else None)
            self.add(rel=rel, category="Heroes/Combat rigs",
                     name=f"{label} · combat {file.name}", type_=type_,
                     asset_name=file.stem, owner=owner,
                     owner_name=self.unit_label(owner), preview=preview)

    def _walk_artifacts(self) -> None:
        directory = self.site / "assets" / "_artifacts"
        if not directory.is_dir():
            return
        for file in sorted(directory.iterdir()):
            if not file.is_file():
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            rel = f"assets/_artifacts/{file.name}"
            if self.loose_held(rel):
                continue
            match = ART_FILE_RE.match(file.name)
            art_id = match.group(1).lower() if match else None
            if art_id in self.held_artifacts:
                self.held += 1
                self.exclude("held artifact art (roster)", 1)
                continue
            if art_id not in self.artifact_by_id:
                self.unresolved += 1
                self.exclude("artifact art with no public artifact (unresolved)", 1)
                continue
            record = self.artifact_by_id[art_id]
            name = record.get("name") or art_id
            if "_l." in file.name:
                category, label = "Artifacts/Lobby art", f"{name} · lobby art"
            else:
                category, label = "Artifacts/Full art", f"{name} · full art"
            self.add(rel=rel, category=category, name=label, type_=EXT_TYPE[ext],
                     asset_name=file.stem, owner=art_id, owner_kind="artifact",
                     owner_name=name, preview=rel)

    def _walk_backgrounds(self) -> None:
        directory = self.site / "assets" / "_bg_field_out"
        if not directory.is_dir():
            return
        for file in sorted(directory.iterdir()):
            if not file.is_file():
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            rel = f"assets/_bg_field_out/{file.name}"
            if self.loose_held(rel):
                continue
            record = self.bg_by_file.get(rel) or {}
            name = record.get("name") or pretty_stem(file.stem)
            if file.stem.endswith("_th"):
                label = f"{name} · thumbnail"
            elif "portrait" in file.stem:
                label = f"{name} · portrait"
            else:
                label = f"{name} · landscape"
            dims = self.image_dims(rel, EXT_TYPE[ext])
            if not dims and record:
                keys = ("pw", "ph") if "portrait" in file.stem else ("w", "h")
                dims = (record.get(keys[0]), record.get(keys[1]))
            self.add(rel=rel, category="Backgrounds/Hero View plates", name=label,
                     type_=EXT_TYPE[ext], asset_name=file.stem, preview=rel,
                     dims=dims if dims and all(dims) else None)

    def _walk_wallpapers(self) -> None:
        root = self.site / "assets" / "_wallpapers"
        if not root.is_dir():
            return
        buckets = {"lobby": "Wallpapers/Lobby", "event": "Wallpapers/Event",
                   "episode": "Wallpapers/Episode", "story": "Wallpapers/Story",
                   "composed": "Wallpapers/Composed"}
        for file in sorted(root.rglob("*")):
            if not file.is_file():
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            rel = file.relative_to(self.site).as_posix()
            if self.loose_held(rel):
                continue
            parts = file.relative_to(root).parts
            bucket = parts[0] if len(parts) > 1 else ""
            self.add(rel=rel, category=buckets.get(bucket, "Wallpapers/Lobby"),
                     name=self.wp_name.get(rel) or pretty_stem(file.stem),
                     type_=EXT_TYPE[ext], asset_name=file.stem, preview=rel)

    def _walk_emotes(self) -> None:
        directory = self.site / "assets" / "_emotes"
        if not directory.is_dir():
            return
        for file in sorted(directory.iterdir()):
            if not file.is_file():
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            rel = f"assets/_emotes/{file.name}"
            if self.loose_held(rel):
                continue
            owner = self._prefix_owner(file.stem)
            if owner is None:
                self.unresolved += 1
                self.exclude("emote with no public owner (unresolved)", 1)
                continue
            label = file.stem.split("_", 1)[1] if "_" in file.stem else file.stem
            self.add(rel=rel, category="Emotes", name=f"{self.unit_label(owner)} · emote {label}",
                     type_=EXT_TYPE[ext], asset_name=file.stem, owner=owner,
                     owner_name=self.unit_label(owner), preview=rel)

    def _walk_updates(self) -> None:
        root = self.site / "assets" / "_updates"
        if not root.is_dir():
            return
        for file in sorted(root.rglob("*")):
            if not file.is_file():
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            rel = file.relative_to(self.site).as_posix()
            if self.loose_held(rel):
                continue
            codename = file.relative_to(root).parts[0]
            event = self.event_by_codename.get(codename) or codename
            category = "Updates/Story art" if ext == ".webp" else "Updates/Banners"
            self.add(rel=rel, category=category, name=f"{event} · {pretty_stem(file.stem)}",
                     type_=EXT_TYPE[ext], asset_name=file.stem, preview=rel)

    def _walk_frames(self) -> None:
        directory = self.site / "assets" / "_frames"
        if not directory.is_dir():
            return
        by_path = {frame.get("path"): frame for frame in self.frames if frame.get("path")}
        for file in sorted(directory.iterdir()):
            if not file.is_file():
                continue
            ext = file.suffix.lower()
            if ext not in EXT_TYPE:
                self.exclude(f"extension not published ({ext[1:] or 'none'})")
                continue
            rel = f"assets/_frames/{file.name}"
            if self.loose_held(rel):
                continue
            record = by_path.get(rel) or {}
            category = "Profile frames"
            if record.get("category"):
                category = f"Profile frames/{self.frame_categories.get(record['category'], record['category'])}"
            elif file.stem.startswith("portrait_bg_"):
                category = "Profile frames/Portrait backgrounds"
            self.add(rel=rel, category=category,
                     name=" · ".join(filter(None, (record.get("name"), record.get("tag"))))
                     or pretty_stem(file.stem),
                     type_=EXT_TYPE[ext], asset_name=file.stem, preview=rel)

    def _walk_illustrations(self) -> None:
        root = self.site / "assets" / "_illust"
        if not root.is_dir():
            return
        for bucket, category in (("posters", "Illustrations/Posters"),
                                 ("videos", "Illustrations/Live wallpapers")):
            directory = root / bucket
            if not directory.is_dir():
                continue
            for file in sorted(directory.iterdir()):
                if not file.is_file():
                    continue
                ext = file.suffix.lower()
                if ext not in EXT_TYPE:
                    self.exclude(f"extension not published ({ext[1:] or 'none'})")
                    continue
                rel = f"assets/_illust/{bucket}/{file.name}"
                if self.loose_held(rel):
                    continue
                record = self.anim_by_stem.get(file.stem) or {}
                title = record.get("title") or pretty_stem(file.stem)
                if bucket == "videos":
                    # R2-only in production (deploy flattens videos/ -> illust/).
                    self.add(rel=rel, category=category, name=title, type_=EXT_TYPE[ext],
                             asset_name=file.stem,
                             cdn=record.get("video") or f"illust/{file.name}")
                else:
                    self.add(rel=rel, category=category, name=f"{title} · poster",
                             type_=EXT_TYPE[ext], asset_name=file.stem, preview=rel)

    def _walk_voices(self) -> None:
        root = self.site / "voice"
        if not root.is_dir():
            return
        for lang_dir in sorted(root.iterdir()):
            if not lang_dir.is_dir() or lang_dir.name == "story":
                continue
            lang = lang_dir.name
            for file in sorted(lang_dir.iterdir()):
                if not file.is_file():
                    continue
                if file.suffix.lower() not in EXT_TYPE:
                    self.exclude(f"extension not published ({file.suffix[1:] or 'none'})")
                    continue
                rel = f"voice/{lang}/{file.name}"
                parsed = self._parse_voice(file.stem)
                if parsed is None:
                    self.unresolved += 1
                    self.exclude("voice clip with no public owner (unresolved)", 1)
                    continue
                candidate, owner, event, take = parsed
                if self.guard.is_held(candidate):
                    self.held += 1
                    self.exclude("voice clip of a held unit", 1)
                    continue
                if owner is None:
                    self.unresolved += 1
                    self.exclude("voice clip with no public owner (unresolved)", 1)
                    continue
                line = (self.voices_audio.get(owner) or {}).get(event) or {}
                label = line.get("label") or pretty_stem(event)
                self.add(rel=rel, category=f"Voices/{lang}",
                         name=f"{self.unit_label(owner)} · {label} "
                              f"({lang}{', take ' + take if take else ''})",
                         type_=EXT_TYPE[file.suffix.lower()], asset_name=file.stem,
                         owner=owner, owner_name=self.unit_label(owner),
                         localized_name=False)


# ── writing ─────────────────────────────────────────────────────────────────
def _dump(path: Path, payload) -> int:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    path.write_text(text, encoding="utf-8")
    return len(text.encode("utf-8"))


def split_shards(items: list[dict], slug: str) -> list[tuple[str, list[dict]]]:
    """Split one category at 4000 items / 2 MB; one file when it fits."""
    chunks: list[list[dict]] = []
    current: list[dict] = []
    size = 0
    for item in items:
        weight = _weight(item)
        if current and (len(current) >= SHARD_MAX_ITEMS or size + weight > SHARD_MAX_BYTES):
            chunks.append(current)
            current, size = [], 0
        current.append(item)
        size += weight
    if current:
        chunks.append(current)
    if len(chunks) <= 1:
        return [(f"assets-{slug}.json", chunks[0] if chunks else [])]
    return [(f"assets-{slug}-{index + 1}.json", chunk)
            for index, chunk in enumerate(chunks)]


def build_tree(categories: list[dict]) -> list[dict]:
    """Nested {name, path, count, shards, children} from the flat category list;
    a parent's count is its subtree sum."""
    nodes: dict[str, dict] = {}
    for entry in categories:
        parts = entry["path"].split("/")
        for depth in range(1, len(parts) + 1):
            path = "/".join(parts[:depth])
            nodes.setdefault(path, {"name": parts[depth - 1], "path": path,
                                    "count": 0, "shards": [], "children": []})
        node = nodes[entry["path"]]
        node["shards"] = entry["shards"]
    for entry in categories:
        node = nodes[entry["path"]]
        path = entry["path"]
        while path:
            nodes[path]["count"] += entry["count"]
            path = path.rsplit("/", 1)[0] if "/" in path else ""
    for path, node in nodes.items():
        if "/" in path:
            parent = nodes[path.rsplit("/", 1)[0]]
            parent["children"].append(node)
    for node in nodes.values():
        node["children"].sort(key=lambda n: n["name"])
    return sorted((node for path, node in nodes.items() if "/" not in path),
                  key=lambda n: n["name"])


OWNER_FIELDS = ["code", "base", "kind", "name", "names", "files"]


def owner_rows(catalog: Catalog) -> list[dict]:
    """One row per owning unit slug / artifact id that has at least one listed
    file: the code, its base code, the kind, the English name, the localized
    names and the file count.

    Derived from `catalog.items` and nothing else, so the fail-closed filter of
    §4 is reused rather than duplicated: an item exists only when its owner is
    released and not held, so a held owner can never reach this table (and
    `tests/test_assets_catalog.py` asserts that over every catalog file). The
    base code is what the page folds a name hit onto (a name that matches
    `c1191` also finds its extra rig `c1191_1`)."""
    owners: dict[str, dict] = {}
    for item in catalog.items:
        code = item.get("source")
        if not code:
            continue
        row = owners.get(code)
        if row is None:
            kind = item.get("source_kind") or "unit"
            english = catalog.owner_name(code, kind)
            row = owners[code] = {
                "code": code,
                "base": catalog.base_of(code, kind),
                "kind": kind,
                "name": english,
                "names": catalog.localized(kind, code, english),
                "files": 0,
            }
        row["files"] += 1
    return sorted(owners.values(), key=lambda row: (row["name"].casefold(), row["code"]))


def pack_items(catalog: Catalog) -> dict[str, list[dict]]:
    """{pack id: the items PROVEN new in it}, oldest pack first."""
    by_pack: dict[str, list[dict]] = {}
    for item in catalog.items:
        pack = item.get("first_pack")
        if not pack:
            continue
        by_pack.setdefault(pack, []).append(item)
    return dict(sorted(by_pack.items(), key=lambda entry: catalog.pack_order.get(entry[0], 0)))


def write(catalog: Catalog, out: Path, fp: str) -> dict:
    # One entry per Spine rig, not three: after dating, so the rig keeps the
    # oldest of its parts' packs (§1 of docs/reference/assets_page.md).
    catalog.group_rigs()
    out.mkdir(parents=True, exist_ok=True)
    for stale in out.glob("*.json"):
        stale.unlink()

    by_category: dict[str, list[dict]] = {}
    for item in catalog.items:
        by_category.setdefault(item["category"], []).append(item)
    for items in by_category.values():
        items.sort(key=lambda i: (i["type"], i["name"].casefold(), i["id"]))

    files: list[tuple[str, int]] = []
    shards: list[dict] = []
    categories: list[dict] = []
    item_shard: dict[str, int] = {}
    total_bytes = 0
    for category in sorted(by_category):
        items = by_category[category]
        shard_files = split_shards(items, cat_slug(category))
        categories.append({"path": category, "count": len(items),
                           "shards": [name for name, _ in shard_files]})
        for name, chunk in shard_files:
            written = _dump(out / name, {
                "schema": SCHEMA, "shard": name[:-5], "category": category,
                "count": len(chunk), "items": chunk,
            })
            files.append((name, written))
            total_bytes += written
            shards.append({"file": name, "category": category, "count": len(chunk),
                           "bytes": written,
                           "first_id": chunk[0]["id"] if chunk else "",
                           "last_id": chunk[-1]["id"] if chunk else ""})
            for item in chunk:
                item_shard[item["id"]] = len(shards) - 1

    # patch files: ids PROVEN new in one pack, and ids whose own source that
    # pack CHANGED (the Data packs page's New / Modified views).
    by_pack: dict[str, list[str]] = {}
    for pack, items in pack_items(catalog).items():
        by_pack[pack] = [item["id"] for item in items]
    by_pack_modified: dict[str, list[str]] = {}
    for pack, items in catalog.modified_items().items():
        by_pack_modified[pack] = [item["id"] for item in items]
    # Leaf-category counts per pack scope, so the page's tree can show how many
    # files each category holds IN the selected pack (new, modified, or both)
    # without loading every shard. Union, never a sum: a file can be new and
    # modified in one pack, or modified in several.
    category_of = {item["id"]: item["category"] for item in catalog.items}

    def per_category(ids) -> dict[str, int]:
        counts: dict[str, int] = {}
        for item_id in ids:
            counts[category_of[item_id]] = counts.get(category_of[item_id], 0) + 1
        return dict(sorted(counts.items()))

    patches: list[dict] = []
    for pack in sorted(set(by_pack) | set(by_pack_modified),
                       key=lambda pid: catalog.pack_order.get(pid, 0)):
        ids = sorted(by_pack.get(pack, []))
        name = f"patch-{pack}.json"
        written = _dump(out / name, {"schema": SCHEMA, "pack": pack,
                                     "count": len(ids), "ids": ids})
        files.append((name, written))
        total_bytes += written
        modified = sorted(by_pack_modified.get(pack, []))
        modified_name = f"patch-{pack}-modified.json"
        modified_bytes = _dump(out / modified_name,
                               {"schema": f"{SCHEMA}-modified", "pack": pack,
                                "change": "changed", "count": len(modified),
                                "ids": modified})
        files.append((modified_name, modified_bytes))
        total_bytes += modified_bytes
        patches.append({"pack": pack, "label": pack, "count": len(ids),
                        "file": name, "bytes": written,
                        "modified": len(modified), "modified_file": modified_name,
                        "modified_bytes": modified_bytes,
                        "by_category": {
                            "new": per_category(ids),
                            "modified": per_category(modified),
                            "both": per_category(set(ids) | set(modified))}})

    # search rows: [id, name, asset_name, shard index, owner code]
    rows = sorted(([item["id"], item["name"], item["asset_name"], item_shard[item["id"]],
                    item.get("source") or ""]
                   for item in catalog.items), key=lambda row: (row[1].casefold(), row[0]))
    chunks: list[list[list]] = []
    current: list[list] = []
    size = 0
    for row in rows:
        weight = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
        if current and size + weight > SEARCH_MAX_BYTES:
            chunks.append(current)
            current, size = [], 0
        current.append(row)
        size += weight
    if current or not chunks:
        chunks.append(current)
    search: list[dict] = []
    for index, chunk in enumerate(chunks):
        name = "search.json" if index == 0 else f"search-{index + 1}.json"
        written = _dump(out / name, {"schema": f"{SCHEMA}-search", "count": len(chunk),
                                     "fields": ["id", "name", "asset_name", "shard", "owner"],
                                     "items": chunk})
        files.append((name, written))
        total_bytes += written
        search.append({"file": name, "count": len(chunk), "bytes": written})

    # owners: one row per owner with listed files, for the search suggestions
    owners = owner_rows(catalog)
    owners_file = "owners.json"
    owners_bytes = _dump(out / owners_file, {"schema": f"{SCHEMA}-owners",
                                             "count": len(owners),
                                             "fields": OWNER_FIELDS,
                                             "owners": owners})
    files.append((owners_file, owners_bytes))
    total_bytes += owners_bytes

    by_type: dict[str, int] = {}
    by_size: dict[str, int] = {"small": 0, "medium": 0, "large": 0, "unknown": 0}
    for item in catalog.items:
        by_type[item["type"]] = by_type.get(item["type"], 0) + 1
        width, height = item.get("width"), item.get("height")
        if not width or not height:
            by_size["unknown"] += 1
        else:
            side = max(width, height)
            by_size["small" if side <= 64 else "medium" if side <= 256 else "large"] += 1

    # The raw dump manifest: the dump-relative path of every catalogued raw
    # image, one per line. `ops/deploy.ps1` uploads exactly these as `raw/` on
    # R2 and `ops/leak_check.py --raw-manifest` gates the same list, so a held
    # file has no line here either (it never became an item).
    raw_files = sorted(item["path"][4:] for item in catalog.items
                       if item["category"].startswith("Game files/"))
    manifest = catalog.root / "r2_raw_files.txt"
    manifest.write_text("".join(f"{rel}\n" for rel in raw_files), encoding="utf-8")

    largest = max(files, key=lambda entry: entry[1]) if files else ("", 0)
    index = {
        "schema": SCHEMA,
        "generator": GENERATOR,
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "fingerprint": fp,
        "version": hashlib.sha1(fp.encode()).hexdigest()[:12],
        "scope": "files the site publishes (site/assets, site/voice) plus the decoded "
                 "raw image dump (raw/)",
        "counts": {
            "entries": len(catalog.items),
            "images": by_type.get("texture", 0),
            "audio": by_type.get("audio", 0),
            "videos": by_type.get("video", 0),
            "bytes": sum(item["size"] for item in catalog.items),
            "categories": len(categories),
            "by_type": dict(sorted(by_type.items())),
            "by_size": by_size,
            "held": catalog.held,
            "unresolved": catalog.unresolved,
        },
        "excluded": dict(sorted(catalog.excluded.items())),
        "categories": categories,
        "tree": build_tree(categories),
        "shards": shards,
        "patches": patches,
        "patch_unknown": sum(1 for item in catalog.items if not item.get("first_pack")),
        # The two scopes that are not one pack: "No pack recorded" (never in a
        # modified list) and "Any pack" + Modified (the union of every list).
        "scope_by_category": {
            "unknown": per_category(item["id"] for item in catalog.items
                                    if not item.get("first_pack")),
            "modified_any": per_category(set().union(*by_pack_modified.values())
                                         if by_pack_modified else set())},
        "search": {"total": len(rows), "files": search},
        "raw": {"root": "raw/", "files": len(raw_files)},
        "owners": {"total": len(owners),
                   "files": [{"file": owners_file, "count": len(owners),
                              "bytes": owners_bytes}]},
        "sizes": {"data_files": len(files), "total_bytes": total_bytes,
                  "largest_file": largest[0], "largest_bytes": largest[1]},
    }
    index_bytes = _dump(out / "index.json", index)
    return {"index_bytes": index_bytes, "files": len(files) + 1,
            "bytes": total_bytes + index_bytes, "categories": len(categories),
            "shards": len(shards), "patches": len(patches), "search": len(search),
            "owners": len(owners), "owners_bytes": owners_bytes}


# ── fingerprint / report ────────────────────────────────────────────────────
def fingerprint(catalog: Catalog) -> str:
    """Hash every input the build reads, so an unchanged tree writes nothing.

    Disk state (path, size, mtime_ns) of the walked files, the mtimes of the
    site data files the names/packs come from, and the guard list. The generated
    `built_at` is deliberately NOT part of it."""
    digest = hashlib.sha1()
    digest.update(SCHEMA.encode())
    # The builder's own source: a code change must rebuild even when the tree is
    # untouched (otherwise "up to date" hides the new rule).
    try:
        digest.update(Path(__file__).read_bytes())
    except OSError:
        pass
    entries: list[tuple[str, int, int]] = []
    for root in (catalog.site / "assets", catalog.site / "voice"):
        if not root.is_dir():
            continue
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                path = Path(dirpath) / name
                try:
                    stat = path.stat()
                except OSError:
                    continue
                entries.append((path.relative_to(catalog.site).as_posix(),
                                stat.st_size, stat.st_mtime_ns))
    for rel, size, mtime in sorted(entries):
        digest.update(f"{rel}|{size}|{mtime}\n".encode())
    for name in ("units.json", "artifacts.json", "patches.json", "updates.json",
                 "wallpapers.json", "frames.json", "bg_frames.json",
                 "lobby_anims.json", "voices_audio.json"):
        path = catalog.site / "data" / name
        if path.is_file():
            digest.update(f"{name}|{path.stat().st_mtime_ns}\n".encode())
    for path in sorted((catalog.site / "data" / "lang").glob("*.json")):
        digest.update(f"lang/{path.name}|{path.stat().st_mtime_ns}\n".encode())
    for rel in ("data_external/unreleased_units.json", "data_external/roster.json"):
        path = catalog.root / rel
        if path.is_file():
            digest.update(f"{rel}|{path.stat().st_mtime_ns}\n".encode())
    # The decoded raw image dump: a new or re-extracted dump must rebuild the
    # catalogue. Cheap on purpose — the file COUNT (no stat per file) plus the
    # newest mtime of the dump's own top-level folders.
    if catalog.raw_dir.is_dir():
        count = sum(len(filenames) for _, _, filenames in os.walk(catalog.raw_dir))
        newest = 0
        for folder in sorted(catalog.raw_dir.iterdir()):
            try:
                newest = max(newest, folder.stat().st_mtime_ns)
            except OSError:
                continue
        digest.update(f"raw|{count}|{newest}\n".encode())
    else:
        digest.update(b"raw|missing\n")
    digest.update("|".join(sorted(catalog.guard.slugs)).encode())
    return digest.hexdigest()


def up_to_date(out: Path, fp: str) -> bool:
    index = _load(out / "index.json")
    if not isinstance(index, dict) or index.get("fingerprint") != fp:
        return False
    names = [shard["file"] for shard in index.get("shards", [])]
    names += [patch["file"] for patch in index.get("patches", [])]
    names += [patch["modified_file"] for patch in index.get("patches", [])
              if patch.get("modified_file")]
    names += [entry["file"] for entry in (index.get("search") or {}).get("files", [])]
    names += [entry["file"] for entry in (index.get("owners") or {}).get("files", [])]
    return bool(names) and all((out / name).is_file() for name in names)


def report(catalog: Catalog, stats: dict, out: Path) -> None:
    counts: dict[str, int] = {}
    for item in catalog.items:
        counts[item["category"]] = counts.get(item["category"], 0) + 1
    print(f"assets catalog -> {out}")
    for category, count in sorted(counts.items()):
        print(f"  {category:<32} {count:>7}")
    print(f"  {'TOTAL':<32} {len(catalog.items):>7} items in {stats['categories']} categories")
    print(f"  files: {stats['files']} ({stats['shards']} shards, {stats['patches']} packs, "
          f"{stats['search']} search, {stats['owners']} owners) · {stats['bytes']:,} bytes "
          f"(index.json {stats['index_bytes']:,}, owners.json {stats['owners_bytes']:,})")
    print(f"  excluded: held {catalog.held} · unresolved {catalog.unresolved}")
    # What each pack really adds, and by whose proof (docs/reference/assets_page.md
    # §2, first_pack); and what it rewrote in place (the modified view).
    packs = pack_items(catalog)
    modified = catalog.modified_items()
    dated = sum(len(items) for items in packs.values())
    touched = sum(len(items) for items in modified.values())
    print(f"  first_pack: {dated} proven new · "
          f"{len(catalog.items) - dated} no pack recorded · "
          f"{touched} modified by a pack")
    for pack in sorted(set(packs) | set(modified), key=lambda pid: catalog.pack_order.get(pid, 0)):
        rows = packs.get(pack, [])
        owners = Counter(item.get("source") for item in rows if item.get("source"))
        top = ", ".join(
            f"{catalog.owner_name(code, 'artifact' if code in catalog.artifact_by_id else 'unit')}"
            f" ({code}) {count}" for code, count in owners.most_common(3))
        print(f"    pack {pack:<12} new {len(rows):>5} · modified {len(modified.get(pack, [])):>5}"
              f"  {top or '—'}")
    if packs:
        newest = list(packs)[-1]
        categories = Counter(item["category"] for item in packs[newest])
        print(f"    {newest} categories: "
              + ", ".join(f"{name} {count}" for name, count in categories.most_common(4)))
    for reason, count in sorted(catalog.excluded.items()):
        print(f"  skipped {count:>7}  {reason}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("Run:")[0].strip())
    parser.add_argument("--root", type=Path, default=_REPO,
                        help="repo root (holds data_external/); default the checkout")
    parser.add_argument("--site", type=Path, default=None,
                        help="site root to read and write under; default <root>/site")
    parser.add_argument("--out", type=Path, default=None,
                        help="catalog dir; default <site>/data/assets")
    parser.add_argument("--raw-images", type=Path, default=None,
                        help="decoded image dump to catalogue as Game files/ "
                             "(default <root>/data/extracted_data/img_output)")
    parser.add_argument("--force", action="store_true", help="rebuild even when unchanged")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    site = (args.site or root / "site").resolve()
    out = (args.out or site / "data" / "assets").resolve()
    if not (site / "data" / "units.json").is_file():
        print(f"assets catalog: {site / 'data' / 'units.json'} is missing — run the site "
              f"build first (python e7.py build)", file=sys.stderr)
        return 2

    catalog = Catalog(root, site,
                      args.raw_images.resolve() if args.raw_images else None)
    fp = fingerprint(catalog)
    # The raw-image manifest is an output like any shard: a missing one means the
    # build must run, even when the tree looks unchanged (deploy uploads exactly
    # its lines, so a lost manifest would silently upload no raw images).
    if not args.force and up_to_date(out, fp) \
            and (root / "r2_raw_files.txt").is_file():
        print(f"assets catalog: up to date — nothing written ({out})")
        return 0

    catalog.walk()
    catalog.date_items()
    catalog.items.sort(key=lambda item: (item["category"], item["type"],
                                         item["name"].casefold(), item["id"]))
    stats = write(catalog, out, fp)
    report(catalog, stats, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
