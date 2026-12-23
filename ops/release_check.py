#!/usr/bin/env python3
"""Release completeness gate - a new or announced hero must ship whole.

`site/data/units.json` marks a fresh hero with `"new": true` and a
pre-banner one with `"announced": true`. Releases have shipped half-done (no
voice bank, no combat rig, the portrait split over several hub cards instead of
one card with `layers[]`, a pose baked as a bare backdrop), so this gate
re-derives those expectations from the data the build already writes and
refuses to publish an incomplete card.

Nine rules, one line per problem, `FAIL <unit id> <rule>: <explanation>`:

  voices      a `new` unit's base slug has a `voices_audio.json` entry whose
              EVERY event has non-empty `en`, `ja` and `ko` takes (the
              `title` call needs only one: the game ships it partly). An
              announced-only unit only WARNs (its bank may not exist yet).
  combat      when `model_map_from_db.json` names a combat model for the base
              slug or its `_1` sibling, the card must set `has_combat: true`.
  single_card a child portrait rig listed in `layers[]` must not ALSO be its
              own card in units.json, and each layer needs local proof (an
              `site/assets/<layer>/` folder or a spine file).
  pose        `pose` exists, opens, clears the minimum short side and is not a
              bare backdrop (see the thresholds below). A `thumb` is checked
              only when the card has one - `render/thumbs.js` bakes it for the
              rigs with FX slots and the site falls back to `pose.png`.
  identity    `name`, `attribute`, `role`, `rarity` are filled in, and the name
              is neither "Unknown Hero" nor the slug itself. An ANNOUNCED-only
              hero may have no player-DB row yet, so its missing
              attribute/role/rarity only WARN; a missing/placeholder name is
              always a failure.
  signature   a base slug credited with a signature artifact in the roster
              (`data_external/roster.json`) or `artifact_owners.json` must
              carry it in `signature_artifacts`. Skipped when both are absent.

The last three only look at cards with `has_combat` and `kind == "unit"` (an
`npc*` rig has combat but no detail-page Skill 3), and they never open a render:

  s3_clip_present    a combat card ships `combat/sk3_full.webm` (or `.webp`). A `new` or
                     `announced` card missing it FAILs; any other card WARNs
                     (`docs/backlog/s3_inventory.md` §G10: a graphless unit
                     deliberately keeps a `.legacy.webp` instead).
  s3_clip_plays_s3   the clip is a Skill 3 the rig can actually play: the
                     staged rig carries a `skill3`/`skill_3` animation, the
                     `combat/s3.json` schedule names segments that all exist on
                     the rig with a positive `end`, and the clip itself plays
                     (frame count and duration bounds below).
  s3_camera_track    with `combat/s3.json` present, `camera[]` is not empty and
                     every `kind: "shake"` event has at least one keyframe with
                     an `x`/`y` offset (what `render/skill3.js` samples; a cm
                     rig that decodes to one keyframe makes the shake a no-op).
                     No `s3.json` at all only WARNs - an exact-only bake writes
                     no sidecar.

FAIL-CLOSED: `units.json`, `voices_audio.json` or the model map missing or not
parsing is exit 2 (`INPUT ERROR: ...`), never "nothing to check". A missing local
pose is a failure unless the deploy's R2 manifest lists it - an asset that only
lives on R2 cannot be checked from here. The S3 rules take no such excuse (an S3
verdict on a file that is not here would be vacuous) and report a per-card
`s3.json` / rig that does not parse as a FAIL line for that card instead of
aborting every other result.

Exit 0 = complete, 1 = FAIL lines, 2 = unreadable input. Wired into
`ops/deploy.ps1` Step 2c right after the deep leak scan (bypass, loudly, with
-SkipReleaseCheck); standalone:

  python ops/release_check.py                 # new + announced units
  python ops/release_check.py --all           # every unit in units.json
  python ops/release_check.py --unit c2188_1  # one card
"""
from __future__ import annotations

import argparse
import json
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"

