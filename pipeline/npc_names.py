"""Build data_external/npc_names_from_db.json — the names of NPC / monster portraits.

The player tables (pipeline/names.py) only know playable heroes. Everyone else is
named by the story: db/story_character.db has one row per speaker,

  [0] Korean display name   [2] text key (sn_* / chrn_*)   [3] <art code>_fu.png

so the art code (npc1026) leads to its text key (sn_biblica) and to its name in
every language. A code without a row falls back to its own chrn_<code> text.

One portrait can play several roles (npc1343 is a "Hotheaded Fighter" here and a
"Dazed Thug" there). The name shown is the one that speaks most lines in the story
scripts, ties going to the first row of the table; the others are kept as `aka` so
that the hub search finds them.

Output: { "npc1018": {"name": "...", "key": "sn_...", "aka": ["...", ...]}, ... }
Player codes (c####) are left out: their names belong to names_from_db.json. A text
that is a placeholder or was never translated names nobody, and neither does the name
key of a held hero (unreleased_units.json, written by pipeline/names.py just before).
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]   # repo root: makes e7lib importable
for _p in (str(_REPO), str(Path(__file__).parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

HELD = _REPO / "data_external" / "unreleased_units.json"
OUT = _REPO / "data_external" / "npc_names_from_db.json"
CODE_RE = re.compile(r"^(npc|m|s)\d+(_\d+)?$")
PLACEHOLDERS = {"unknown hero"}
_ART_SUFFIX = re.compile(r"(_fu|_su|_s|_l)?\.(png|webp|jpg)$", re.I)
_HANGUL = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")


def clean(text: str | None) -> str:
    """Display form of an English name, "" when it names nobody."""
    s = re.sub(r"\{\d+\}", "", text or "")
    s = re.sub(r"(?:\\n|\s)+", " ", s).strip()
    if not re.search(r"\w", s) or _HANGUL.search(s) or s.lower() in PLACEHOLDERS:
        return ""
    return s


def pick_names(rows: list, text: dict, lines: dict, held=frozenset()) -> dict[str, dict]:
    """story_character rows + English texts + {Korean name: spoken lines} -> records."""
    def is_held(key: str) -> bool:
        m = re.match(r"chrn_([a-z]+\d+)", key or "")
        return bool(m) and (m.group(1) in held or key[5:] in held)

    roles: dict[str, dict[str, list]] = collections.defaultdict(dict)
    for r in rows:
        if len(r) < 4:
            continue
        code = _ART_SUFFIX.sub("", (r[3] or "").strip()).lower()
        name = clean(text.get(r[2]))
        if not name or not CODE_RE.match(code) or code in held or is_held(r[2]):
            continue
        role = roles[code].setdefault(name, [0, r[2]])     # insertion order = table order
        role[0] += lines.get(r[0], 0)
    out = {}
    for code, names in roles.items():
        best = max(names, key=lambda n: names[n][0])       # first one on a tie
        out[code] = {"name": best, "key": names[best][1]}
        aka = sorted(n for n in names if n != best)
        if aka:
            out[code]["aka"] = aka
    for key, value in text.items():
        code = key[5:] if key.startswith("chrn_") else ""
        if CODE_RE.match(code) and code not in out and code not in held and clean(value):
            out[code] = {"name": clean(value), "key": key}
    return out


def spoken_lines(files, read_rows) -> collections.Counter:
    """Korean speaker name -> number of dialogue beats, over the story scripts."""
    n = collections.Counter()
    for f in files:
        for r in read_rows(f):
            try:
                beats = json.loads(r[2])
            except (IndexError, ValueError):
                continue
            for b in beats if isinstance(beats, list) else []:
                talker = (b.get("talker") or "").strip()
                if talker and talker.upper() not in ("CHAPTER", "LOCATION"):
                    n[(b.get("name") or "").strip() or talker] += 1
    return n


def main() -> None:
    from e7lib import dbcrypto
    from e7lib.config import RAW_DIR
    from wallpaper_chars import MAIN_FILES, SUB_FILES, safe_rows
    held = set(json.loads(HELD.read_text(encoding="utf-8"))["slugs"])
    km = dbcrypto.load_keymap()
    text = dbcrypto.decode_text(km, RAW_DIR / "text" / "en" / "text.db")
    rows = safe_rows("story_character.db", km)
    if not rows:
        raise SystemExit("story_character.db gave no row: keeping the previous npc names")
    lines = spoken_lines(MAIN_FILES + SUB_FILES, lambda f: safe_rows(f, km))
    out = pick_names(rows, text, lines, held)
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")
    print(f"wrote {OUT}\n  {len(out)} portraits named, {sum('aka' in v for v in out.values())} with"
          f" several roles ({sum(lines.values())} spoken lines read)")


if __name__ == "__main__":
    main()
