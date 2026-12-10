"""Build data_external/names_from_db.json — self-sufficient hero names + metadata.

Pulls display name + rarity + attribute + role straight from the game's own
encrypted tables, replacing the community-JSON dependency for that data
(see docs/TASKS.md #42 / #45). Joins two decrypted tables:

  text/en/text.db            -> {export_id: text}   (chrn_* -> "Ras", ...)
  db/character_player.db     -> per c-slug row; cols (fixed 98-wide schema):
                                  [0]  id (c-slug, incl. costume slugs)
                                  [3]  name key  (chrn_<base>)
                                  [4]  rarity    ("3".."6")
                                  [7]  attribute (fire/ice/wind/light/dark/aether)
                                  [8]  role/class (warrior/knight/ranger/mage/
                                                   manauser/assassin/material)
                                  [9]  row kind ("character" for a playable hero)
                                  [20] combat model name (output/model/<name>.scsp)
                                  [21] second (transform/domain-form) combat model

Output (data_external/names_from_db.json), keyed by c-slug:
  { "c1001": {"name":"Ras","rarity":3,"attribute":"fire","role":"knight"}, ... }

Also emits data_external/model_map_from_db.json — { c-slug: model_name } from
col[20]. This is the AUTHORITATIVE c-slug -> combat-rig-filename map (handles
romanizations, ML/seasonal forms, and internal codenames that the ceciliabot
kebab can't), consumed by prepare_combat_assets.py to map output/model/*.scsp
rigs to their unit without hand-maintained alias/override tables. Unreleased
slugs are excluded here too (never stage an unannounced unit's rig).

col[21] (the second / transform model, e.g. c2188 'psyche_t', c2181 'notos_t') is
NOT used here: nothing in the pipeline reads it. A unit whose combat is more than
one rig is hand-listed in prepare_combat_assets.DUAL_COMBAT, which stages the
extra stems side-by-side under the same c-slug (rig switcher in the viewer).
Nameless rows therefore feed exactly the same col[20] path as every other row.

NAMELESS ROWS (pack-28-r4292): this pack's text.db carries no chrn_ key for some
player-DB rows (c2188 Psyche, c1189 Nil). "No name" used to `continue` BEFORE the
hold check, so such a row got no model_map and — the real risk — no entry in
unreleased_units.json, leaving its already-shipped art publishable (fail open).
A nameless row is now: model_map from col[20] always; a normal names_from_db
record when MANUAL_NAMES names it; otherwise HELD if it is a playable hero
(r[9]=='character', c#### slug), except for NAMELESS_PUBLIC (legacy rigs that are
already public under another slug).

The attribute + role vocabulary is identical to HeroDatabase.json (the frontend
aliases manauser->soul-weaver / assassin->thief at render time), so the output
is a drop-in metadata source. Skin DISPLAY names (sn_* keys, e.g. "Arbiter
Vildred") are NOT in character_player.db — costume rows reuse the base hero's
chrn_ key — so HeroSkins.json stays the source for those. The ceciliabot kebab
(URL slug) likewise isn't in the game data and still comes from HeroDatabase.

UNRELEASED GUARD: the game ships placeholder rows for unannounced units whose
name key resolves to the literal "Unknown Hero" (~168 reserved future slots).
Those names are NOT written to names_from_db.json — both to avoid clobbering a
real community name (e.g. c6023 leaked as "Acolyte of the End Kayron") and
because the label is the game's own authoritative "not yet announced" signal.
Their c-slugs are emitted to data_external/unreleased_units.json instead; the
build + deploy pipeline uses that list to keep them off the **public** site
(no units.json / R2 / Pages). Local builds still materialize full character
pages into units_unreleased.json for localhost / tunnel preview.

MANUAL_UNRELEASED (roster.json, status `held`) covers announced-but-not-yet-
released heroes (real name already in the DB, so the Unknown-Hero signal misses
them). They stay ON the hold list but KEEP their name/rarity/model_map so local
pages are complete — only publish is blocked. DELETE the manual entry once the
unit launches.

Cipher reference: GAMEBIN_CRACK_FINDINGS.md + memory reference-e7-text-db-format.
The cocos-XXTEA + outer-XOR + CDBM primitives live in e7lib.dbcrypto (they used
to be copied into this file and three other builders) and are re-exported below,
so `import build_names; build_names.cdbm_rows(...)` still works. Keys and dump
path are local-only via private/keys/voice_keys.json (gitignored).
"""
import json, re, sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]   # repo root: makes e7lib importable
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