# Run as a script (`python ops/release_check.py`), the repo root is not on
# sys.path yet — ops/ is. Put it there before importing the project's modules.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from e7lib.bootstrap import add_source_dirs  # noqa: E402

add_source_dirs(ROOT)
from roster import RosterError, load_roster  # noqa: E402

# ── Thresholds ───────────────────────────────────────────────────────────────
# Sanity bounds for a completeness gate, NOT render constants: they only have
# to separate "a picture is there" from "the bake produced nothing usable". The
# 2026-12 bake gives a detail pose 3120 px on its long side and a hub thumb
# >=1000 px, so both minimums are ~10x under the real value on purpose.
POSE_MIN_SHORT_SIDE = 256     # pose.png: short side, px
THUMB_MIN_SHORT_SIDE = 96     # thumb.png: short side, px
POSE_MIN_ALPHA_COVERAGE = 0.15  # non-transparent bbox >= 15 % of the frame
# "not the full image" = not fully painted. `render/poses.js` trims to content
# (sharp.trim({threshold: 1})), so a real character pose legitimately touches all
# four edges: 891 of the 894 non-empty local pose.png have an exactly full-frame
# alpha bbox (99 %), which is why a "bbox must be smaller than the frame" test
# cannot be used here. What a backdrop-only render does instead is FILL the
# frame: 0 % transparent pixels inside its bbox. Every real pose keeps at least
# 0.58 % transparency there (median 55 %), so the bound sits far under the
# population, with a hair of tolerance for an anti-aliased rim. The reverse
# failure — an empty bake — is caught by "no non-transparent pixel at all".
POSE_MIN_TRANSPARENT_SHARE = 0.001

# Every event in a released unit's voice bank must carry all three languages.
VOICE_LANGS = ("en", "ja", "ko")
# Except the title-screen call: the game ships it in fewer languages. Nil's
# `voc_c1189_title` (pack-28/31) is in the ja bank only, and no en/ko bank holds
# a title sample under any name (owner, 2026-12-18). It still needs one take.
VOICE_PARTIAL_EVENTS = frozenset({"title"})

# Skill-3 assets, in the same spirit as the pose bounds above: sanity floors
# that separate "an S3 clip exists / its sidecar resolves" from "the bake wrote
# something unusable". They are NOT recovered game numbers and must not be
# tuned against a frame of reference. Today's clips bottom out at 15 ANMF
# frames / 1144 ms and the body of the site runs hundreds of frames and several
# seconds, so 30 frames / 1 s sit well below the population
# (docs/backlog/s3_inventory.md §3 lists the three clips under them).
S3_MIN_FRAMES = 30          # frames in combat/sk3_full.webm / .webp
S3_MIN_DURATION_MS = 1000   # clip length, ms
# A rig animation that is a Skill 3 segment: `skill3`, `skill3_1`, `skill_3_2`
# (the DB names the third skill either way), but not `skill30`.
S3_ANIMATION = re.compile(r"^skill_?3(?:_|$)")

# The game's placeholder name for an unannounced unit (pipeline/names.py).
UNKNOWN_NAME = "unknown hero"

# Deploy's R2 manifest, first match wins. `ops/deploy.ps1` Step 2 writes it at
# the repo root with entries relative to site/assets (`<slug>/<slug>.json`).
R2_MANIFEST_CANDIDATES = (ROOT / "r2_files.txt", SITE / "assets" / "r2_files.txt")


class InputError(RuntimeError):
    """An input the gate cannot read. Exit 2 — never downgrade to a pass."""


@dataclass
class Issue:
    unit: str
    rule: str
    detail: str
    warn: bool = False

    def line(self) -> str:
        return f"{'WARN' if self.warn else 'FAIL'} {self.unit} {self.rule}: {self.detail}"


# ── input loading ────────────────────────────────────────────────────────────

