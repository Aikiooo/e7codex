"""Link each wallpaper to the characters that appear with it (game data only).

Output (identical copies):
  data_external/wallpaper_chars.json
  site/data/wallpaper_chars.json
    {"version":1, "built":"<ISO date>",
     "links": {"<wallpaper stem>": [{"id":"<unit base_id>", "src":"...", "n":N}]}}

No image matching, no guessing: every link is a row/beat of the game's own
decoded tables in which a background name and a character co-occur.

Sources (src tag):
  story     story_main_script_1*.db  beats: per scene background (current `bg`,
            fade plates black/white ignored; chapter-wide carry-over like
            build_story), count each distinct speaker (`name`/`talker`) and each
            on-screen slot (`left`/`right`/`mid`) per beat.
  substory  story_sub_script_1_*.db / story_etc_script_1.db /
            story_special_script_1_*.db (same beat shape; bg does NOT carry
            across rows) + substory_burning_story.db (col6 bg, col8 character)
            + substory_dlc_story.db (col13 bg, col6 character).
  gacha     gacha_ui.db           col12 background; characters = cols 4/20/22.
  intro     char_intro_gacha.db   col6 stage_bg, col2 char_id;
            char_intro.db         col5 bg, id `intro_<char>`.
  devotion  content_burning_single.db  col4 devotionshop_bg, col5 hero.
  event     site/data/updates.json  cast of an event whose codename is a token
            of the wallpaper stem — any category: the codename in the stem is
            the game's own identity for the art, while the category is only the
            img_output folder it was staged from (an event's story CGs land in
            `story`, not `event`).

Korean name -> character code: story_character.db (KR name -> portrait stem),
falling back to character_player{,_grade2,_grade3}.db name key joined through
the KOREAN text.db. Nothing hand-maintained; unmappable names are counted.

Run: python pipeline/wallpaper_chars.py
"""
from __future__ import annotations

import collections
import datetime
import json
import re
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]   # repo root: makes e7lib importable
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(Path(__file__).parent))

import voices as bv                # unreleased guard + row reader, no main() side effects
from e7lib import dbcrypto        # cipher primitives (ex-build_names)
from e7lib.config import RAW_DIR

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

REPO = Path(__file__).resolve().parents[1]
SITE_DATA = REPO / "site" / "data"
DATA_EXT = REPO / "data_external"

MAIN_FILES = ["story_main_script_1.db"] + [f"story_main_script_1_{i}.db" for i in range(5)]
SUB_FILES = (["story_sub_script_1.db"] + [f"story_sub_script_1_{i}.db" for i in range(1, 8)]
             + ["story_etc_script_1.db", "story_special_script_1_1.db"])
FADE_BGS = {"black", "white"}
MAX_PER_STEM = 12          # frontend sanity cap (generic scene plates match many)
SRC_PRIO = ["manual", "gacha", "intro", "devotion", "event", "episode", "story", "substory"]
CODE_RE = re.compile(r"^(c\d+|npc\d+)", re.I)


def norm(s: str) -> str:
    """basename without extension, lowercase (strips story/bg/ prefix, .png/.webp)."""
    s = (s or "").strip().lower().replace("\\", "/").split("/")[-1]
    return re.sub(r"\.(png|webp|jpg|jpeg)$", "", s)


def natkey(s):
    return [int(t) if t.isdigit() else t for t in re.findall(r"\d+|\D+", s)]


def chapter_key(rid: str):
    """Main-story chapter bucket (mirrors build_story.classify) or None."""
    m = re.match(r"^EP(\d+)_CH0*(\d+)", rid, re.I)
    if m:
        return f"ep{m.group(1)}-{int(m.group(2))}"
    m = re.match(r"^CH0*(\d+)", rid, re.I)
    if m:
        return f"ch-{int(m.group(1))}"
    return None


def safe_rows(fname, km):
    try:
        return bv.decode_db_rows(fname, km)
    except BaseException as e:           # missing file / stub db without PLPcK
        print(f"  skip {fname}: {e}")
        return []


def decode_ko_text():
    """Korean text.db, for name->unit matching."""
    return dbcrypto.decode_text(bv.load_keymap(), RAW_DIR / "text" / "ko" / "text.db")