import e7lib.config as config  # noqa: E402
from e7lib import dbcrypto  # noqa: E402
from e7lib.dbcrypto import (  # noqa: E402  re-exported for existing importers
    M, DELTA, xxtea_dec, load_keymap, decrypt_value, walk_cdbm,
    outer_decrypt_textdb, outer_decrypt_db, cdbm_rows, decode_db_rows)

# A build step, not a library: without local keys nothing can be decoded, so say
# so at import time.
_CFG = config.require_keys('copy from build_voices.py setup '
                           '(dump_dir, outer_key_file, default_xxtea_key)')
sys.path.insert(0, str(Path(__file__).parent))
from e7lib.config import RAW_DIR  # noqa: E402  central data-dir config
from indexing.tables import MANUAL_NAMES  # noqa: E402  announced-but-unnamed units
from roster import load_roster  # noqa: E402  the single private roster
OUT_DB = RAW_DIR / 'db'
TEXT_DB = RAW_DIR / 'text' / 'en' / 'text.db'
DATA_EXTERNAL = Path(__file__).resolve().parents[1] / 'data_external'
_R = load_roster()

ELEMENTS = {'fire', 'ice', 'wind', 'light', 'dark', 'aether'}
ROLES = {'warrior', 'knight', 'ranger', 'mage', 'manauser', 'assassin'}
UNRELEASED_NAME = 'Unknown Hero'   # game's placeholder for unannounced units
PLAYABLE_SLUG_RE = re.compile(r'^c\d{4}$')
# Nameless-but-public rows / announced-'Unknown Hero' exceptions / held base slugs:
# edit data_external/roster.json, see docs/reference/roster.md (pipeline/roster.py).
NAMELESS_PUBLIC = _R.nameless_public()
ANNOUNCED_UNKNOWN = _R.announced_unknown()
MANUAL_UNRELEASED = _R.manual_unreleased()

# ---- shared primitives (e7lib.dbcrypto), kept reachable under this module ----
def decode_text(keymap):
    """text.db -> {export_id: text}, from this module's TEXT_DB.

    Kept as a wrapper rather than a bare re-export so callers can retarget the
    table by assigning TEXT_DB (the pattern build_story uses on build_voices)."""
    return dbcrypto.decode_text(keymap, TEXT_DB)

# The playable roster is split across THREE tables, all sharing the same
# positional schema ([0]=c-slug, [3]=chrn_ name key, [4]=rarity, [7]=attribute,
# [8]=role, [20]=combat-rig name). `character_player.db` is the modern roster;
# `grade2` carries awakened/promoted forms; `grade3` carries the OLD 3★/4★ units
# (Kluri, Adlay, the elemental Adins, …) that aren't in the base table — they map
# to their (often generic class/element) battle rig via col[20]. Reading only the
# base table left ~86 old units unmapped. Base is listed FIRST so it wins on any
# duplicate c-slug (modern data is the most authoritative).
PLAYER_DBS = (
    'character_player.db',
    'character_player_grade2.db',
    'character_player_grade3.db',
)

def _decode_one_player_db(keymap, dbname):
    # empty columns are kept: the player schema is fixed-width and positional
    return decode_db_rows(OUT_DB / dbname, keymap)

def decode_player_rows(keymap):
    """Rows from all three player tables, base first. A c-slug seen in an earlier
    table is not overwritten by a later one (base wins)."""
    rows, seen = [], set()
    for dbname in PLAYER_DBS:
        try:
            db_rows = _decode_one_player_db(keymap, dbname)
        except FileNotFoundError:
            print('  (skip missing %s)' % dbname); continue
        kept = 0
        for r in db_rows:
            if not r or not r[0] or r[0] in seen:
                continue
            seen.add(r[0]); rows.append(r); kept += 1
        print('  %s rows: %d (%d new)' % (dbname, len(db_rows), kept))
    return rows


def _record(name, row):
    """names_from_db record: the given display name + the DB's own metadata."""
    rec = {'name': name}
    if len(row) > 8:
        if row[4].isdigit():
            rec['rarity'] = int(row[4])
        if row[7] in ELEMENTS:
            rec['attribute'] = row[7]
        if row[8] in ROLES:
            rec['role'] = row[8]
    return rec