def _load_json(path: Path, what: str):
    """Parse one JSON input; any problem is an InputError (fail closed)."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise InputError(f"{what}: cannot read {path} - {exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise InputError(f"{what}: {path} is not valid JSON - {exc}") from exc


def load_units(path: Path) -> list[dict]:
    data = _load_json(path, "units.json")
    if not isinstance(data, list):
        raise InputError(f"units.json: {path} must be a list of unit records")
    return [r for r in data if isinstance(r, dict)]


def load_voices(path: Path) -> dict:
    data = _load_json(path, "voices_audio.json")
    if not isinstance(data, dict):
        raise InputError(f"voices_audio.json: {path} must be an object keyed by base slug")
    return data


def load_model_map(path: Path) -> dict:
    data = _load_json(path, "model map")
    if not isinstance(data, dict):
        raise InputError(f"model map: {path} must be an object keyed by slug")
    return data


def load_r2_manifest(explicit: Path | None = None) -> set[str] | None:
    """Entry set of the deploy's R2 manifest, or None when there is none.

    Entries are normalised to `<slug>/<file>`, i.e. relative to site/assets.
    """
    cands = (explicit,) if explicit else R2_MANIFEST_CANDIDATES
    for path in cands:
        if path is None:
            continue
        if not path.is_file():
            if explicit:
                raise InputError(f"R2 manifest: {path} does not exist")
            continue
        out: set[str] = set()
        # utf-8-sig: Windows PowerShell writes the manifest with a BOM
        # (`Set-Content -Encoding utf8`), pwsh 7 does not — accept both.
        for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = raw.strip().replace("\\", "/")
            while line.startswith("./"):
                line = line[2:]
            if line.startswith("assets/"):
                line = line[len("assets/"):]
            if line:
                out.add(line)
        return out
    return None


def load_signature_expectations(roster_path: Path,
                                owners_path: Path) -> dict[str, list[str]]:
    """base slug -> list of art#### it is credited with. Missing files = {}."""
    sigs: dict[str, list[str]] = {}
    if roster_path.is_file():
        try:
            sigs.update({k: list(v) for k, v in load_roster(roster_path).signature_artifacts().items()})
        except RosterError as exc:
            raise InputError(f"roster: {exc}") from exc
    if owners_path.is_file():
        data = _load_json(owners_path, "artifact_owners.json")
        if isinstance(data, dict):
            # {"unit_to_arts": {...}, "art_to_unit": {...}} is the current shape;
            # tolerate a bare {unit: [art####]} map too.
            mapping = data.get("unit_to_arts", data)
            if isinstance(mapping, dict):
                for slug, arts in mapping.items():
                    if isinstance(arts, list) and arts:
                        sigs.setdefault(slug, [a for a in arts if isinstance(a, str)])
    return {k: v for k, v in sigs.items() if v}


# ── rules ────────────────────────────────────────────────────────────────────

def _base(rec: dict) -> str:
    return str(rec.get("base_id") or rec.get("id") or "")


def _filled(value) -> bool:
    return value not in (None, "", [], {})


def check_voices(rec: dict, voices: dict) -> list[Issue]:
    rid, base = str(rec.get("id", "?")), _base(rec)
    required = bool(rec.get("new"))
    events = voices.get(base)
    if not isinstance(events, dict) or not events:
        return [Issue(rid, "voices", f"no voices_audio entry for base '{base}'",
                      warn=not required)]
    missing = []
    for event, payload in sorted(events.items()):
        takes = (payload or {}).get("takes") or {}
        gone = [lang for lang in VOICE_LANGS if not takes.get(lang)]
        if event in VOICE_PARTIAL_EVENTS and len(gone) < len(VOICE_LANGS):
            continue
        if gone:
            missing.append(f"{event} ({'/'.join(gone)})")
    if not missing:
        return []
    shown = ", ".join(missing[:6]) + (f", +{len(missing) - 6} more" if len(missing) > 6 else "")
    return [Issue(rid, "voices",
                  f"base '{base}': {len(missing)} event(s) without a full en/ja/ko take - {shown}",
                  warn=not required)]