def main():
    km = bv.load_keymap()
    units = json.loads((SITE_DATA / "units.json").read_text(encoding="utf-8"))
    walls = json.loads((SITE_DATA / "wallpapers.json").read_text(encoding="utf-8"))
    stems = {w["stem"].lower(): w for w in walls}
    unrel = bv.load_unreleased()
    unrel_tokens = set()
    for u in unrel:
        unrel_tokens.add(u.lower())
        unrel_tokens.add(u.lower().split("_")[0])

    # ---- unit resolution ------------------------------------------------
    id_to_base = {}
    bases = set()
    for u in units:
        b = u.get("base_id") or u["id"]
        id_to_base[u["id"].lower()] = b
        bases.add(b)
    base_lc = {b.lower(): b for b in bases}

    def resolve(code):
        """Raw code (c1019, c1019_s01, npc1245, ...) -> unit base_id or None."""
        c = (code or "").strip().lower()
        if not CODE_RE.match(c):
            return None
        while c:
            if c in id_to_base:
                return id_to_base[c]
            if c in base_lc:
                return base_lc[c]
            if "_" not in c:
                return None
            c = c.rsplit("_", 1)[0]
        return None

    def held(unit_id):
        return bv.is_unreleased(unit_id, unrel) or any(
            bv.is_unreleased(unit_id.split("_")[0], unrel) for _ in (0,))

    # ---- KR name -> unit id ---------------------------------------------
    name_cands = collections.defaultdict(list)   # kr -> [raw code]
    for r in safe_rows("story_character.db", km):
        if len(r) < 4 or not r[0]:
            continue
        # [id = KR name, export_id, name = chrn_<art stem>, image = <code>]
        code = re.sub(r"(_fu|_su|_s)?\.(png|webp|jpg)$", "", r[3] or "", flags=re.I)
        if code:
            name_cands[r[0]].append(code)
        # A hero reused as a scene NPC keeps the hero's art stem in its name key
        # (npc1489 -> chrn_c5002). Both candidates go in; the scorer below
        # prefers the shorter stem, so the hero page wins over the npc rig.
        art = (r[2] or "").strip().lower()
        if art.startswith("chrn_"):
            art = re.sub(r"(_fu|_su|_s)?\.(png|webp|jpg)$", "", art[5:], flags=re.I)
            if art and CODE_RE.match(art) and art != code.lower():
                name_cands[r[0]].append(art)
    n_sc = len(name_cands)
    ko = decode_ko_text()
    for f in ("character_player.db", "character_player_grade2.db", "character_player_grade3.db"):
        for r in safe_rows(f, km):
            if len(r) > 3 and r[0] and r[3] in ko:
                name_cands[ko[r[3]]].append(r[0])
    print(f"  KR names: {n_sc} from story_character, {len(name_cands)} with character_player fallback")

    kr_map = {}
    kr_nopage = set()      # name maps to a game code that has no unit page
    for kr, raws in name_cands.items():
        scored = collections.Counter()
        best_raw = {}
        for raw in raws:
            uid = resolve(raw)
            if not uid or held(uid):
                continue
            scored[uid] += 1
            if uid not in best_raw or len(raw) < len(best_raw[uid]):
                best_raw[uid] = raw
        if not scored and any(CODE_RE.match(r_) for r_ in raws):
            kr_nopage.add(kr)
        if scored:
            # prefer the base form (shortest raw stem), then frequency, then id
            kr_map[kr] = sorted(scored, key=lambda u: (len(best_raw[u]), -scored[u], u))[0]

    # evidence[stem][uid][src] = n
    ev = collections.defaultdict(lambda: collections.defaultdict(collections.Counter))
    unmapped = collections.Counter()
    stats = collections.Counter()

    def add(stem, uid, src, n=1):
        if stem in stems and uid:
            ev[stem][uid][src] += n

    def add_code(stem, code, src):
        if stem not in stems:
            return
        uid = resolve(code)
        if not uid or held(uid):
            stats["code_unmapped_" + src] += 1
            return
        add(stem, uid, src)

    # ---- story / substory scripts ----------------------------------------
    def kr_to_uid(name):
        name = (name or "").strip()
        if not name:
            return None
        if name in kr_map:
            return kr_map[name]
        if "," in name:                       # multi-name slot
            parts = [kr_map.get(p.strip()) for p in name.split(",")]
            return parts  # list
        return None

    row_chars = {}                    # script row id (lower) -> Counter(uid)

    def scan_script(files, src, carry_by_chapter):
        n_beats = 0
        for f in files:
            rows = safe_rows(f, km)
            print(f"  {f}: {len(rows)} rows")
            items = []
            for r in rows:
                if len(r) < 3 or not r[0]:
                    continue
                try:
                    beats = json.loads(r[2])
                except Exception:
                    continue
                if isinstance(beats, list):
                    items.append((r[0], beats))
            items.sort(key=lambda t: natkey(t[0]))
            cur = {}                      # chapter bucket -> current bg
            for rid, beats in items:
                key = chapter_key(rid) if carry_by_chapter else None
                rc = row_chars.setdefault(rid.lower(), collections.Counter())
                bg = cur.get(key) if key else None
                for b in beats:
                    n_beats += 1
                    raw = (b.get("bg") or "").split(",")[0].strip()
                    if raw:
                        s = norm(raw)
                        if s and s not in FADE_BGS:
                            bg = s
                    names = []
                    tk = (b.get("talker") or "").strip()
                    if tk.upper() not in ("CHAPTER", "LOCATION", ""):
                        names.append((b.get("name") or "").strip() or tk)
                    for slot in ("left", "right", "mid"):
                        v = (b.get(slot) or "").strip()
                        if v:
                            names.append(v)
                    seen = set()
                    for nm in names:
                        res = kr_to_uid(nm)
                        if isinstance(res, list):
                            cand = res
                        else:
                            cand = [res] if res else []
                        if not cand or not any(cand):
                            if bg:
                                unmapped[nm] += 1
                            continue
                        for uid in cand:
                            if uid and uid not in seen:
                                seen.add(uid)
                                rc[uid] += 1
                                if bg:
                                    add(bg, uid, src)
                if key:
                    cur[key] = bg
        return n_beats

    nb_main = scan_script(MAIN_FILES, "story", True)
    nb_sub = scan_script(SUB_FILES, "substory", False)
    print(f"  beats scanned: main {nb_main}, sub {nb_sub}")

    # ---- episode illustrations: dic_data_story quest -> story ids ----------
    # stem rule (verified below): illustration of quest <q> (col7) = img_<q>
    ep_stems = [t for t, w in stems.items() if w["category"] == "episode"]
    quest_ids = {}
    for r in safe_rows("dic_data_story.db", km):
        if len(r) > 11 and r[7] and r[11]:
            quest_ids.setdefault(r[7].lower(), []).extend(
                x.strip().lower() for x in r[11].split(",") if x.strip())
    no_quest, no_script = [], []
    for t in sorted(t for t in ep_stems if t.startswith("img_ep")):
        q = t[len("img_"):]
        if q not in quest_ids:
            no_quest.append(t)
            continue
        got = False
        for sid in quest_ids[q]:
            for uid, n in row_chars.get(sid, {}).items():
                add(t, uid, "episode", n)
                got = True
        if not got:
            no_script.append(t)
    print(f"  episode illustrations: {len(ep_stems)} stems; no quest row: {no_quest}; "
          f"quest found but no mappable speakers: {no_script}")

    # ---- substory_burning_story / substory_dlc_story ---------------------
    for r in safe_rows("substory_burning_story.db", km):
        if len(r) > 8 and r[6]:
            add_code(norm(r[6]), r[8], "substory")
    for r in safe_rows("substory_dlc_story.db", km):
        if len(r) > 13 and r[13]:
            add_code(norm(r[13]), r[6], "substory")

    # ---- gacha_ui --------------------------------------------------------
    for r in safe_rows("gacha_ui.db", km):
        if len(r) > 12 and r[12]:
            for i in (4, 20, 22):
                if len(r) > i and CODE_RE.match(r[i] or ""):
                    add_code(norm(r[12]), r[i], "gacha")

    # ---- intro -----------------------------------------------------------
    for r in safe_rows("char_intro_gacha.db", km):
        if len(r) > 6 and r[6]:
            add_code(norm(r[6]), r[2], "intro")
    for r in safe_rows("char_intro.db", km):
        if len(r) > 5 and r[5] and r[0].startswith("intro_"):
            add_code(norm(r[5]), r[0][len("intro_"):], "intro")

    # ---- devotion --------------------------------------------------------
    for r in safe_rows("content_burning_single.db", km):
        if len(r) > 5 and r[4]:
            add_code(norm(r[4]), r[5], "devotion")

    # ---- event splashes via updates.json codename token -------------------
    upd = json.loads((SITE_DATA / "updates.json").read_text(encoding="utf-8"))
    for _title, e in upd.items():
        cn = (e.get("codename") or "").lower()
        if not cn:
            continue
        # The event's stars — `heroes` is featured when the DB lists them, else
        # the stage cast (enrich_updates writes it that way). `bonus_heroes` /
        # `related_heroes` are deliberately left out: a Panic event's related
        # list is a photo-target roster, not who is DRAWN in the art.
        cast = [h for h in (e.get("heroes") or [])
                if h.get("role") in ("featured", "bonus", "related")]
        for stem, w in stems.items():
            if cn not in set(re.split(r"[^a-z0-9]+", stem)):
                continue
            for h in cast:
                uid = resolve(h.get("base_id") or h.get("id"))
                if uid and not held(uid):
                    add(stem, uid, "event")

    # ---- curated additions (data_external/wallpaper_chars_manual.json) ----------------------
    # The game data records who ACTS in the scenes around an illustration, not who is DRAWN in
    # it (e.g. img_ep4_3_3 shows Arunka, who is only mentioned in quest ep4_3_3's dialogue).
    # Human-checked additions live in this file: {"<stem>": ["<unit id>", ...]} -> src "manual".
    manual_p = DATA_EXT / "wallpaper_chars_manual.json"
    if manual_p.exists():
        manual = json.loads(manual_p.read_text(encoding="utf-8"))
        for stem, ids in manual.items():
            if stem.startswith("_") or stem not in stems:
                continue
            for raw in ids:
                uid = resolve(raw)
                if uid and not held(uid):
                    ev[stem][uid]["manual"] += 1_000_000   # curated: always listed first

    # ---- assemble ---------------------------------------------------------
    links = {}
    for stem in sorted(ev):
        if set(re.split(r"[^a-z0-9]+", stem)) & unrel_tokens:
            continue
        rows = []
        for uid, srcs in ev[stem].items():
            if held(uid):
                continue
            total = sum(srcs.values())
            src = sorted(srcs, key=lambda s: (-srcs[s], SRC_PRIO.index(s)))[0]
            rows.append({"id": uid, "src": src, "n": total})
        rows.sort(key=lambda r: (-r["n"], r["id"]))
        if rows:
            links[stem] = rows[:MAX_PER_STEM]

    out = {"version": 1, "built": datetime.date.today().isoformat(), "links": links}
    txt = json.dumps(out, ensure_ascii=False, indent=1, sort_keys=False)
    for p in (DATA_EXT / "wallpaper_chars.json", SITE_DATA / "wallpaper_chars.json"):
        p.write_text(txt, encoding="utf-8")
    print(f"\nwrote {len(links)} stems -> data_external/ + site/data/wallpaper_chars.json")

    # ---- report -----------------------------------------------------------
    cat_total = collections.Counter(w["category"] for w in walls)
    cat_linked = collections.Counter(stems[s]["category"] for s in links)
    print("\nstems linked per category:")
    for c in sorted(cat_total):
        print(f"  {c:8s} {cat_linked[c]:4d} / {cat_total[c]}")
    src_links = collections.Counter(r["src"] for rs in links.values() for r in rs)
    print("links per source:", dict(sorted(src_links.items())))
    print("unique units:", len({r["id"] for rs in links.values() for r in rs}),
          " total links:", sum(len(v) for v in links.values()))
    print("unmappable code refs:", {k: v for k, v in stats.items()})
    np_refs = sum(v for k, v in unmapped.items() if k in kr_nopage)
    print(f"unmapped KR names: {len(unmapped)} distinct, {sum(unmapped.values())} refs "
          f"({np_refs} refs are characters with a game code but no unit page; the rest are "
          f"monsters/unnamed voices/names absent from the character tables); top:")
    for nm, c in unmapped.most_common(12):
        print(f"   {c:6d}  {nm}")
    print("\nexamples:")
    for s in sorted(links, key=lambda s: -sum(r["n"] for r in links[s]))[:5] + sorted(
            (s for s in links if stems[s]["category"] == "event"))[:3] + sorted(
            (s for s in links if any(r["src"] == "gacha" for r in links[s])))[:2]:
        print(f"  {s} [{stems[s]['category']}]: {links[s][:4]}")


if __name__ == "__main__":
    main()