def decide_row(row, name, manual_names=None, nameless_public=None):
    """What ONE character_player*.db row contributes to the three outputs.

    `name` is the display name resolved from text.db for row[3], or None when
    this pack's text.db has no key for it (pack-28-r4292 ships c2188 / c1189
    that way). Pure: no keys, no disk, so it is testable on its own.

    Returns {'record': dict|None, 'model': str|None, 'hold': bool}:
      record  names_from_db entry (name + DB rarity/attribute/role)
      model   model_map stem = row[20] (the combat rig), when the row has one
      hold    True = append the c-slug to unreleased_units.json (DMCA hold)

    Rules, in order:
      'Unknown Hero' text  hold, no record, NO model (never stage an
                           unannounced unit's rig).
      real name            record + model.
      no name at all       model always (so the combat viewer can still map
                           c2188->psyche); a record when MANUAL_NAMES names it
                           (announced, art ahead of the DB text); else HELD if
                           it is a playable hero (r[9]=='character', c#### slug)
                           and not in NAMELESS_PUBLIC — fail closed.
    """
    if manual_names is None:
        manual_names = MANUAL_NAMES
    if nameless_public is None:
        nameless_public = NAMELESS_PUBLIC
    cslug = row[0] if row else ''
    if name == UNRELEASED_NAME:
        return {'record': None, 'model': None,
                'hold': cslug not in ANNOUNCED_UNKNOWN}
    model = row[20] if len(row) > 20 and row[20] else None
    if name:
        return {'record': _record(name, row), 'model': model, 'hold': False}
    if cslug in nameless_public:
        # Already public under another slug (c1084 = Eligos' lobby rig): no
        # record, no hold, and no combat mapping (col[20] points at an unrelated
        # rig, e.g. c1084 -> 'ras').
        return {'record': None, 'model': None, 'hold': False}
    manual = manual_names.get(cslug)
    if manual:
        return {'record': _record(manual['name'], row), 'model': model, 'hold': False}
    playable = len(row) > 9 and row[9] == 'character' and PLAYABLE_SLUG_RE.match(cslug or '')
    return {'record': None, 'model': model, 'hold': bool(playable)}


def main():
    keymap = load_keymap()
    print('decoding text.db ...'); sys.stdout.flush()
    text = decode_text(keymap)
    print('  text.db entries:', len(text))

    print('decoding player tables (base + grade2 + grade3) ...'); sys.stdout.flush()
    rows = decode_player_rows(keymap)
    print('  total player rows (deduped, base wins):', len(rows))

    out = {}
    model_map = {}
    unreleased = []
    nameless_held = []
    for r in rows:
        if len(r) < 9:
            continue
        cslug = r[0]
        name = text.get(r[3])
        d = decide_row(r, name)
        if d['model']:
            model_map[cslug] = d['model']
        if d['record']:
            out[cslug] = d['record']
        if d['hold']:
            unreleased.append(cslug)
            if not name:
                nameless_held.append(cslug)

    # Fold in the manual override list (announced-but-unreleased units the auto
    # 'Unknown Hero' signal misses). KEEP name + model_map so local unreleased
    # pages build fully (pose/name/rarity/combat map); publish still holds them
    # via unreleased_units.json + ops/deploy.ps1 (never units.json / R2 / Pages).
    n_manual = 0
    for s in MANUAL_UNRELEASED:
        if s not in unreleased:
            unreleased.append(s)
            n_manual += 1

    DATA_EXTERNAL.mkdir(parents=True, exist_ok=True)
    out_path = DATA_EXTERNAL / 'names_from_db.json'
    json.dump(out, open(out_path, 'w', encoding='utf-8'), ensure_ascii=False,
              indent=0, sort_keys=True)
    unreleased.sort()
    unrel_path = DATA_EXTERNAL / 'unreleased_units.json'
    json.dump({'signal': "character_player.db name == '%s' / nameless playable hero"
                         " + MANUAL_UNRELEASED" % UNRELEASED_NAME,
               'manual': sorted(MANUAL_UNRELEASED),
               'slugs': unreleased},
              open(unrel_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=0)
    model_path = DATA_EXTERNAL / 'model_map_from_db.json'
    json.dump(model_map, open(model_path, 'w', encoding='utf-8'),
              ensure_ascii=False, indent=0, sort_keys=True)
    full = sum(1 for v in out.values()
               if {'rarity', 'attribute', 'role'} <= set(v))
    print('\nwrote %s' % out_path)
    print('  entries: %d  (with full name+rarity+attribute+role: %d)' % (len(out), full))
    print('wrote %s' % unrel_path)
    print('  unreleased slugs: %d  (Unknown Hero auto: %d, nameless auto-hold: %d,'
          ' manual override: %d)'
          % (len(unreleased), len(unreleased) - n_manual - len(nameless_held),
             len(nameless_held), n_manual))
    if nameless_held:
        print('  nameless rows auto-held: %d  %s'
              % (len(nameless_held), ', '.join(sorted(nameless_held))))
    print('wrote %s' % model_path)
    print('  c-slug -> combat model entries: %d' % len(model_map))
    for k in ('c1001', 'c1067_s01', 'c1112', 'c1137'):
        print('  %s -> %r' % (k, out.get(k)))

if __name__ == '__main__':
    main()