def check_combat(rec: dict, model_map: dict) -> list[Issue]:
    rid, base = str(rec.get("id", "?")), _base(rec)
    for key in (base, f"{base}_1", rid):
        if key and key in model_map:
            if rec.get("has_combat"):
                return []
            model = model_map[key]
            mapped = f"combat model '{model}'" if model else "a combat model"
            return [Issue(rid, "combat",
                          f"model_map maps '{key}' to {mapped} but the card has no has_combat")]
    return []


def check_single_card(rec: dict, by_id: dict[str, dict], site: Path) -> list[Issue]:
    rid = str(rec.get("id", "?"))
    layers = rec.get("layers") or []
    if not isinstance(layers, list):
        return [Issue(rid, "single_card", "layers is not a list")]
    spine_paths = [str(s.get("json") or "")
                   for s in (rec.get("spine") or []) if isinstance(s, dict)]
    out: list[Issue] = []
    for layer in layers:
        if not isinstance(layer, str) or not layer:
            continue
        other = by_id.get(layer)
        if other is not None and other is not rec:
            out.append(Issue(rid, "single_card",
                             f"child portrait rig '{layer}' is also its own card in units.json "
                             f"(it belongs in this card's layers[])"))
        has_folder = (site / "assets" / layer).is_dir()
        on_spine = any(f"/{layer}/" in p or Path(p).stem == layer for p in spine_paths)
        if not (has_folder or on_spine):
            out.append(Issue(rid, "single_card",
                             f"layer '{layer}' has neither site/assets/{layer}/ nor a spine entry"))
    return out


def _alpha_channel(im):
    """The image's alpha channel, or None when the format carries none."""
    if "A" in im.getbands():
        return im.getchannel("A")
    if im.mode == "P" and "transparency" in im.info:
        return im.convert("RGBA").getchannel("A")
    return None


def check_assets(rec: dict, site: Path, manifest: set[str] | None) -> list[Issue]:
    """pose + thumb: present, openable, big enough, not a bare backdrop.

    A card with NO `thumb` is fine: `render/thumbs.js` only bakes one when the
    rig has FX slots, and `build_index.py` then omits the field so the site
    falls back to `pose.png`. Only a thumb the record claims must exist.
    """
    from PIL import Image, UnidentifiedImageError

    rid = str(rec.get("id", "?"))
    out: list[Issue] = []
    for key, min_side in (("pose", POSE_MIN_SHORT_SIDE), ("thumb", THUMB_MIN_SHORT_SIDE)):
        rel = rec.get(key)
        if not isinstance(rel, str) or not rel:
            if key == "thumb":
                continue  # no baked thumb: the site falls back to pose.png
            out.append(Issue(rid, "pose", f"the card carries no '{key}' path"))
            continue
        path = site / rel
        if not path.is_file():
            r2_key = rel.replace("\\", "/")
            if r2_key.startswith("assets/"):
                r2_key = r2_key[len("assets/"):]
            if manifest is not None and r2_key in manifest:
                continue  # R2-only asset: not checkable from the local tree
            out.append(Issue(rid, "pose",
                             f"{key} {rel} is missing locally and is not in the R2 manifest"))
            continue
        try:
            with Image.open(path) as im:
                width, height = im.size
                alpha = _alpha_channel(im)
                bbox = alpha.getbbox() if alpha is not None else None
                transparent_share = 0.0
                if bbox:
                    sub = alpha.crop(bbox)
                    hist = sub.histogram()
                    pixels = sub.width * sub.height
                    transparent_share = hist[0] / pixels if pixels else 0.0
        except (UnidentifiedImageError, OSError, ValueError) as exc:
            out.append(Issue(rid, "pose", f"{key} {rel} does not open as an image - {exc}"))
            continue
        if min(width, height) < min_side:
            out.append(Issue(rid, "pose",
                             f"{key} {rel} is {width}x{height}, short side under {min_side} px"))
            continue
        if alpha is None:
            continue  # no alpha channel: the coverage/backdrop test does not apply
        if not bbox:
            out.append(Issue(rid, "pose", f"{key} {rel} is fully transparent (nothing rendered)"))
            continue
        coverage = ((bbox[2] - bbox[0]) * (bbox[3] - bbox[1])) / (width * height)
        if coverage < POSE_MIN_ALPHA_COVERAGE:
            out.append(Issue(rid, "pose",
                             f"{key} {rel} content covers only {coverage:.1%} of the frame "
                             f"(under {POSE_MIN_ALPHA_COVERAGE:.0%})"))
            continue
        if transparent_share < POSE_MIN_TRANSPARENT_SHARE:
            out.append(Issue(rid, "pose",
                             f"{key} {rel} is fully painted ({transparent_share:.1%} transparent inside "
                             f"the alpha box) - a backdrop-only render, not the hero"))
    return out


