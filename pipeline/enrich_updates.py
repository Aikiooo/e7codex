"""Enrich site/data/updates.json with substory_main.db cast + media metadata.

PREVIEW / feature branch tool. Run AFTER pipeline/build_index.py (needs existing
updates.json + units.json). Safe to re-run; merges DB fields onto (or adds)
update entries without rewriting banner/story paths already staged from
filename tokens.

What this adds per codename (updates-style `v###aa` / `vxxNaa`):
  heroes   — cast from substory_main (c-slugs resolved against units.json)
  featured — best single featured hero (if any)
  artifacts — event artifacts from `artifact=ef*` (and known ef* item tokens),
              resolved against artifacts.json for portraits in Featured
  db_banner — in-game banner stem from col[34] (e.g. ss_vsu1aa0_bi)
  videos   — cinema clips as objects {id, label, src, source}
             DB ref cinema/mov_X.mp4 maps to cinema/<lang>/fhd/mov_X.mp4
             (public webpubs CDN + optional local stage under assets/_cinema/)
  items    — sample of event-scoped item/token ids (ma_*, ef*)
  db_only  — true when entry has no filename-scanned banners/story yet

Older seasonal events often list heroes without codename-prefixed art files;
this is the gap the filename scan cannot close. See discussion on private
branch feature/updates-db-enrich.

Usage:
  python pipeline/enrich_updates.py
  python pipeline/enrich_updates.py --dry-run
  python pipeline/enrich_updates.py --no-download   # CDN src only, no local stage
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import artifacts as art_db  # cipher primitives + RAW_DIR (pipeline/artifacts.py)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:
    from e7lib.config import GAME_CINEMA_DIR   # optional <game>/data.unpacked/cinema
except Exception:                              # config unreadable: no local game root
    GAME_CINEMA_DIR = None
from indexing.tables import SIGNATURE_ARTIFACTS  # noqa: E402  manual unit→art map
SITE_DATA = ROOT / "site" / "data"
SITE_ASSETS = ROOT / "site" / "assets"
UPDATES_PATH = SITE_DATA / "updates.json"
UNITS_PATH = SITE_DATA / "units.json"
ARTIFACTS_PATH = SITE_DATA / "artifacts.json"
ARTIFACTS_DB_PATH = ROOT / "data_external" / "artifacts_from_db.json"
LABELS_PATH = ROOT / "data_external" / "codename_labels.json"
SUBSTORY_DB = art_db.OUT_DB / "substory_main.db"

# DB stores logical ids like cinema/mov_sum2025_1.mp4; the real files live at
# cinema/<lang>/fhd/<basename> on the public webpubs CDN (and sometimes in the
# media pack under data.unpacked/cinema/). Event movies are NOT in media.pigz —
# only a handful of evergreen cinematics are. See cinema_paths().
DEFAULT_CINEMA_LANG = "en"
CINEMA_FALLBACK_LANGS = ("ko", "ja")
R2_BASE = "https://assets.e7codex.com"
PAGES_MAX_FILE = 25 * 1024 * 1024      # Cloudflare Pages cap for one file

# Updates-style codenames the Updates view already understands.
UPDATES_CODE_RE = re.compile(r"^v[a-z0-9]{3}aa$", re.I)
# Portrait / skin c-slugs. Standalone (c1001, c1091_s01) OR embedded in item
# tokens (ma_emo_c2125_drink_001, ma_c5128_sd01) — summer minigame rows often
# only mention cast inside reward/emote ids.
C_SLUG_RE = re.compile(
    r"(?:(?<=^)|(?<=[^a-z0-9]))(c\d{4}(?:_s\d{2})?(?:_1)?)(?=$|[^a-z0-9])",
    re.I,
)
# Event item / reward tokens (keep short list for the UI).
ITEM_RE = re.compile(r"\b(?:ma_[a-z0-9_]+|ef[a-z0-9]+|ecs\d+[a-z]?)\b", re.I)
# A character code at the START of a string (c1019, c1019_s01, npc1489) — used
# to recognise art stems taken from story_character.db name keys.
CODE_SLUG_RE = re.compile(r"^(c\d+|npc\d+)", re.I)
# Explicit event-artifact slots in substory rows: artifact=efa26 / artifact=ef441
ARTIFACT_ASSIGN_RE = re.compile(r"artifact=([a-z][a-z0-9_]*)", re.I)
# Standalone equip identifiers that may appear as reward tokens.
EF_IDENT_RE = re.compile(r"\b(ef[a-z]?\d+)\b", re.I)
VIDEO_RE = re.compile(r"(?:cinema/)?[\w./-]+\.mp4", re.I)

# Cast roles from substory_main (seasonal / collab schema):
#   [31]  often the lead hero / skin (c#### or c####_s##)
#   [61]  secondary form mapping (e.g. vrimaa_1=c1122)
#   [63]/[65] featured event cast — the stars (new units / collab heroes)
#   [67]  free / bonus units that get substory buffs (NOT new releases)
# Do NOT flatten 63+67 into one list — the UI labels them differently.
FEATURED_COLS = (63, 65, 31, 61, 52)
BONUS_COLS = (67,)

# Older seasonal events often omit cinema/ refs in substory_main, but the
# public CDN still hosts year-keyed clips (mov_sum2021_1, mov_val2024_1, …).
# Map updates codename prefix → cinema stem season token.
SEASON_MOV_PREFIX = {
    "vsu": "sum",  # summer
    "vva": "val",  # valentine
}

# Manual signature artifacts (unit base → art####) live in the roster — the same
# map build_index reads: edit data_external/roster.json (docs/reference/roster.md).
# Used when:
#   - CeciliaBot timeline has no pair yet (brand-new EE), or
#   - unit is held / unreleased (still map for local enrich).
# Full auto map: data_external/artifact_owners.json from
# pipeline/artifact_owners.py (CeciliaBot timeline new-hero + new-art).
# Manual wins on conflict when merging into the unit→arts lookup.
OWNERS_PATH = ROOT / "data_external" / "artifact_owners.json"

# Story files that are stage-cast portraits (Panic minigame roster art), not
# event CG / story stills. Same idea as build_index STORY_SKIP.
STORY_SKIP_RE = re.compile(
    r"_th\.|_blur\.|(?:^|_)silhouette|panic_stage", re.I
)


def year_of(code: str) -> int | None:
    c = code.lower()
    if len(c) == 6 and c[3].isdigit():
        return 2020 + int(c[3])
    return None


def infer_seasonal_cinema(code: str) -> str | None:
    """Guess cinema/mov_{season}{year}_1.mp4 from a seasonal codename.

    e.g. vsu1aa → cinema/mov_sum2021_1.mp4, vva4aa → cinema/mov_val2024_1.mp4.
    Returns None when the codename is not a known seasonal series.
    Caller must verify the file exists (local or CDN) before attaching.
    """
    c = (code or "").lower()
    if not UPDATES_CODE_RE.match(c):
        return None
    season = SEASON_MOV_PREFIX.get(c[:3])
    y = year_of(c)
    if not season or y is None:
        return None
    return f"cinema/mov_{season}{y}_1.mp4"


def filter_story_paths(paths: list[str] | None) -> list[str]:
    """Drop thumbs / silhouettes / Panic stage-cast portraits from story art_db."""
    if not paths:
        return []
    out: list[str] = []
    for p in paths:
        name = Path(str(p).replace("\\", "/")).name
        if STORY_SKIP_RE.search(name):
            continue
        out.append(p)
    return out


def decode_substory_rows(keymap) -> list[list[str]]:
    plain = art_db.outer_decrypt_db(SUBSTORY_DB.read_bytes())
    rows: list[list[str]] = []
    for key, val in art_db.cdbm_rows(plain):
        if key.startswith(b'\t'):
            continue
        if key[:4] == b'\x1b\x6b\x00\x00':
            pt = art_db.decrypt_value(val, keymap)
        else:
            pt = val
        if not pt:
            continue
        rows.append([c.decode("utf-8", "replace") for c in pt.split(b"\x00")])
    return rows


def extract_slugs_from_cell(cell: str) -> list[str]:
    return [m.group(1).lower() for m in C_SLUG_RE.finditer(cell or "")]


def _unique_slugs(row: list[str], cols: tuple[int, ...]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for col in cols:
        if col >= len(row):
            continue
        for s in extract_slugs_from_cell(row[col]):
            if s not in seen:
                seen.add(s)
                ordered.append(s)
    return ordered


def pick_cast_roles(row: list[str]) -> dict[str, list[str]]:
    """Split event cast into featured vs free/bonus units.

    Featured = heroes the event is *about* (new unit, skin, collab stars).
    Bonus    = pre-existing units given free/buff slots for the event mode.
    Related  = fallback scrape from reward/emote tokens when the formal
               cast columns are empty (e.g. recent minigame summers).
    """
    featured = _unique_slugs(row, FEATURED_COLS)
    bonus = [s for s in _unique_slugs(row, BONUS_COLS) if s not in set(featured)]

    related: list[str] = []
    if not featured and not bonus:
        # Minigame-style rows only mention cast inside ma_emo_c#### / reward ids.
        skip = set(FEATURED_COLS) | set(BONUS_COLS)
        seen: set[str] = set()
        for i, cell in enumerate(row):
            if i in skip:
                continue
            for s in extract_slugs_from_cell(cell):
                if s not in seen:
                    seen.add(s)
                    related.append(s)

    return {"featured": featured, "bonus": bonus, "related": related}


# Panic minigame (content_panic / panic_stage) — e.g. vsu6aa summer 2026.
# These events leave substory_main cast cols empty; the roster lives in stage
# thumbs + voice paths instead.
PANIC_SLUG_RE = re.compile(
    r"(?:^|[_/])((?:c|npc)\d{4}(?:_s\d{2})?)(?=[._/]|$)",
    re.I,
)
PANIC_STAGE_DB = art_db.OUT_DB / "panic_stage.db"
CONTENT_PANIC_DB = art_db.OUT_DB / "content_panic.db"
STORY_ACTION_MAIN_DB = art_db.OUT_DB / "story_action_main.db"
STORY_CHARACTER_DB = art_db.OUT_DB / "story_character.db"
# substory_main row[2] schema tag of an event told as a chapter list — the schema
# that carries NO cast columns (see load_story_action_cast).
SUBSTORY_LIST_SCHEMA = "substory_list_story"
# Stage placement cells also name scene NPCs (npc1489), which C_SLUG_RE skips;
# the story-action cast needs them so they can be mapped to their art stem.
STAGE_SLUG_RE = re.compile(
    r"(?:(?<=^)|(?<=[^a-z0-9]))((?:c\d{4}(?:_s\d{2})?(?:_1)?|npc\d{4}))(?=$|[^a-z0-9])",
    re.I,
)
UNRELEASED_PATH = ROOT / "data_external" / "unreleased_units.json"


def _decode_db_rows(path: Path, keymap) -> list[list[str]]:
    if not path.exists():
        return []
    plain = art_db.outer_decrypt_db(path.read_bytes())
    rows: list[list[str]] = []
    for key, val in art_db.cdbm_rows(plain):
        if key.startswith(b'\t'):
            continue
        if key[:4] == b'\x1b\x6b\x00\x00':
            pt = art_db.decrypt_value(val, keymap)
        else:
            pt = val
        if not pt:
            continue
        rows.append([c.decode("utf-8", "replace") for c in pt.split(b"\x00")])
    return rows


def load_panic_cast(keymap) -> dict[str, dict[str, list[str]]]:
    """codename -> {featured: [...], related: [...]} from Panic tables.

    content_panic.db: event key + voice paths like voc/vsu6aa/c5190/...
      → those c-slugs are the mode's featured / playable character(s).
    panic_stage.db: stage ids vsu6aa_p_01 + thumb
      substory/panic/ui/vsu6aa_panic_stage_c2102_th.png
      → stage portrait cast (mostly existing heroes), as related.
    """
    out: dict[str, dict[str, list[str]]] = {}

    def bucket(code: str) -> dict[str, list[str]]:
        code = code.lower()
        if code not in out:
            out[code] = {"featured": [], "related": []}
        return out[code]

    def add(lst: list[str], slug: str) -> None:
        s = slug.lower()
        if s not in lst:
            lst.append(s)

    for r in _decode_db_rows(CONTENT_PANIC_DB, keymap):
        if not r:
            continue
        code = (r[0] or "").strip().lower()
        if not code or not UPDATES_CODE_RE.match(code):
            # allow base code even if not aa-form? keep updates-style only
            if not re.match(r"^v[a-z0-9]{3,6}a$", code):
                continue
        b = bucket(code)
        for cell in r:
            for m in PANIC_SLUG_RE.finditer(cell or ""):
                add(b["featured"], m.group(1))

    for r in _decode_db_rows(PANIC_STAGE_DB, keymap):
        if not r:
            continue
        m = re.match(r"^(v[a-z0-9]+)_p_", (r[0] or "").lower())
        if not m:
            continue
        code = m.group(1)
        b = bucket(code)
        feat = set(b["featured"])
        blob = " ".join(r)
        for hit in PANIC_SLUG_RE.findall(blob):
            s = hit.lower()
            if s in feat:
                continue
            add(b["related"], s)

    return out


def load_unreleased_slugs() -> set[str]:
    """Slugs held back from public cast lists (unreleased guard)."""
    out: set[str] = set()
    if not UNRELEASED_PATH.exists():
        return out
    try:
        data = json.loads(UNRELEASED_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return out
    if isinstance(data, dict):
        for key in ("manual", "units", "slugs", "ids"):
            val = data.get(key)
            if isinstance(val, list):
                out.update(str(x).lower() for x in val)
        # names_from_db style: {"c5190": "...", ...} under various keys
        for key in ("unreleased", "by_id"):
            val = data.get(key)
            if isinstance(val, dict):
                out.update(str(k).lower() for k in val)
        # flat list at top? no
    elif isinstance(data, list):
        out.update(str(x).lower() for x in data)
    return out


def unrel_token_hit(text: str, unreleased: set[str]) -> bool:
    """True when a held slug appears as a consecutive token sequence in text.

    Split on [^a-z0-9]+ (never \\b — `_c5190_` has no word boundary); sequence
    match so a held `_1` variant doesn't flag its released base. Used to keep
    raw DB tokens (items chips, db_banner stems) out of public updates.json."""
    toks = [t for t in re.split(r"[^a-z0-9]+", text.lower()) if t]
    for u in unreleased:
        parts = tuple(p for p in re.split(r"[^a-z0-9]+", u) if p)
        if not parts:
            continue
        # Single-part slugs also match as a token PREFIX: 'ss_c6023a0_bi'
        # tokenizes to one fused token 'c6023a0' with no separator.
        if len(parts) == 1:
            if any(t == parts[0] or t.startswith(parts[0]) for t in toks):
                return True
        elif any(tuple(toks[i:i + len(parts)]) == parts
                 for i, t in enumerate(toks) if t == parts[0]):
            return True
    return False


def load_story_character_slugs(keymap) -> dict[str, str]:
    """code -> the art slug its `chrn_` name key carries (story_character.db).

    Columns: [id = KR name, export_id, name = chrn_<stem>, image = <code>]. A
    hero reused as a scene NPC carries the hero's own art stem under the npc
    code (npc1489 -> chrn_c5002 = Bunny Girl Maid Cecilia), and that hero page
    is what a cast strip should link, not the unnamed npc rig."""
    out: dict[str, str] = {}
    for r in _decode_db_rows(STORY_CHARACTER_DB, keymap):
        if len(r) < 4:
            continue
        code = (r[3] or "").strip().lower()
        name = (r[2] or "").strip().lower()
        if not code or not name.startswith("chrn_"):
            continue
        stem = name[len("chrn_"):]
        if CODE_SLUG_RE.match(stem):
            out.setdefault(code, stem)
    return out


def load_story_action_cast(keymap,
                           art_slugs: dict[str, str] | None = None) -> dict[str, list[str]]:
    """codename -> c-slugs that stand on stage, from story_action_main.db.

    The new event schema (2026-10 onward, e.g. vha6aa) leaves substory_main's
    cast columns empty and ships no Panic tables, so the ONLY cast the pack
    records is the stage choreography: `character_l` / `character_r` hold
    `<slug>,<x>,<y>` lists per scene id (`<codename>_<NNN>_<n>`). Monster slots
    (m####/cleardummy) are not cast and stay out. The story TEXT itself is not
    an option — the `.scsb` scripts are XXTEA-encrypted with a server-pushed
    per-date key (see data/_game_re/scsb_re/REPORT.md)."""
    art_slugs = art_slugs or {}
    counts: dict[str, collections.Counter] = {}
    for r in _decode_db_rows(STORY_ACTION_MAIN_DB, keymap):
        if len(r) < 7:
            continue
        code = (r[0] or "").split("_")[0].strip().lower()
        if not UPDATES_CODE_RE.match(code):
            continue
        for cell in (r[5], r[6]):
            for m in STAGE_SLUG_RE.finditer(cell or ""):
                code_slug = m.group(1).lower()
                slug = art_slugs.get(code_slug, code_slug)
                if STAGE_SLUG_RE.match(slug) and slug.startswith("npc"):
                    continue          # npc with no art stem on record — not a page
                counts.setdefault(code, collections.Counter())[slug] += 1
    return {code: [s for s, _n in c.most_common()] for code, c in counts.items()}


def merge_story_action_cast(
    roles: dict[str, list[str]],
    cast: list[str] | None,
) -> dict[str, list[str]]:
    """Use the stage cast only when nothing else supplied one.

    These are the event's own actors, so they are featured: the data carries no
    "bonus vs stage" split for a new-schema event, and inventing one would be a
    hand list. Held slugs are filtered later, in materialize()."""
    if not cast or roles["featured"] or roles["bonus"] or roles["related"]:
        return roles
    return {"featured": list(cast), "bonus": [], "related": []}


def merge_panic_cast(
    roles: dict[str, list[str]],
    panic: dict[str, list[str]] | None,
) -> dict[str, list[str]]:
    """Fold Panic roster into classic cast roles without duplicating."""
    if not panic:
        return roles
    featured = list(roles["featured"])
    bonus = list(roles["bonus"])
    related = list(roles["related"])
    seen = set(featured) | set(bonus) | set(related)

    for s in panic.get("featured") or []:
        if s not in seen:
            featured.append(s)
            seen.add(s)
    for s in panic.get("related") or []:
        if s not in seen:
            # Stage portraits of existing units → related (not "new release")
            related.append(s)
            seen.add(s)

    return {"featured": featured, "bonus": bonus, "related": related}


def promote_event_releases(
    roles: dict[str, list[str]],
    code: str,
    by_id: dict,
    by_base: dict,
) -> dict[str, list[str]]:
    """Lift real event releases out of stage-cast into featured.

    Panic stages mix brand-new units (c2148, c5147 for vsu6aa) with a long
    roster of older heroes used as photo targets. Classic substory cols aren't
    filled, so we promote by units.json `released` date:

      - codename year digit (vsu6aa → 2026) → any cast unit released that year
        is featured (sorted newest-first)
      - units flagged `new` also promote
      - everyone else stays stage cast (related)
    """
    year = year_of(code)
    featured = list(roles["featured"])
    bonus = list(roles["bonus"])
    related = list(roles["related"])
    feat_set = set(featured)

    def released_of(slug: str) -> str:
        u = resolve_unit(slug, by_id, by_base)
        if not u:
            return ""
        return str(u.get("released") or "")

    def is_event_release(slug: str) -> bool:
        u = resolve_unit(slug, by_id, by_base)
        if not u:
            return False
        if u.get("new"):
            return True
        rel = str(u.get("released") or "")
        if year and rel.startswith(str(year)):
            return True
        return False

    promoted: list[str] = []
    kept: list[str] = []
    for s in related:
        if s in feat_set:
            continue
        if is_event_release(s):
            promoted.append(s)
            feat_set.add(s)
        else:
            kept.append(s)

    # Newest release first among promoted, then original featured leads.
    promoted.sort(key=lambda s: released_of(s), reverse=True)
    # Keep original featured order, then promoted releases.
    featured = [s for s in featured if s not in set(promoted)] + promoted

    return {"featured": featured, "bonus": bonus, "related": kept}


def extract_items(row: list[str], limit: int = 12) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for cell in row:
        for m in ITEM_RE.finditer(cell or ""):
            tok = m.group(0)
            # Drop pure codename-echo tokens if any slip through.
            if tok in seen:
                continue
            seen.add(tok)
            out.append(tok)
            if len(out) >= limit:
                return out
    return out


def load_artifact_indexes() -> tuple[dict[str, dict], dict[str, str], set[str]]:
    """Return (by_art_id, ident→art_id, unreleased art ids).

    by_art_id is the staged site catalog (has art_full for UI). ident map comes
    from artifacts_from_db.json so substory `artifact=efw35` resolves to art####.
    """
    by_art: dict[str, dict] = {}
    if ARTIFACTS_PATH.exists():
        try:
            for rec in json.loads(ARTIFACTS_PATH.read_text(encoding="utf-8")):
                aid = (rec.get("id") or "").lower()
                if aid:
                    by_art[aid] = rec
        except Exception:
            pass

    ident_to_art: dict[str, str] = {}
    if ARTIFACTS_DB_PATH.exists():
        try:
            raw = json.loads(ARTIFACTS_DB_PATH.read_text(encoding="utf-8"))
            for aid, rec in raw.items():
                ident = (rec.get("identifier") or "").lower()
                if ident:
                    ident_to_art[ident] = aid.lower()
                # Also allow looking up by art id as identity.
                ident_to_art[aid.lower()] = aid.lower()
        except Exception:
            pass
    # Site catalog may have identifiers only via name; ensure art ids resolve.
    for aid in by_art:
        ident_to_art.setdefault(aid, aid)

    unrel: set[str] = set()
    try:
        sys.path.insert(0, str(ROOT))
        from indexing.tables import UNRELEASED_ARTIFACTS  # noqa: WPS433
        unrel = {a.lower() for a in UNRELEASED_ARTIFACTS}
    except Exception:
        pass
    return by_art, ident_to_art, unrel


def extract_artifact_idents(row: list[str]) -> list[str]:
    """Ordered unique equip identifiers for event artifacts.

    Prefer explicit `artifact=ef…` assignments (substory reward/buff slots);
    also pick up known `ef…` tokens that appear as free-floating item ids.
    """
    ordered: list[str] = []
    seen: set[str] = set()

    def add(tok: str) -> None:
        t = tok.lower()
        if t in seen:
            return
        seen.add(t)
        ordered.append(t)

    for cell in row:
        for m in ARTIFACT_ASSIGN_RE.finditer(cell or ""):
            add(m.group(1))
    for cell in row:
        for m in EF_IDENT_RE.finditer(cell or ""):
            add(m.group(1))
    return ordered


def _artifact_card(rec: dict) -> dict:
    card = {
        "id": rec["id"],
        "name": rec.get("name") or rec["id"],
        "kind": "artifact",
        "role": "featured",
    }
    if rec.get("art_full"):
        card["art_full"] = rec["art_full"]
    if rec.get("art_lobby"):
        card["art_lobby"] = rec["art_lobby"]
    if rec.get("rarity") is not None:
        card["rarity"] = rec["rarity"]
    if rec.get("role"):
        card["class"] = rec["role"]  # warrior/… — not cast role
    if rec.get("cecilia"):
        card["cecilia"] = rec["cecilia"]
    if rec.get("slug"):
        card["slug"] = rec["slug"]
    return card


def materialize_artifacts(
    idents: list[str],
    by_art: dict[str, dict],
    ident_to_art: dict[str, str],
    unrel: set[str],
    limit: int = 8,
    extra_art_ids: list[str] | None = None,
) -> list[dict]:
    """Map equip identifiers (+ optional art#### extras) → Featured artifact cards."""
    out: list[dict] = []
    seen_art: set[str] = set()

    def try_add(aid: str) -> bool:
        a = aid.lower()
        if not a or a in seen_art or a in unrel:
            return False
        rec = by_art.get(a)
        if not rec or rec.get("unreleased"):
            return False
        seen_art.add(a)
        out.append(_artifact_card(rec))
        return True

    for ident in idents:
        aid = ident_to_art.get(ident.lower()) or (
            ident.lower() if ident.lower() in by_art else None
        )
        if aid:
            try_add(aid)
        if len(out) >= limit:
            return out

    for aid in extra_art_ids or []:
        try_add(aid)
        if len(out) >= limit:
            break
    return out


def load_unit_signature_arts() -> dict[str, list[str]]:
    """c#### → [art####] from owners file + manual overrides."""
    out: dict[str, list[str]] = {}
    if OWNERS_PATH.exists():
        try:
            raw = json.loads(OWNERS_PATH.read_text(encoding="utf-8"))
            for cid, aids in (raw.get("unit_to_arts") or {}).items():
                if not isinstance(aids, list):
                    continue
                out[cid.lower()] = [str(a).lower() for a in aids]
        except Exception:
            pass
    # Manual overrides fully replace the owners-file list for that unit so a
    # fixed exclusive is not polluted by a stale wrong link.
    for cid, aids in SIGNATURE_ARTIFACTS.items():
        out[cid.lower()] = list(dict.fromkeys(str(a).lower() for a in aids))
    return out


# Class aliases so unit.role and artifact.role line up for auto-learn.
_ROLE_NORM = {
    "soul-weaver": "manauser", "manauser": "manauser",
    "thief": "assassin", "assassin": "assassin",
    "warrior": "warrior", "knight": "knight",
    "ranger": "ranger", "mage": "mage",
}


def _norm_role(r: str | None) -> str | None:
    if not r:
        return None
    return _ROLE_NORM.get(r.lower(), r.lower())


def auto_learn_owners_from_substory(
    db_by_code: dict[str, list[str]],
    by_id: dict,
    by_base: dict,
    by_art: dict[str, dict],
    ident_to_art: dict[str, str],
    *,
    dry_run: bool = False,
) -> int:
    """Grow OUR artifact_owners.json from substory without CeciliaBot.

    The game does not store artifact→hero ownership. Best self-sufficient signal
    on each event row: unique class 1:1 between featured cast and `artifact=ef…`
    slots (works well for collabs; misses Panic rows with no artifact= cols).

    Never overwrites an existing art→unit owner (first-seen wins). Manual
    SIGNATURE_ARTIFACTS still applied at read time via load_unit_signature_arts.
    Returns number of new pairs written.
    """
    # Build class → unit for each event from featured only.
    new_pairs: list[tuple[str, str, str, str]] = []  # unit, art, role, code
    for code, row in db_by_code.items():
        roles = pick_cast_roles(row)
        feat = roles["featured"]
        if not feat:
            continue
        units_by_role: dict[str, list[str]] = {}
        for slug in feat:
            u = resolve_unit(slug, by_id, by_base)
            if not u:
                continue
            rr = _norm_role(u.get("role"))
            if not rr:
                continue
            base = (u.get("base_id") or u["id"]).lower()
            m = re.match(r"^(c\d{4})", base)
            base = m.group(1) if m else base
            units_by_role.setdefault(rr, []).append(base)

        arts_by_role: dict[str, list[str]] = {}
        for ident in extract_artifact_idents(row):
            aid = ident_to_art.get(ident.lower())
            if not aid:
                continue
            rec = by_art.get(aid) or {}
            # Prefer staged role; fall back to empty.
            rr = _norm_role(rec.get("role") or rec.get("class"))
            if not rr and aid in by_art:
                rr = _norm_role(by_art[aid].get("role"))
            # artifacts_from_db role may only be in ident_to_art path — reload
            if not rr:
                # class stored on card as "class" after materialize; raw site uses role
                pass
            if rr:
                arts_by_role.setdefault(rr, []).append(aid.lower())

        # Also use DB role from artifacts_from_db via reverse lookup
        if ARTIFACTS_DB_PATH.exists():
            try:
                adb = json.loads(ARTIFACTS_DB_PATH.read_text(encoding="utf-8"))
            except Exception:
                adb = {}
            for ident in extract_artifact_idents(row):
                aid = ident_to_art.get(ident.lower())
                if not aid:
                    continue
                rr = _norm_role((adb.get(aid) or {}).get("role"))
                if rr:
                    arts_by_role.setdefault(rr, []).append(aid.lower())

        for rr, us in units_by_role.items():
            us = list(dict.fromkeys(us))
            as_ = list(dict.fromkeys(arts_by_role.get(rr) or []))
            if len(us) == 1 and len(as_) == 1:
                new_pairs.append((us[0], as_[0], rr, code))

    if not new_pairs:
        return 0

    # Load or init owners file.
    if OWNERS_PATH.exists():
        try:
            owners = json.loads(OWNERS_PATH.read_text(encoding="utf-8"))
        except Exception:
            owners = {}
    else:
        owners = {
            "source": "mixed (CeciliaBot bootstrap + local auto-learn)",
            "unit_to_arts": {},
            "art_to_unit": {},
            "pairs": [],
        }

    unit_to_arts: dict = dict(owners.get("unit_to_arts") or {})
    art_to_unit: dict = dict(owners.get("art_to_unit") or {})
    pairs: list = list(owners.get("pairs") or [])
    n_new = 0
    for cid, aid, rr, code in new_pairs:
        if aid in art_to_unit:
            continue  # first-seen owner wins
        art_to_unit[aid] = cid
        lst = list(unit_to_arts.get(cid) or [])
        if aid not in lst:
            lst.append(aid)
        unit_to_arts[cid] = lst
        pairs.append({
            "art": aid, "unit": cid, "role": rr, "code": code,
            "source": "substory_role_1to1",
        })
        n_new += 1

    if n_new and not dry_run:
        owners["unit_to_arts"] = dict(sorted(unit_to_arts.items()))
        owners["art_to_unit"] = dict(sorted(art_to_unit.items()))
        owners["pairs"] = pairs
        if "CeciliaBot" in str(owners.get("source") or "") and "auto-learn" not in str(owners.get("source")):
            owners["source"] = (
                str(owners["source"]) + " + local substory_role_1to1 auto-learn"
            )
        elif not owners.get("source"):
            owners["source"] = "local substory_role_1to1 auto-learn"
        OWNERS_PATH.parent.mkdir(parents=True, exist_ok=True)
        OWNERS_PATH.write_text(
            json.dumps(owners, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return n_new


def signature_art_ids_for_cast(
    slugs: list[str], unit_arts: dict[str, list[str]] | None = None
) -> list[str]:
    """art#### for signature artifacts of featured cast (base c#### peel)."""
    unit_arts = unit_arts if unit_arts is not None else load_unit_signature_arts()
    out: list[str] = []
    seen: set[str] = set()
    for slug in slugs:
        s = (slug or "").lower()
        m = re.match(r"^(c\d{4})", s)
        base = m.group(1) if m else s
        for aid in unit_arts.get(base, []):
            a = aid.lower()
            if a not in seen:
                seen.add(a)
                out.append(a)
    return out


def extract_videos(row: list[str]) -> list[str]:
    """Return logical DB paths (cinema/mov_X.mp4)."""
    out: list[str] = []
    seen: set[str] = set()
    for cell in row:
        for m in VIDEO_RE.finditer(cell or ""):
            path = m.group(0).replace("\\", "/")
            if not path.endswith(".mp4"):
                continue
            # Normalise to cinema/<file>.mp4 (strip any accidental lang/fhd prefix).
            base = Path(path).name
            path = f"cinema/{base}"
            if path not in seen:
                seen.add(path)
                out.append(path)
    return out


def video_basename(logical: str) -> str:
    return Path(logical.replace("\\", "/")).name


def cinema_paths(lang: str) -> tuple[str, list[Path], Path]:
    """CDN base URL, local search roots, and site staging dir for a lang.

    The installed client's unpacked cinema tree is a per-machine location, so it
    comes from `game_cinema_dir` in the keys file (e7lib.config); unset means the
    local root is simply not searched — the CDN src is used instead."""
    cdn = (
        "https://epic-down.game.playstove.com/Live/world_kor/"
        f"webpubs/res/cinema/{lang}/fhd"
    )
    roots = [
        SITE_ASSETS / "_cinema" / lang / "fhd",
        art_db.RAW_DIR / "cinema" / lang / "fhd",
    ]
    if GAME_CINEMA_DIR is not None:
        roots.append(GAME_CINEMA_DIR / lang / "fhd")
    stage = SITE_ASSETS / "_cinema" / lang / "fhd"
    return cdn, roots, stage


def find_local_cinema(basename: str, roots: list[Path]) -> Path | None:
    for root in roots:
        p = root / basename
        if p.is_file() and p.stat().st_size > 0:
            return p
    return None


def cinema_exists_remote(basename: str, cdn_base: str) -> bool:
    """HEAD-check that a cinema mp4 is actually on the public CDN."""
    url = f"{cdn_base}/{basename}"
    try:
        req = urllib.request.Request(
            url, method="HEAD", headers={"User-Agent": "e7codex-enrich/1.0"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
        return False


def download_cinema(basename: str, dest: Path, cdn_base: str) -> bool:
    url = f"{cdn_base}/{basename}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    print(f"  downloading {basename} ...", flush=True)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "e7codex-enrich/1.0"})
        with urllib.request.urlopen(req, timeout=180) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            got = 0
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
        if total and got != total:
            tmp.unlink(missing_ok=True)
            print(f"  ! size mismatch {got} != {total}")
            return False
        tmp.replace(dest)
        mb = dest.stat().st_size / (1024 * 1024)
        print(f"  -> {dest} ({mb:.1f} MB)")
        return True
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as e:
        tmp.unlink(missing_ok=True)
        print(f"  ! download failed {basename}: {e}")
        return False


def resolve_video(logical: str, download: bool, lang: str) -> dict | None:
    """Map cinema/mov_X.mp4 to a playable src, or None when there is no such file.

    The clip is served from our own hosting: Pages (the staged copy), or R2 above
    the 25 MiB Pages cap (ops/deploy.ps1 uploads it). The game's CDN is only the
    source it is fetched from, and the src of last resort when nothing may be
    downloaded. Some movies exist in a few languages only (mov_vha6aa_1: ko and
    ja), so the others are tried when `lang` has none.
    """
    base = video_basename(logical)
    rec: dict = {"id": logical, "label": base.replace(".mp4", "")}
    langs = [lang] + [x for x in CINEMA_FALLBACK_LANGS if x != lang]
    if download and not any(find_local_cinema(base, cinema_paths(x)[1]) for x in langs):
        for x in langs:
            cdn_base, _, stage = cinema_paths(x)
            if cinema_exists_remote(base, cdn_base) and download_cinema(base, stage / base, cdn_base):
                break
    for x in langs:
        _, roots, stage = cinema_paths(x)
        local = find_local_cinema(base, roots)
        if local is None:
            continue
        staged = stage / base
        if local.resolve() != staged.resolve():
            staged.parent.mkdir(parents=True, exist_ok=True)
            if not staged.exists() or staged.stat().st_size != local.stat().st_size:
                shutil.copy2(local, staged)
        big = local.stat().st_size > PAGES_MAX_FILE
        rec["src"] = f"{R2_BASE}/cinema/{x}/fhd/{base}" if big else f"assets/_cinema/{x}/fhd/{base}"
        rec["source"] = "r2" if big else "local"
        return rec
    for x in langs:
        cdn_base = cinema_paths(x)[0]
        if cinema_exists_remote(base, cdn_base):
            return {**rec, "src": f"{cdn_base}/{base}", "source": "cdn"}
    return None


def resolve_unit(slug: str, by_id: dict, by_base: dict) -> dict | None:
    """Map a DB c-slug to a staged units.json entry (exact → peel suffixes)."""
    s = slug.lower()
    if s in by_id:
        return by_id[s]
    # Peel trailing _1 extras, then variant, retrying each step.
    candidates = [s]
    if s.endswith("_1") and len(s) > 2:
        candidates.append(s[:-2])
    for c in list(candidates):
        # c1091_s01 → try base c1091
        m = re.match(r"^(c\d{4})", c)
        if m:
            candidates.append(m.group(1))
    for c in candidates:
        if c in by_id:
            return by_id[c]
        if c in by_base:
            return by_base[c]
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true",
                    help="Print summary only; do not write updates.json")
    ap.add_argument("--no-download", action="store_true",
                    help="Do not fetch missing cinema mp4s; use CDN src only")
    ap.add_argument("--lang", default=DEFAULT_CINEMA_LANG,
                    help=f"Cinema language folder (default {DEFAULT_CINEMA_LANG})")
    args = ap.parse_args()
    lang = args.lang

    if not UPDATES_PATH.exists():
        raise SystemExit(f"missing {UPDATES_PATH} — run pipeline/build_index.py first")
    if not UNITS_PATH.exists():
        raise SystemExit(f"missing {UNITS_PATH} — run pipeline/build_index.py first")
    if not SUBSTORY_DB.exists():
        raise SystemExit(f"missing {SUBSTORY_DB}")

    updates: dict = json.loads(UPDATES_PATH.read_text(encoding="utf-8"))
    units_list: list = json.loads(UNITS_PATH.read_text(encoding="utf-8"))
    labels: dict[str, str] = {}
    if LABELS_PATH.exists():
        labels = json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    by_art, ident_to_art, unrel_art = load_artifact_indexes()
    unit_sig_arts = load_unit_signature_arts()
    print(f"  artifacts staged={len(by_art)} idents={len(ident_to_art)} "
          f"unreleased held={len(unrel_art)}  "
          f"signature owners={len(unit_sig_arts)}", flush=True)

    by_id: dict[str, dict] = {}
    by_base: dict[str, dict] = {}
    for u in units_list:
        uid = (u.get("id") or "").lower()
        if not uid:
            continue
        by_id[uid] = u
        base = (u.get("base_id") or uid).lower()
        # Prefer non-variant / primary for base fallback.
        if base not in by_base or not u.get("variant"):
            by_base[base] = u

    # Index existing updates by codename for merge.
    by_code: dict[str, tuple[str, dict]] = {}
    for label, entry in updates.items():
        code = (entry.get("codename") or "").lower()
        if code:
            by_code[code] = (label, entry)

    print("decoding substory_main.db ...", flush=True)
    keymap = art_db.load_keymap()
    rows = decode_substory_rows(keymap)
    print(f"  rows: {len(rows)}")

    print("decoding panic cast (content_panic + panic_stage) ...", flush=True)
    panic_by_code = load_panic_cast(keymap)
    print("decoding stage cast (story_action_main + story_character) ...", flush=True)
    art_slugs = load_story_character_slugs(keymap)
    action_cast = load_story_action_cast(keymap, art_slugs)
    unreleased = load_unreleased_slugs()
    print(f"  panic events: {len(panic_by_code)}  "
          f"story-action events: {len(action_cast)}  "
          f"npc->art stems: {len(art_slugs)}  "
          f"unreleased slugs held back: {len(unreleased)}")
    for pc, pr in sorted(panic_by_code.items()):
        print(f"    {pc}: featured={pr['featured']} "
              f"stage={len(pr['related'])}")

    # One best row per updates-style codename (first wins; usually one).
    db_by_code: dict[str, list[str]] = {}
    for r in rows:
        if not r:
            continue
        code = r[0].strip().lower()
        if not UPDATES_CODE_RE.match(code):
            continue
        if code not in db_by_code:
            db_by_code[code] = r

    print(f"  updates-style codenames in DB: {len(db_by_code)}")

    n_enriched = n_new = n_heroes = 0
    for code, row in sorted(db_by_code.items()):
        label = labels.get(code) or (by_code[code][0] if code in by_code else code)
        if code in by_code:
            label, entry = by_code[code]
            # Prefer DB title when available.
            if labels.get(code):
                # Relabel key if title improved (rare; keep stable if already good).
                new_label = labels[code]
                if new_label != label and new_label not in updates:
                    del updates[label]
                    label = new_label
                    updates[label] = entry
                    by_code[code] = (label, entry)
        else:
            entry = {"codename": code, "banners": [], "db_only": True}
            y = year_of(code)
            if y is not None:
                entry["year"] = y
            updates[label] = entry
            by_code[code] = (label, entry)
            n_new += 1

        entry["codename"] = code
        if "banners" not in entry:
            entry["banners"] = []
        if "year" not in entry:
            y = year_of(code)
            if y is not None:
                entry["year"] = y

        # Banner stem (client asset id — may or may not be staged).
        if len(row) > 34 and row[34]:
            stem = row[34].strip()
            if (stem.startswith("ss_") or stem.startswith("img_")) \
                    and not unrel_token_hit(stem, unreleased):
                entry["db_banner"] = stem

        raw_vids = extract_videos(row)
        inferred = False
        if not raw_vids:
            guess = infer_seasonal_cinema(code)
            if guess:
                raw_vids = [guess]
                inferred = True
        if raw_vids:
            do_dl = not args.no_download and not args.dry_run
            resolved: list[dict] = []
            for v in raw_vids:
                rec = resolve_video(v, do_dl, lang)
                if rec is not None:
                    if inferred:
                        rec["inferred"] = True
                    resolved.append(rec)
            if resolved:
                entry["videos"] = resolved
            else:
                # No playable copy anywhere: no card rather than a dead one.
                entry.pop("videos", None)

        # Drop Panic stage-cast portraits etc. from the filename-scanned art
        # list (cast already lives under related_heroes / Stage cast tab).
        if entry.get("story"):
            cleaned = filter_story_paths(entry["story"])
            if cleaned:
                entry["story"] = cleaned
            else:
                entry.pop("story", None)

        # Raw reward/emote ids can embed a held slug (ma_emo_c5190_drink_001)
        # — keep them out of public updates.json, mirroring the cast filter.
        items = [t for t in extract_items(row)
                 if not unrel_token_hit(t, unreleased)]
        if items:
            entry["items"] = items

        roles = pick_cast_roles(row)
        roles = merge_panic_cast(roles, panic_by_code.get(code))
        # New-schema events (substory_main row[2] == "substory_list_story") leave
        # the classic cast columns empty and ship no Panic tables; the stage
        # choreography of their scene ids is then the only cast the pack records.
        # Gated on the schema tag: an older event can carry a 30-character
        # group-photo action scene (vaf4aa_001_1), which is not a cast list.
        if len(row) > 2 and (row[2] or "").strip().lower() == SUBSTORY_LIST_SCHEMA:
            roles = merge_story_action_cast(roles, action_cast.get(code))
        # Promote same-year / NEW units out of stage portraits into featured
        # (e.g. c2148 + c5147 on vsu6aa), newest first.
        roles = promote_event_releases(roles, code, by_id, by_base)

        # Artifacts: substory `artifact=ef…` + signature EEs of featured cast
        # (Panic events like vsu6aa have no artifact= cols but ship Fumyr's EE).
        cast_for_sig = roles["featured"] or roles["related"]
        art_cards = materialize_artifacts(
            extract_artifact_idents(row),
            by_art,
            ident_to_art,
            unrel_art,
            extra_art_ids=signature_art_ids_for_cast(cast_for_sig, unit_sig_arts),
        )
        if art_cards:
            entry["artifacts"] = art_cards
        else:
            entry.pop("artifacts", None)

        def materialize(slugs: list[str], role: str) -> list[dict]:
            out: list[dict] = []
            for slug in slugs:
                s = slug.lower()
                # Unreleased guard — never surface held-back units in cast.
                if s in unreleased or any(
                    s == u or s.startswith(u + "_") for u in unreleased
                ):
                    continue
                u = resolve_unit(slug, by_id, by_base)
                if u and u.get("unreleased"):
                    continue
                if not u:
                    # Unknown / not staged — skip rather than dump bare ids
                    # (often an unreleased unit that isn't in the ledger yet).
                    continue
                h = {
                    "id": u["id"],
                    "base_id": u.get("base_id") or u["id"],
                    "name": u.get("name") or u.get("hero_name") or u["id"],
                    "role": role,
                }
                if u.get("pose"):
                    h["pose"] = u["pose"]
                if u.get("thumb"):
                    h["thumb"] = u["thumb"]
                # Surface skin/variant so UI can badge "skin" vs base hero.
                if u.get("variant"):
                    h["variant"] = u["variant"]
                elif "_s" in slug:
                    h["variant"] = "skin"
                out.append(h)
            return out

        featured_h = materialize(roles["featured"], "featured")
        bonus_h = materialize(roles["bonus"], "bonus")
        related_h = materialize(roles["related"], "related")

        heroes = featured_h + bonus_h + related_h
        if featured_h:
            entry["heroes"] = featured_h
            entry["featured"] = featured_h[0]["id"]
        elif related_h:
            # Panic / minigame: stage portraits only (no classic featured cols).
            entry["heroes"] = related_h
            entry["featured"] = related_h[0]["id"]
        else:
            entry.pop("heroes", None)
            entry.pop("featured", None)

        if bonus_h:
            entry["bonus_heroes"] = bonus_h
        else:
            entry.pop("bonus_heroes", None)

        # When featured is empty but related is stage cast, keep role labels.
        if related_h and featured_h:
            # Stage cast alongside true featured — expose as bonus-like strip?
            # Prefer a dedicated related strip only if we already used heroes
            # for featured; append stage cast under bonus_heroes would mislabel.
            # Store as separate key for UI when both exist.
            entry["related_heroes"] = related_h
        else:
            entry.pop("related_heroes", None)

        if heroes:
            n_heroes += 1

        has_files = bool(entry.get("banners") or entry.get("story"))
        entry["db_only"] = not has_files
        n_enriched += 1

    # Drop entries that still have nothing useful (no art, no heroes, no video).
    pruned = 0
    for label in list(updates.keys()):
        e = updates[label]
        if e.get("banners") or e.get("story") or e.get("heroes") or e.get("videos"):
            continue
        # Keep if it was pure file art before (shouldn't hit).
        del updates[label]
        pruned += 1

    with_cast = sum(1 for e in updates.values() if e.get("heroes"))
    with_arti = sum(1 for e in updates.values() if e.get("artifacts"))
    db_only = sum(1 for e in updates.values() if e.get("db_only"))
    with_vid = sum(1 for e in updates.values() if e.get("videos"))
    n_local = sum(
        1 for e in updates.values()
        for v in (e.get("videos") or [])
        if isinstance(v, dict) and v.get("source") == "local"
    )
    n_cdn = sum(
        1 for e in updates.values()
        for v in (e.get("videos") or [])
        if isinstance(v, dict) and v.get("source") == "cdn"
    )
    print(f"\nenriched: {n_enriched}  new from DB: {n_new}  with cast: {with_cast}  "
          f"with artifacts: {with_arti}  db_only (no file art): {db_only}  "
          f"pruned empty: {pruned}")
    print(f"total updates entries: {len(updates)}")
    print(f"videos: {with_vid} events  clips local={n_local} cdn={n_cdn}  "
          f"lang={lang}")

    # Spot checks.
    for code in ("vsu1aa", "vva4aa", "vch0aa", "vfa2aa", "vsu5aa", "vsu6aa", "vfm3aa"):
        pair = by_code.get(code)
        if not pair:
            print(f"  {code}: <missing>")
            continue
        label, e = pair
        n = len(e.get("heroes") or [])
        nb = len(e.get("bonus_heroes") or [])
        ns = len(e.get("story") or [])
        names = ", ".join(h["name"] for h in (e.get("heroes") or [])[:5])
        bnames = ", ".join(h["name"] for h in (e.get("bonus_heroes") or [])[:4])
        vids = e.get("videos") or []
        vsum = ", ".join(
            (v.get("label") if isinstance(v, dict) else str(v))
            + (f"[{v.get('source')}]" if isinstance(v, dict) else "")
            + ("~" if isinstance(v, dict) and v.get("inferred") else "")
            for v in vids
        ) or "-"
        arts = ", ".join(a["name"] for a in (e.get("artifacts") or [])[:4]) or "-"
        print(f"  {code}: banners={len(e.get('banners') or [])} story={ns} "
              f"featured={n} [{names}] bonus={nb} [{bnames}] "
              f"artifacts=[{arts}] videos={vsum} db_only={e.get('db_only')}")
    for code in ("vrimaa", "vsu6aa"):
        pair = by_code.get(code)
        if pair:
            label, e = pair
            print(f"  {code}: featured={[h['name'] for h in e.get('heroes') or []]} "
                  f"bonus={[h['name'] for h in e.get('bonus_heroes') or []]} "
                  f"related={[h['name'] for h in e.get('related_heroes') or []]}")

    # Grow our own owner map from this run's substory (class 1:1). Safe no-op
    # when artifact_owners.json already has the pair (CeciliaBot bootstrap).
    n_learned = auto_learn_owners_from_substory(
        db_by_code, by_id, by_base, by_art, ident_to_art, dry_run=args.dry_run
    )
    if n_learned:
        print(f"  auto-learned {n_learned} artifact owner pair(s) → {OWNERS_PATH.name}")

    if args.dry_run:
        print("\n(dry-run — not written)")
        return 0

    UPDATES_PATH.write_text(
        json.dumps(updates, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(f"\nwrote {UPDATES_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