def check_identity(rec: dict) -> list[Issue]:
    rid = str(rec.get("id", "?"))
    out: list[Issue] = []
    # An announced-but-unreleased hero may have no player-DB row yet, so its
    # attribute/role/rarity are simply not known: those three only WARN until
    # the unit is `new`. The NAME is what makes a card readable, so it stays a
    # failure either way.
    announced_only = bool(rec.get("announced")) and not rec.get("new")
    soft = ("attribute", "role", "rarity") if announced_only else ()
    hard = [f for f in ("name", "attribute", "role", "rarity")
            if f not in soft and not _filled(rec.get(f))]
    if hard:
        out.append(Issue(rid, "identity", f"missing/empty {', '.join(hard)}"))
    missing_soft = [f for f in soft if not _filled(rec.get(f))]
    if missing_soft:
        out.append(Issue(rid, "identity",
                         f"announced, not released yet: no {', '.join(missing_soft)} "
                         f"(no player-DB row)", warn=True))
    name = str(rec.get("name") or "").strip()
    if name:
        lowered = name.lower()
        # "the slug itself" is the internal primary key (c2188_1, c1046_s02) —
        # NOT the kebab `slug` field, which is derived from the name and so
        # always equals it.
        if lowered == UNKNOWN_NAME:
            out.append(Issue(rid, "identity", f"name is the game's '{rec.get('name')}' placeholder"))
        elif lowered in {rid.lower(), _base(rec).lower()}:
            out.append(Issue(rid, "identity", f"name is just the slug itself ('{name}')"))
    return out


def check_signature(rec: dict, signatures: dict[str, list[str]]) -> list[Issue]:
    rid, base = str(rec.get("id", "?")), _base(rec)
    for key in (base, rid):
        expected = signatures.get(key)
        if expected:
            if rec.get("signature_artifacts"):
                return []
            return [Issue(rid, "signature",
                          f"'{key}' is credited with signature artifact(s) {', '.join(expected)} "
                          f"but the card has none")]
    return []


# ── Skill 3 rules ────────────────────────────────────────────────────────────

def _s3_checked(rec: dict) -> bool:
    """The S3 rules apply to playable combat cards only, never to `npc*` rigs."""
    return bool(rec.get("has_combat")) and str(rec.get("kind") or "unit") == "unit"


def _read_card_json(path: Path) -> tuple[dict | None, str | None]:
    """Parse one per-card JSON; a problem comes back as a message, not exit 2.

    The shared inputs (units.json, the voice bank, the model map) fail closed
    with exit 2 because nothing can be checked without them. A per-card sidecar
    or rig is a property of that one card, so an unreadable one is a FAIL line
    for the card - still fail-closed, without throwing away the other results.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, f"cannot read - {exc}"
    except json.JSONDecodeError as exc:
        return None, f"is not valid JSON - {exc}"
    if not isinstance(data, dict):
        return None, "must be a JSON object"
    return data, None


def webp_animation_length(path: Path) -> tuple[int, int]:
    """(ANMF frame count, total frame duration in ms) of an animated WebP.

    Walks the RIFF container chunk by chunk - no decoder, no dependency. Each
    ANMF payload starts with a 16-byte frame header whose bytes 12:15 are the
    frame duration in ms (24-bit little-endian). A still WebP carries no ANMF
    chunk at all, so it reports 0 frames, which is the right answer for "this
    clip does not play".
    """
    with path.open("rb") as fh:
        head = fh.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
            raise ValueError("not a RIFF/WEBP file")
        frames, duration = 0, 0
        while True:
            header = fh.read(8)
            if len(header) < 8:
                break
            chunk, size = header[:4], int.from_bytes(header[4:8], "little")
            consumed = 0
            if chunk == b"ANMF":
                body = fh.read(min(size, 16))
                if len(body) < 16:
                    raise ValueError("truncated ANMF frame header")
                duration += int.from_bytes(body[12:15], "little")
                frames += 1
                consumed = 16
            fh.seek(size - consumed, 1)  # the rest of the chunk payload
            if size & 1:
                fh.seek(1, 1)  # RIFF chunks are even-padded
    return frames, duration


def webm_length(path: Path) -> tuple[int, int]:
    """(frame count, duration in ms) of a video-only WebM, read from its EBML tree."""
    data = path.read_bytes()
    if data[:4] != b"\x1a\x45\xdf\xa3":
        raise ValueError("not a WebM file")

    def vint(at: int, keep_marker: bool) -> tuple[int, int]:
        if at >= len(data) or not data[at]:
            raise ValueError("truncated or bad EBML number")
        size = 9 - data[at].bit_length()
        raw = data[at:at + size]
        if len(raw) < size:
            raise ValueError("truncated EBML number")
        value = int.from_bytes(raw, "big")
        return (value if keep_marker else value & ((1 << 7 * size) - 1)), at + size

    # Segment, Info, Cluster, BlockGroup: step inside; anything else is skipped whole.
    masters = {0x18538067, 0x1549A966, 0x1F43B675, 0xA0}
    frames, scale, ticks, at = 0, 1_000_000, 0.0, 0
    while at < len(data):
        element, at = vint(at, True)
        size, at = vint(at, False)
        if element in masters:
            continue
        if at + size > len(data):
            raise ValueError("truncated WebM element")
        if element in (0xA3, 0xA1):                    # SimpleBlock / Block
            frames += 1
        elif element == 0x2AD7B1:                      # TimestampScale, ns per tick
            scale = int.from_bytes(data[at:at + size], "big")
        elif element == 0x4489:                        # Duration, ticks (4- or 8-byte float)
            ticks = struct.unpack(">f" if size == 4 else ">d", data[at:at + size])[0]
        at += size
    return frames, round(ticks * scale / 1_000_000)


def s3_clip_rel(rid: str, site: Path) -> str:
    """The clip the page opens: the VP9 video, else the older animated WebP."""
    webm = f"assets/{rid}/combat/sk3_full.webm"
    return webm if (site / webm).is_file() else f"assets/{rid}/combat/sk3_full.webp"


def check_s3_clip(rec: dict, site: Path) -> list[Issue]:
    """C1 - a combat card must ship the baked full Skill-3 clip."""
    rid = str(rec.get("id", "?"))
    rel = s3_clip_rel(rid, site)
    if (site / rel).is_file():
        return []
    required = bool(rec.get("new") or rec.get("announced"))
    return [Issue(rid, "s3_clip_present",
                  f"no {rel} - the full Skill 3 clip was never baked",
                  warn=not required)]


def check_s3_plays(rec: dict, site: Path) -> list[Issue]:
    """C2 - the clip must be a Skill 3, and the rig must be able to play it."""
    rid = str(rec.get("id", "?"))
    combat = f"assets/{rid}/combat"
    out: list[Issue] = []

    rig_rel = f"{combat}/{rid}.json"
    anims: list[str] = []
    rig_read = False
    rig_path = site / rig_rel
    if not rig_path.is_file():
        out.append(Issue(rid, "s3_clip_plays_s3",
                         f"the staged combat rig {rig_rel} is missing locally - "
                         f"cannot tell whether the rig can play a Skill 3"))
    else:
        rig, err = _read_card_json(rig_path)
        if err:
            out.append(Issue(rid, "s3_clip_plays_s3", f"{rig_rel} {err}"))
        else:
            rig_read = True
            anims = [str(k) for k in (rig.get("animations") or {})]
            if not any(S3_ANIMATION.match(a) for a in anims):
                shown = ", ".join(sorted(anims)[:8]) or "none"
                more = ", ..." if len(anims) > 8 else ""
                out.append(Issue(rid, "s3_clip_plays_s3",
                                 f"rig {rig_rel} carries no skill3 animation "
                                 f"(it has {shown}{more})"))

    sidecar_rel = f"{combat}/s3.json"
    sidecar = site / sidecar_rel
    if sidecar.is_file():
        plan, err = _read_card_json(sidecar)
        if err:
            out.append(Issue(rid, "s3_clip_plays_s3", f"{sidecar_rel} {err}"))
        else:
            problems: list[str] = []
            segments = plan.get("segments")
            if not isinstance(segments, list) or not segments:
                problems.append("the segment schedule is empty")
                segments = []
            end = plan.get("end")
            if isinstance(end, bool) or not isinstance(end, (int, float)) or end <= 0:
                problems.append(f"the schedule end is {end!r}, not a positive ms")
            if rig_read:
                named = [str(s.get("anim")) for s in segments if isinstance(s, dict)]
                unknown = sorted({a for a in named if a not in anims})
                if unknown:
                    problems.append("segment animation(s) not on the rig: "
                                    + ", ".join(unknown))
            if problems:
                out.append(Issue(rid, "s3_clip_plays_s3",
                                 f"{sidecar_rel}: " + "; ".join(problems)))

    clip_rel = s3_clip_rel(rid, site)
    webm = clip_rel.endswith(".webm")
    clip = site / clip_rel
    if clip.is_file():
        try:
            frames, duration = (webm_length if webm else webp_animation_length)(clip)
        except (OSError, ValueError, struct.error) as exc:
            out.append(Issue(rid, "s3_clip_plays_s3",
                             f"{clip_rel} does not read as {'a WebM' if webm else 'an animated WebP'} - {exc}"))
        else:
            if frames < S3_MIN_FRAMES:
                out.append(Issue(rid, "s3_clip_plays_s3",
                                 f"{clip_rel} has {frames} frame(s), under the "
                                 f"{S3_MIN_FRAMES}-frame floor of a playable S3"))
            if duration < S3_MIN_DURATION_MS:
                out.append(Issue(rid, "s3_clip_plays_s3",
                                 f"{clip_rel} runs {duration} ms, under the "
                                 f"{S3_MIN_DURATION_MS} ms floor of a playable S3"))
    return out


def check_s3_camera(rec: dict, site: Path) -> list[Issue]:
    """C3 - the viewer-path sidecar must carry a camera track that does something."""
    rid = str(rec.get("id", "?"))
    rel = f"assets/{rid}/combat/s3.json"
    path = site / rel
    if not path.is_file():
        return [Issue(rid, "s3_camera_track",
                      f"no {rel} - the bake shipped without a schedule/camera "
                      f"sidecar (an exact-only bake writes none)", warn=True)]
    plan, err = _read_card_json(path)
    if err:
        return [Issue(rid, "s3_camera_track", f"{rel} {err}")]
    camera = plan.get("camera")
    if not isinstance(camera, list) or not camera:
        return [Issue(rid, "s3_camera_track",
                      f"{rel}: the camera track is empty (no cam/zoom/shake event)")]
    dead: list[str] = []
    for index, event in enumerate(camera):
        if not isinstance(event, dict) or event.get("kind") != "shake":
            continue
        keys = event.get("keys")
        # render/skill3.js samples only keys[].x / keys[].y for a shake, so an
        # event without one of those is a no-op (a cm rig that decoded to a
        # single keyframe), not a camera beat.
        if isinstance(keys, list) and any(
                isinstance(k, dict) and ("x" in k or "y" in k) for k in keys):
            continue
        count = len(keys) if isinstance(keys, list) else 0
        dead.append(f"#{index} ('{event.get('src') or '?'}', {count} keyframe(s))")
    if dead:
        return [Issue(rid, "s3_camera_track",
                      f"{rel}: shake event(s) with no x/y key - the cm rig decoded "
                      f"to nothing: {', '.join(dead)}")]
    return []


# ── driver ───────────────────────────────────────────────────────────────────

def check(units: list[dict], voices: dict, model_map: dict,
          site: Path = SITE, manifest: set[str] | None = None,
          signatures: dict[str, list[str]] | None = None,
          unit: str | None = None,
          all_units: bool = False) -> tuple[list[Issue], int]:
    """Run every rule over the selected records; returns (issues, count)."""
    if unit:
        selected = [r for r in units if str(r.get("id")) == unit]
        if not selected:
            raise InputError(f"--unit {unit}: no such record in units.json")
    elif all_units:
        selected = units
    else:
        selected = [r for r in units if r.get("new") or r.get("announced")]

    signatures = signatures or {}
    by_id = {str(r.get("id")): r for r in units if r.get("id")}
    issues: list[Issue] = []
    for rec in selected:
        issues += check_voices(rec, voices)
        issues += check_combat(rec, model_map)
        issues += check_single_card(rec, by_id, site)
        issues += check_assets(rec, site, manifest)
        issues += check_identity(rec)
        issues += check_signature(rec, signatures)
        if _s3_checked(rec):
            issues += check_s3_clip(rec, site)
            issues += check_s3_plays(rec, site)
            issues += check_s3_camera(rec, site)
    return issues, len(selected)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--site", default=str(SITE))
    ap.add_argument("--units", default=str(SITE / "data" / "units.json"))
    ap.add_argument("--voices", default=str(SITE / "data" / "voices_audio.json"))
    ap.add_argument("--model-map", default=str(ROOT / "data_external" / "model_map_from_db.json"))
    ap.add_argument("--roster", default=str(ROOT / "data_external" / "roster.json"))
    ap.add_argument("--owners", default=str(ROOT / "data_external" / "artifact_owners.json"))
    ap.add_argument("--r2-manifest", default=None,
                    help="deploy's R2 manifest (default: r2_files.txt at the repo root)")
    sel = ap.add_mutually_exclusive_group()
    sel.add_argument("--all", action="store_true", help="check every unit, not just new/announced")
    sel.add_argument("--unit", default=None, help="check one unit id (e.g. c2188_1)")
    a = ap.parse_args(argv)

    try:
        units = load_units(Path(a.units))
        voices = load_voices(Path(a.voices))
        model_map = load_model_map(Path(a.model_map))
        manifest = load_r2_manifest(Path(a.r2_manifest) if a.r2_manifest else None)
        if manifest is None:
            print("   (no R2 manifest found - a missing local pose fails closed)", file=sys.stderr)
        signatures = load_signature_expectations(Path(a.roster), Path(a.owners))
        issues, checked = check(units, voices, model_map, Path(a.site), manifest,
                                signatures, a.unit, a.all)
    except InputError as exc:
        print(f"INPUT ERROR: {exc}")
        return 2

    fails = [i for i in issues if not i.warn]
    warns = [i for i in issues if i.warn]
    for issue in fails + warns:
        print(issue.line())
    if fails:
        print(f"release_check: {checked} unit(s) checked - {len(fails)} FAIL, "
              f"{len(warns)} WARN. An incomplete hero must not publish "
              f"(docs/reference/release_check.md).")
        return 1
    note = f", {len(warns)} warning(s)" if warns else ""
    print(f"release_check OK - {checked} unit(s) checked, no failures{note}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
