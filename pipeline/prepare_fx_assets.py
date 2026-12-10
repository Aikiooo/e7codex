#!/usr/bin/env python3
"""Stage skill-effect (skeff) Spine rigs + compiled cue sheet for the combat
live viewer (TASKS #58).

For each combat-staged unit:
  model/<stem>.timeline            per-animation effect cues (time ms, source,
                                   location, locationBone, x/y, scale, id)
  effect/<source>.cfx              plain-text plist spawn manifest:
                                   primitive: [{source, format: spine|particle,
                                   z, delay, ani, x, y, scale, rotate, loop,
                                   repeat, lifeTime, opacity, timeScale}]
  effect/<rig>.{scsp,atlas,sct}    the actual Spine effect rigs

Output under site/assets/<cslug>/combat/fx/:
  <rig>.json/.atlas/.png           converted effect rigs (atlas page -> .png)
  <src>.particle.json              cocos2d particle emitters (textures staged
                                   as sibling <tex>.png from output/particle)
  cues.json                        compiled per-animation cue list (seconds),
                                   spine + particle primitives, z-sorted

Usage:
  python pipeline/prepare_fx_assets.py --pairs abigail:c1144 achates:c1017
  python pipeline/prepare_fx_assets.py --all          # every unit with has_combat
  python pipeline/prepare_fx_assets.py ... --force    # re-convert staged fx rigs
"""
from __future__ import annotations

import argparse
import json
import plistlib
import sys
from pathlib import Path

THIS = Path(__file__).resolve()
REPO = THIS.parents[1]
sys.path.insert(0, str(THIS.parent))
sys.path.insert(0, str(REPO))
from e7lib.bootstrap import add_source_dirs  # noqa: E402
add_source_dirs(REPO)
import e7lib.config as paths  # noqa: E402  (was e7lib/config.py)
from scsp_to_json import convert as scsp_convert  # noqa: E402  (convert/)
import decode_sct  # noqa: E402  (convert/)
SITE_ASSETS = REPO / "site" / "assets"
MODEL_DIR = paths.RAW_DIR / "model"
EFFECT_DIR = paths.RAW_DIR / "effect"

# timeline funcs the viewer consumes; everything else (sound/fire/event/dark)
# is engine-side and dropped at compile time. shake is kept — cheap to apply.
KEEP_FUNCS = {"effect", "remove", "shake"}

# Only skill animations get FX (user call 2026-06-10): idle-ready orbs / run
# dust etc. are skipped for now — quality over coverage.
ANIM_RE = __import__("re").compile(r"^skill")

# Effects whose converted animation is shorter than this are treated as
# static stickers and dropped — never ship a frozen overlay (the achates-halo
# lesson; genuinely-static rigs exist, their motion lives in sibling particle
# primitives, which ARE rendered since 2026-06-10).
MIN_FX_DURATION = 0.05

# cocos2d .particle emitters (effect/<src>.particle, XML plist {emitters:[..]})
# referenced by cfx format:"particle" primitives — ravi's S3 smoke cloud lives
# ONLY here. Textures resolve to output/particle/<stem>.sct.
PARTICLE_DIR = paths.RAW_DIR / "particle"

# ---- Convention cues (TASKS #60) -------------------------------------------
# ~81 units (byblis, yupine_m, …) cue their skill effects OUTSIDE the
# .timeline: the engine auto-spawns effects by NAME CONVENTION
# (`<stem>_skeff_sk<N>_self` plays from t=0 of skill<N> — verified: byblis
# sk1_self_f1 runs 2.60s == her skill1's exact duration), plus 64 timed
# extras recovered from the game.bin Lua skill tables
# (data_external/lua_fx_rows.json: {time_ms, anchor, source}).
# Conservative scope: only SINGLE-SHOT convention sources (sk<N>, sk<N>_self,
# sk<N>_target); multi-phase chains (sk3_p1..p5, sk2_01/_02) are skipped —
# their sequencing isn't authored in any asset we parse yet.
import re as _re
import difflib as _difflib
CONV_RE = _re.compile(r"_(?:skeff_)?(?:sk|skill_?0?)(\d)(?:_(self|target))?$")
LUA_ROWS_PATH = REPO / "data_external" / "lua_fx_rows.json"

# Convention sources whose name doesn't say which SIDE they land on. Bare
# names are ambiguous (yupine_m_skeff_sk2 is self-side, ravi_eff_sk2 is the
# hit that lands ON THE ENEMY — user-verified 2026-06-10). Map source -> loc
# (1 self / 5 target). Extend as visual passes find more.
SOURCE_LOC_OVERRIDE = {
    "ravi_eff_sk2": 5,
    # named "_self" but it's the bite landing on the enemy (user-verified)
    "byblis_skeff_sk1_self": 5,
}

# ---- stagept .stg choreography (TASKS #57 — the MAIN-BATTLE S3 script) -----
# output/stagept/c_<stem>_skill_03.stg is a plain-JSON node graph: entities[]
# (ANI / ANI_SCOPE / CUTIN / ONEVENT / EFFECT / HIT / camera+post nodes) and
# connections[] {from, to, when?, delay?}. Edge semantics (validated on
# ravi / charlotte / estelle, 2026-06-10):
#   when:1   -> fire when the FROM node STARTS (+delay ms)
#   absent   -> fire when the FROM node COMPLETES (+delay ms)
#   when:2   -> parameter attachment (SINE_VALUE->PPEFFECT), non-temporal
# ANI_SCOPE fires its out-edges at the host animation's `from` EVENT time
# (spine events are emitted by the converter since 2026-06-10); ONEVENT
# {ani, name} listens globally for that animation's event (the cut-in
# trigger); CUTIN args name the cut/fhd webp (sometimes by INTERNAL id —
# resolved back to the unit's own sk_<cslug>_3*.webp).
# The executor produces (a) the S3 schedule (segment starts incl. the
# engine-authored HOLDS, cut-in splice points) written to combat/s3.json for
# render/skill3.js, and (b) EFFECT/HIT spawns merged into cues.json
# (this is where ravi's thrown-weapon ravi_skeff_sk3_throw.cfx lives — in no
# other cue source). Camera (CAM/ZOOM/MOVE/SHAKE-rigs) + post (PPEFFECT/
# DARK/LAYOUT) are timing pass-throughs only — not rendered yet.
STAGEPT_DIR = paths.RAW_DIR / "stagept"
CAMERA_DIR = paths.RAW_DIR / "camera"
CUT_FHD_DIR = paths.IMG_DIR / "cut" / "fhd"
# location codes seen on EFFECT nodes fleet-wide: None/11/1/5/2/6/12/42/41/
# 31/32. {5,6,41,42} verified target-side (ravi throw/exp=42 on the enemy,
# catch=11 self, estelle cinematic scenes=11 centre).
STG_TGT_LOCS = {5, 6, 41, 42}

# ---- Rumble .rtg cue sheets (TASKS #60, authoritative where present) -------
# output/rumble/rs_<cslug>_<n>.rtg are PLAIN JSON choreography sequences used
# by the Rumble game mode (discovered via the game.bin Lua: RumbleUnitAnim
# json.decodes these). Rows: {key:'ani', time, ani, duration} segments the
# sequence into animations; {key:'effect', time, location, source, x/y, bone,
# scale} are skill-FX spawns with EXPLICIT anchors (Unit_Target etc. — this is
# what proved ravi_eff_sk2 is enemy-side); {key:'hit', time, effect} are the
# generic timed impact effects (hit_new_*.cfx, part-spine) landing on the
# target. Times are GLOBAL to the sequence — re-based into each ani segment.
RUMBLE_DIR = paths.RAW_DIR / "rumble"
TARGET_ANCHORS = {"Unit_Target", "Field_Target", "Attach_Target", "Field_ForFront"}


def _webp_duration_ms(path: Path) -> int:
    """Total play time of an animated webp — sum of ANMF frame durations,
    parsed straight from the RIFF chunks (PIL's webp plugin doesn't expose
    per-frame durations; its 40 ms fallback undercounts these cut-ins)."""
    try:
        data = path.read_bytes()
        if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
            return 1000
        total, pos = 0, 12
        while pos + 8 <= len(data):
            tag = data[pos:pos + 4]
            size = int.from_bytes(data[pos + 4:pos + 8], "little")
            if tag == b"ANMF" and pos + 8 + 16 <= len(data):
                # ANMF payload: 3B x, 3B y, 3B w, 3B h, 3B duration, 1B flags
                total += int.from_bytes(data[pos + 20:pos + 23], "little")
            pos += 8 + size + (size & 1)
        return total or 1000
    except Exception:
        return 1000


def _resolve_cutin(args: str, cslug: str) -> str | None:
    """Map a CUTIN node's args to an existing cut/fhd webp for this unit.
    args is sometimes cslug-named (sk_c1183_3), sometimes internal-id-named
    (sk_10110_3_1) — keep only the _3[_N] tail and rebuild on the cslug."""
    base = cslug.split("_")[0]
    m = _re.search(r"(_3(?:_\d+)?)$", args or "")
    suf = m.group(1) if m else "_3"
    for cand in (args, f"sk_{cslug}{suf}", f"sk_{base}{suf}"):
        if cand and (CUT_FHD_DIR / f"{cand}.webp").exists():
            return f"{cand}.webp"
    return None


# ---- authored camera track (exact-replay, 2026-07-04) ----------------------
# CAM/ZOOM/SHAKE stagept nodes ARE the game's camera direction; they were
# timing pass-throughs until now. Emitted into s3.json as an explicit
# `camera[]` event list (+ DARK fades as `dark[]`) so the bake can REPLAY the
# authored camera instead of the content-follow heuristic. Coordinates are
# design-px (CAM x/y, cm-rig translate); the bake maps them to scene world
# units with ONE global constant (see bake_skill3.js CAM_W0).
_CM_CACHE: dict[str, dict | None] = {}


def _cm_keys(source: str) -> dict | None:
    """Resolve a SHAKE node's cm camera rig to translate keyframes.
    output/camera/<source>.scsp -> Spine JSON -> animations.animation
    .bones.camera.translate. Returns {"keys": [{t,x,y}...], "dur": ms}."""
    if source in _CM_CACHE:
        return _CM_CACHE[source]
    out = None
    src = CAMERA_DIR / f"{source}.scsp"
    if src.exists():
        try:
            import tempfile
            import scsp_to_json as _stj
            tmp = Path(tempfile.gettempdir()) / f"_cm_{source}.json"
            _stj.convert(src, tmp)
            d = json.loads(tmp.read_text(encoding="utf-8"))
            anims = d.get("animations", {})
            ad = anims.get("animation") or (next(iter(anims.values())) if anims else {})
            tl = (ad.get("bones", {}).get("camera", {})).get("translate", [])
            keys, dur = [], 0.0
            for fr in tl:
                t = float(fr.get("time", 0.0)) * 1000.0
                dur = max(dur, t)
                k = {"t": round(t, 1)}
                if fr.get("x"):
                    k["x"] = round(float(fr["x"]), 2)
                if fr.get("y"):
                    k["y"] = round(float(fr["y"]), 2)
                keys.append(k)
            if keys:
                out = {"keys": keys, "dur": round(dur)}
        except Exception as e:
            print(f"  [warn] cm rig {source}: {e}")
    else:
        print(f"  [warn] cm rig missing: {source}.scsp")
    _CM_CACHE[source] = out
    return out


_NODE_CACHE: dict[str, dict | None] = {}


def _node_keys(source: str) -> dict | None:
    """Resolve a NODE_ANI screen_pivot rig (output/spani/<source>.scsp) to
    the `node` bone's translate+scale keyframes — the game's SCREEN
    transform channel (doris: scale 2.55->8.1 | cut | 5.09->0.845 = her
    cutaway's punch-in camera). Returns {"tkeys": [{t,x,y}...],
    "skeys": [{t,s}...], "dur": ms}."""
    name = source.removesuffix(".scsp")
    if name in _NODE_CACHE:
        return _NODE_CACHE[name]
    out = None
    src = paths.RAW_DIR / "spani" / f"{name}.scsp"
    if src.exists():
        try:
            import tempfile
            import scsp_to_json as _stj
            tmp = Path(tempfile.gettempdir()) / f"_node_{name}.json"
            _stj.convert(src, tmp)
            d = json.loads(tmp.read_text(encoding="utf-8"))
            anims = d.get("animations", {})
            ad = anims.get("animation") or (next(iter(anims.values())) if anims else {})
            tls = ad.get("bones", {}).get("node", {})
            tkeys, skeys, dur = [], [], 0.0
            for fr in tls.get("translate", []):
                t = float(fr.get("time", 0.0)) * 1000.0
                dur = max(dur, t)
                tkeys.append({"t": round(t, 1),
                              "x": round(float(fr.get("x", 0) or 0), 2),
                              "y": round(float(fr.get("y", 0) or 0), 2)})
            for fr in tls.get("scale", []):
                t = float(fr.get("time", 0.0)) * 1000.0
                dur = max(dur, t)
                skeys.append({"t": round(t, 1),
                              "s": round(float(fr.get("x", 1) or 1), 4)})
            if skeys or tkeys:
                out = {"tkeys": tkeys, "skeys": skeys, "dur": round(dur)}
        except Exception as e:
            print(f"  [warn] node rig {name}: {e}")
    else:
        print(f"  [warn] node rig missing: {name}.scsp")
    _NODE_CACHE[name] = out
    return out


def _curve4(s) -> list | None:
    """Parse a stagept cubic-bezier curve string 'cx1,cy1,cx2,cy2'."""
    try:
        v = [round(float(x), 5) for x in str(s).split(",")]
        return v if len(v) == 4 else None
    except Exception:
        return None


_STG_SRC_INDEX: dict[str, set[str]] | None = None  # filename -> EFFECT cfx stems


def _find_stg_fallback(stem: str) -> Path | None:
    """Recover a unit's skill_03 graph when the filename doesn't carry the
    model stem (the dump misspells some — model `wildred` vs stagept
    `c_wilderd_*`, model `achates` vs `c_acha_*`). Graphs are matched by
    CONTENT: their EFFECT nodes name the unit's own `<stem>_sk*` cfx sources
    (the same files the fx stage converts, so a match is authoritative).
    Ties (a skin graph reusing base cfx) break on player-graph prefix then
    filename similarity to the stem."""
    global _STG_SRC_INDEX
    if _STG_SRC_INDEX is None:
        _STG_SRC_INDEX = {}
        for p in sorted(STAGEPT_DIR.glob("*_skill_03.stg")):
            try:
                g = json.loads(p.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            stems = set()
            for e in g.get("entities", []):
                if e.get("etty") != "EFFECT":
                    continue
                src = (e.get("source") or "").removesuffix(".cfx").lower()
                if "_sk" in src:
                    stems.add(src.split("_sk")[0])
            if stems:
                _STG_SRC_INDEX[p.name] = stems
    s = stem.lower()
    best, best_key = None, None
    for name, stems in _STG_SRC_INDEX.items():
        if s not in stems:
            continue
        gstem = _re.sub(r"^c_|_skill_03\.stg$", "", name)
        key = (name.startswith("c_"),
               _difflib.SequenceMatcher(None, gstem, s).ratio())
        if best_key is None or key > best_key:
            best, best_key = name, key
    return STAGEPT_DIR / best if best else None


def stg_schedule(stem: str, cslug: str, char_json: dict):
    """Execute the unit's skill_03 stagept graph.

    Returns (s3, cues) or (None, []) when no graph exists / no segment plays:
      s3   = {"segments": [{"anim", "t"}], "cutins": [{"src", "t", "dur"}],
              "end": ms}  — times in GLOBAL ms from skill start
      cues = [{"t": global_ms, "source", "tgt", "scale", "x", "y"}]
    """
    stg = None
    cands = [f"c_{stem}_skill_03.stg", f"{stem}_skill_03.stg"]
    # A skin's graph is named after its character_skin column, not the rig:
    # rig `lidica_s02` -> `c_lidica_skin02_skill_03.stg` (the Lua builds the
    # column name with "skin%02d"). Skin rigs ship no effects of their own;
    # the graph names the base hero's cfx, so without it the skin bakes bare.
    m = _re.match(r"^(.+)_s(\d\d)$", stem)
    if m:
        cands.append(f"c_{m.group(1)}_skin{m.group(2)}_skill_03.stg")
    for cand in cands:
        p = STAGEPT_DIR / cand
        if p.exists():
            try:
                stg = json.loads(p.read_text(encoding="utf-8-sig"))
            except Exception as e:
                print(f"  [warn] {cand} unparseable: {e}")
            break
    if not stg:
        p = _find_stg_fallback(stem)
        if p:
            try:
                stg = json.loads(p.read_text(encoding="utf-8-sig"))
                print(f"  [stg] {stem}: matched {p.name} by effect sources")
            except Exception as e:
                print(f"  [warn] {p.name} unparseable: {e}")
    if not stg:
        return None, []

    anims = char_json.get("animations", {})

    def resolve_anim(name: str) -> str | None:
        if not name:
            return None
        if "{rate}" in name:
            # boost-level template (charlotte skill3_2_{rate}) — the FULL
            # clip shows the max-boost variant (ONEVENT references _5)
            for r in range(5, 0, -1):
                cand = name.replace("{rate}", str(r))
                if cand in anims:
                    return cand
            return None
        return name if name in anims else None

    def anim_dur_ms(name: str) -> float:
        return anim_max_time(anims.get(name, {})) * 1000.0

    def event_ms(name: str, ev: str | None):
        if not ev:
            return 0.0
        for r in anims.get(name, {}).get("events", []):
            if r.get("name") == ev:
                return float(r.get("time", 0)) * 1000.0
        return None

    ents = {e["guid"]: e for e in stg.get("entities", []) if "guid" in e}
    out_edges: dict[int, list] = {}
    for c in stg.get("connections", []):
        if c.get("when") == 2:
            continue  # parameter attachment, non-temporal
        out_edges.setdefault(c.get("from"), []).append(c)
    onevents = [e for e in ents.values() if e.get("etty") == "ONEVENT"]

    import heapq
    heap: list = []
    seq = 0
    activated: dict[int, float] = {}
    segments: list[dict] = []
    cutins: list[dict] = []
    cues: list[dict] = []
    moves: list[dict] = []
    fieldbacks: list[float] = []
    hides: list[float] = []
    camera: list[dict] = []
    dark: list[dict] = []
    has_hits = False

    def push(guid, t, ctx=None):
        nonlocal seq
        if guid in ents and guid not in activated:
            seq += 1
            heapq.heappush(heap, (t, seq, guid, ctx))

    start = (stg.get("entrypoint") or {}).get("start")
    push(start, 0.0)
    guard = 0
    while heap and guard < 5000:
        guard += 1
        t, _, guid, ctx = heapq.heappop(heap)
        if guid in activated:
            continue
        activated[guid] = t
        e = ents[guid]
        etty = e.get("etty")
        comp = t  # completion time
        fire_base = None  # ANI_SCOPE: out-edges fire here instead

        if etty == "ANI":
            anim = resolve_anim(e.get("ani"))
            if anim:
                dur = anim_dur_ms(anim)
                segments.append({"anim": anim, "t": round(t)})
                comp = t + dur
                # arm ONEVENT listeners bound to this animation
                for ov in onevents:
                    if resolve_anim(ov.get("ani")) != anim:
                        continue
                    ev_t = event_ms(anim, ov.get("name"))
                    if ev_t is not None:
                        push(ov["guid"], t + ev_t)
        elif etty == "ANI_SCOPE":
            # ctx = (host_anim, host_start) from the activating ANI edge
            host_anim, host_start = ctx if ctx else (None, t)
            ev_t = event_ms(host_anim, e.get("from")) if host_anim else None
            fire_base = host_start + (ev_t if ev_t is not None else 0.0)
        elif etty == "CUTIN":
            # IMPORTANT: completion stays t — the battle field PAUSES under a
            # cut-in, so all schedule times are SPINE-TIMELINE-LOCAL and the
            # bake inserts the webp frames (and the implied time shift) itself.
            src = _resolve_cutin(e.get("args", ""), cslug)
            if src:
                cutins.append({"src": src, "t": round(t),
                               "dur": _webp_duration_ms(CUT_FHD_DIR / src)})
        elif etty == "EFFECT":
            src = (e.get("source") or "").removesuffix(".cfx")
            if src:
                cues.append({"t": t, "source": src,
                             "loc": int(num(e.get("location"), 0) or 0),
                             "scale": num(e.get("scale"), 1) or 1,
                             "x": num(e.get("x"), 0) or 0,
                             "y": num(e.get("y"), 0) or 0})
                # an EFFECT node COMPLETES when its cfx finishes playing —
                # estelle's finale (sk3_6) chains off the 7s ricochet
                # sequence's completion edge, not its start
                comp = t + cfx_total_ms(src)
        elif etty == "HIT":
            src = (e.get("effect") or "").removesuffix(".cfx")
            if src:
                has_hits = True
                cues.append({"t": t, "source": src, "hit": True,
                             "scale": num(e.get("scale"), 1) or 1,
                             "x": 0, "y": 0})
        elif etty == "MOVE":
            # CASTER node motion (ravi dashes x=900 into the smoke at
            # skill3_2 start, then a bare MOVE returns her home for the
            # catch). x = horizontal world offset from battle origin,
            # absent = return to origin; `time` = tween ms. The vertical
            # `h` hop is ignored (the spine anim carries the visible jump).
            dt = num(e.get("time"), 0) or 0
            moves.append({"t": round(t), "x": round(num(e.get("x"), 0) or 0),
                          "dur": round(dt)})
            comp = t + dt
        else:
            # ---- authored camera/overlay capture (timing untouched) ----
            if etty == "ZOOM":
                ev = {"t": round(t), "kind": "zoom",
                      "scale": float(num(e.get("scale"), 1) or 1),
                      "dur": round(num(e.get("time"), 0) or 0)}
                cv = _curve4(e.get("curve"))
                if cv:
                    ev["curve"] = cv
                camera.append(ev)
            elif etty == "CAM":
                ev = {"t": round(t), "kind": "cam",
                      "x": float(num(e.get("x"), 0) or 0),
                      "y": float(num(e.get("y"), 0) or 0),
                      "dur": round(num(e.get("time"), 0) or 0)}
                loc = int(num(e.get("location"), 0) or 0)
                if loc:
                    ev["loc"] = loc
                cv = _curve4(e.get("curve"))
                if cv:
                    ev["curve"] = cv
                camera.append(ev)
            elif etty == "NODE_ANI" and e.get("screen_pivot") and e.get("source"):
                # SCREEN-pivot node animation: the game scales/pans the
                # whole screen container (doris's cutaway punch-ins).
                # Non-screen NODE_ANIs animate the TARGET unit (estelle's
                # flying_damage juggles) — not rendered, skipped.
                nk = _node_keys(str(e.get("source")))
                if nk:
                    camera.append({"t": round(t), "kind": "node",
                                   "dur": nk["dur"], "tkeys": nk["tkeys"],
                                   "skeys": nk["skeys"]})
            elif etty == "SHAKE" and e.get("source"):
                cm = _cm_keys(str(e.get("source")))
                if cm:
                    camera.append({
                        "t": round(t), "kind": "shake",
                        "src": str(e.get("source")),
                        "power": [float(num(e.get("powerX"), 1) or 1),
                                  float(num(e.get("powerY"), 1) or 1)],
                        "timeScale": float(num(e.get("timeScale"), 1) or 1),
                        "dur": cm["dur"], "keys": cm["keys"]})
            elif etty == "DARK":
                col = [int(v) for v in str(e.get("color", "0,0,0,255")).split(",")[:4]]
                dark.append({
                    "t": round(t), "color": col,
                    "opacity": float(num(e.get("opacity"), 1) or 1),
                    "dur": round(num(e.get("duration"), 0) or 0),
                    "fadeIn": round(num(e.get("fadeIn"), 0) or 0),
                    "fadeOut": round(num(e.get("fadeOut"), 0) or 0),
                    "gz": int(num(e.get("globalZ"), 0) or 0)})
            # LAYOUT mode:1 = restore the field view (cutaway scenes end,
            # the character is back on screen) — the bake ends cine holds
            # here so the skill's tail plays over the field like in-game.
            # BGSHOW show:true is the OTHER authored field-restore (doris's
            # graph uses it; her DARK whiteout covers the transition).
            if etty == "LAYOUT" and int(num(e.get("mode"), 0) or 0) == 1:
                fieldbacks.append(t)
            elif etty == "BGSHOW" and e.get("show") is True:
                fieldbacks.append(t)
            elif etty == "BGSHOW":
                # BGSHOW-hide TIME: the cutaway only starts here — before
                # it the skill plays as FIELD framing (doris's red flash +
                # boots overlays run a full second on the dimmed field
                # before her tree cutaway; treating them as scenes
                # over-zoomed the early clip)
                hides.append(t)
            # timing pass-through: tween/overlay nodes complete after their
            # `time` (or positive `duration`); everything else is instant
            dt = num(e.get("time"), 0) or 0
            if not dt:
                d2 = num(e.get("duration"), 0) or 0
                dt = d2 if d2 > 0 else 0
            comp = t + dt

        for c in out_edges.get(guid, []):
            delay = num(c.get("delay"), 0) or 0
            if fire_base is not None:          # ANI_SCOPE out-edges
                et = fire_base + delay
            elif c.get("when") == 1:           # on START of this node
                et = t + delay
            else:                              # on COMPLETION
                et = comp + delay
            tctx = None
            if ents.get(c.get("to"), {}).get("etty") == "ANI_SCOPE" and etty == "ANI":
                seg = segments[-1] if segments else None
                tctx = (seg["anim"], float(seg["t"])) if seg else None
            push(c.get("to"), et, tctx)

    if not segments:
        return None, []
    segments.sort(key=lambda s: s["t"])
    cutins.sort(key=lambda c: c["t"])
    # PRE-ROLL: some graphs play their whole cinematic choreography BEFORE
    # the first ANI node (doris: scenes at t=200/1933, skill3 at t=2333 —
    # the character only animates the skill's tail). Cues/cutins firing
    # before segments[0] had no segment to attach to and were silently
    # dropped. Synthesize a leading idle segment at t=0 so the schedule
    # clock (the bake drives it off the character's track time) runs from
    # graph time zero — in-game the unit idles on field until the cut lands.
    first_t = segments[0]["t"]
    earliest = min([c["t"] for c in cues] + [float(c["t"]) for c in cutins],
                   default=first_t)
    if earliest < first_t - 1:
        pre = next((a for a in ("idle", "b_idle", "wait", "idle_1")
                    if a in anims), None)
        if pre:
            segments.insert(0, {"anim": pre, "t": 0, "pre": True})
        else:
            print(f"  [warn] {stem}: pre-ANI cues at {earliest:.0f}ms but no "
                  f"idle-like anim to carry the pre-roll — they will drop")
    # bare `cutin` spine EVENT with no graph CUTIN (ravi): same splice
    if not cutins:
        for seg in segments:
            ev_t = event_ms(seg["anim"], "cutin")
            if ev_t is not None:
                src = _resolve_cutin("", cslug)
                if src:
                    cutins.append({"src": src, "t": round(seg["t"] + ev_t),
                                   "dur": _webp_duration_ms(CUT_FHD_DIR / src)})
                break
    # end is SPINE-LOCAL (cut-in durations are spliced in by the bake)
    end = 0.0
    for s in segments:
        end = max(end, s["t"] + anim_dur_ms(s["anim"]))
    s3 = {"segments": segments, "cutins": cutins, "end": round(end)}
    if camera:
        camera.sort(key=lambda ev: ev["t"])
        s3["camera"] = camera
    if dark:
        dark.sort(key=lambda ev: ev["t"])
        s3["dark"] = dark
    if fieldbacks:
        s3["fieldback"] = round(min(fieldbacks))
    # cutaway authorization: a BGSHOW-hide node (no show:true) means the
    # skill actually cuts away from the battle field — only then may the
    # viewer's cine pass classify screen-class effects as scenes (charlotte's
    # 6000u field blast must NOT become a cutaway; her graph has no BGSHOW)
    if any(e.get("etty") == "BGSHOW" and e.get("show") is not True
           for e in ents.values()):
        s3["cutaway"] = True
        # earliest walked hide beat; a hide node the walk never reached
        # keeps the old whole-skill behavior (no cutaway_t)
        if hides:
            s3["cutaway_t"] = round(min(hides))
    # cinecam: does the graph move the camera AT ALL? Reset-only nodes
    # (ZOOM scale:1 / bare CAM — doris) mean the in-game camera stays on
    # the field the whole skill: the viewer keeps its FIXED scene window
    # and must not content-follow (doris's giant boots overlay is authored
    # against the field view; following it over-zoomed the clip). Real
    # moves (estelle's ZOOM 1.65 + CAM location 11, wildred's field pans)
    # authorize the content-driven scene camera.
    def _moves_cam(e):
        if e.get("etty") == "ZOOM":
            return abs((num(e.get("scale"), 1) or 1) - 1) > 0.01
        if e.get("etty") == "CAM":
            return bool(num(e.get("x"), 0) or num(e.get("y"), 0)
                        or int(num(e.get("location"), 0) or 0))
        return False
    if s3.get("cutaway") and any(_moves_cam(e) for e in ents.values()):
        s3["cinecam"] = True
    if any(m["x"] for m in moves):
        moves.sort(key=lambda m: m["t"])
        s3["moves"] = moves
    for c in cues:
        c["tgt"] = bool(c.get("hit")) or (has_hits and c.get("loc") in STG_TGT_LOCS)
    return s3, cues


def rtg_cues(cslug: str, char_anims: set[str]) -> dict[str, list]:
    out: dict[str, list] = {}
    for f in sorted(RUMBLE_DIR.glob(f"rs_{cslug}_*.rtg")):
        try:
            rows = [r for r in json.loads(f.read_text(encoding="utf-8-sig"))
                    if isinstance(r, dict)]
        except Exception:
            continue
        segments = sorted((r for r in rows if r.get("key") == "ani" and r.get("ani")),
                          key=lambda r: num(r.get("time"), 0) or 0)
        if not segments:
            continue
        # a hit row marks the sequence as an ATTACK: only then do target
        # anchors mean "enemy" (heal/buff targets are allies — origin reads
        # best in a solo viewer)
        is_attack = any(r.get("key") == "hit" for r in rows)

        def segment_for(t_ms: float):
            cur = None
            for s in segments:
                if (num(s.get("time"), 0) or 0) <= t_ms:
                    cur = s
                else:
                    break
            return cur

        for r in rows:
            k = r.get("key")
            if k == "effect" and r.get("source"):
                src = r["source"]
                tgt = is_attack and (r.get("location") or "") in TARGET_ANCHORS
            elif k == "hit" and r.get("effect"):
                src = str(r["effect"])
                if src.endswith(".cfx"):
                    src = src[:-4]
                tgt = True
            else:
                continue
            t_ms = num(r.get("time"), 0) or 0
            seg = segment_for(t_ms)
            if not seg:
                continue
            anim = seg["ani"]
            if char_anims and anim not in char_anims:
                continue
            prims = compile_prims(src)
            if not prims:
                continue
            spawn = {"prims": prims, "loc": 5 if tgt else 1}
            if tgt:
                spawn["tgt"] = True
            for ax in ("x", "y"):
                v = num(r.get(ax))
                if v:
                    spawn[ax] = v
            if r.get("bone"):
                spawn["bone"] = r["bone"]
            sc = num(r.get("scale"))
            if sc is not None and sc != 1:
                spawn["scale"] = sc
            t_rel = max(0.0, (t_ms - (num(seg.get("time"), 0) or 0)) / 1000.0)
            out.setdefault(anim, []).append({"t": t_rel, "spawn": spawn})
    for cues in out.values():
        cues.sort(key=lambda c: c["t"])
    return out


_MODEL_STEMS: set[str] | None = None


def _model_stems() -> set[str]:
    global _MODEL_STEMS
    if _MODEL_STEMS is None:
        _MODEL_STEMS = {p.stem for p in MODEL_DIR.glob("*.scsp")}
    return _MODEL_STEMS


def convention_cues(stem: str, char_anims: set[str]) -> dict[str, list]:
    """Derive skill cues from effect-file naming + the Lua extra rows."""
    def anim_for(n: str):
        for cand in (f"skill{n}", f"skill{n}_1"):
            if cand in char_anims:
                return cand
        return None

    out: dict[str, list] = {}

    def add(anim: str, t: float, loc: int, source: str):
        prims = compile_prims(source)
        if not prims:
            return
        spawn = {"prims": prims, "loc": loc}
        # `tgt` marks ENEMY-side effects (viewer lands them on a phantom
        # enemy offset). Only convention/Lua spawns carry it — timeline
        # loc-5 cues include ally-targeted heals (achates) that belong at
        # origin in a solo viewer.
        if loc == 5:
            spawn["tgt"] = True
        out.setdefault(anim, []).append({"t": t, "spawn": spawn})

    pfx = stem + "_"
    model_stems = _model_stems()
    for f in sorted(EFFECT_DIR.glob(f"{stem}_*.cfx")):
        name = f.stem
        # reject sources owned by a LONGER model stem (byblis_a01_* effects
        # belong to the byblis_a01 unit, not byblis)
        rest = name[len(pfx):].split("_")
        if rest and f"{stem}_{rest[0]}" in model_stems:
            continue
        m = CONV_RE.search(name)
        if not m:
            continue
        anim = anim_for(m.group(1))
        if not anim:
            continue
        loc = SOURCE_LOC_OVERRIDE.get(name, 5 if m.group(2) == "target" else 1)
        add(anim, 0.0, loc, name)

    # Lua extras: timed rows whose source belongs to this stem
    try:
        rows = json.loads(LUA_ROWS_PATH.read_text(encoding="utf-8"))
    except Exception:
        rows = []
    for r in rows:
        src = r.get("source", "")
        if not src.startswith(pfx) and src != stem:
            continue
        m = CONV_RE.search(src)
        anim = anim_for(m.group(1)) if m else None
        if not anim:
            continue
        # only true ENEMY anchors get the phantom-target offset;
        # Screen_Center overlays belong at origin (full-screen flashes)
        loc = 5 if r.get("anchor") in ("Field_Target", "Attach_Target") else 1
        add(anim, (r.get("time_ms") or 0) / 1000.0, loc, src)

    for cues in out.values():
        cues.sort(key=lambda c: c["t"])
    return out


def anim_max_time(anim: dict) -> float:
    m = 0.0
    stack = [anim]
    while stack:
        o = stack.pop()
        if isinstance(o, dict):
            t = o.get("time")
            if isinstance(t, (int, float)) and t > m:
                m = t
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return m


def staged_rig_duration(fx_dir: Path, rig: str) -> float:
    """Longest animation in an already-staged effect rig JSON."""
    try:
        d = json.loads((fx_dir / f"{rig}.json").read_text(encoding="utf-8"))
    except Exception:
        return 0.0
    return max((anim_max_time(a) for a in d.get("animations", {}).values()),
               default=0.0)


def load_timeline(stem: str) -> dict | None:
    p = MODEL_DIR / f"{stem}.timeline"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except Exception as e:
        print(f"  [warn] {stem}.timeline unparseable: {e}")
        return None


def load_cfx(source: str) -> list[dict]:
    """Resolve a cue source to its spine primitives via the .cfx manifest.
    Falls back to the bare rig / _b/_f pair when no .cfx exists (rare)."""
    cfx = EFFECT_DIR / f"{source}.cfx"
    prims: list[dict] = []
    if cfx.exists():
        try:
            with open(cfx, "rb") as fh:
                d = plistlib.load(fh)
            for p in d.get("primitive", []):
                if p.get("format") in ("spine", "particle") and p.get("source"):
                    prims.append(p)
        except Exception as e:
            print(f"  [warn] {source}.cfx unparseable: {e}")
    else:
        for suf in ("", "_b", "_f"):
            if (EFFECT_DIR / f"{source}{suf}.scsp").exists():
                prims.append({"source": f"{source}{suf}", "format": "spine",
                              "z": -10 if suf == "_b" else 10})
    return prims


def rig_renderable(rig: str) -> bool:
    return ((EFFECT_DIR / f"{rig}.scsp").exists()
            and (EFFECT_DIR / f"{rig}.atlas").exists()
            and (EFFECT_DIR / f"{rig}.sct").exists())


_PARTI_CACHE: dict[str, list | None] = {}


def load_particle(source: str) -> list | None:
    """Enabled emitters of effect/<source>.particle whose textures exist in
    output/particle/ — None when the file is missing/unusable."""
    if source not in _PARTI_CACHE:
        out = None
        f = EFFECT_DIR / f"{source}.particle"
        if f.exists():
            try:
                with open(f, "rb") as fh:
                    d = plistlib.load(fh)
                ems = [e for e in d.get("emitters", [])
                       if not e.get("disable")
                       and (PARTICLE_DIR /
                            (Path(e.get("textureFileName", "")).stem + ".sct")
                            ).exists()]
                out = ems or None
            except Exception as e:
                print(f"  [warn] {source}.particle unparseable: {e}")
        _PARTI_CACHE[source] = out
    return _PARTI_CACHE[source]


def particle_duration(ems: list, life_ms: float | None = None) -> float | None:
    """Seconds until the engine counts this particle prim finished: emission
    window + particle lifespan. None = it never finishes on its own.

    Static RE of the effect module (data/_game_re/cfx_re/decomp_effect.c):
    a particle prim is finished only once every emitter is inactive AND empty
    (FUN_140322720), and a cfx composite only once all its prims are
    (FUN_140320cd0). A duration -1 (cocos 'forever') emitter never goes
    inactive by itself; the only self-stop is the cfx `lifeTime` (ms — the
    prim update compares lifeTime / 1000.0 against seconds elapsed since its
    delay, FUN_1403200b0), which stops emission and lets the particles drain.
    A forever emitter without lifeTime lasts until its owner removes it, so
    it bounds nothing."""
    cap = life_ms / 1000.0 if life_ms else None
    t = 0.0
    for e in ems:
        dur = num(e.get("duration"), -1)
        rep = max(1, int(num(e.get("repeat"), 1) or 1))
        stop = None if dur is None or dur <= 0 \
            else (num(e.get("startDelay"), 0) or 0) + dur * rep
        if cap is not None:
            stop = cap if stop is None else min(stop, cap)
        if stop is None:
            return None
        life = (num(e.get("particleLifespan"), 0) or 0) \
             + (num(e.get("particleLifespanVariance"), 0) or 0)
        t = max(t, stop + life)
    return t


def prim_renderable(p: dict) -> bool:
    src = p.get("source", "")
    if p.get("format") == "particle":
        return load_particle(src) is not None
    return rig_renderable(src)


# Staging context for duration-aware compilation (set per unit by stage_unit).
# Group-chaining and EFFECT-node completion need STAGED rig durations, so
# rigs referenced during cue compilation are staged on demand (cached — the
# main staging loop reuses the result instead of re-converting).
_FX_CTX: dict = {"dir": None, "force": False, "staged": {}}


def _stage_rig_once(rig: str) -> bool:
    st = _FX_CTX["staged"]
    if rig not in st:
        st[rig] = stage_rig(rig, _FX_CTX["dir"], _FX_CTX["force"])
    return st[rig]


def particle_burst_s(ems: list) -> float:
    """The pre-RE estimate EFFECT-completion chaining still runs on: a
    duration -1 emitter counted as one maxParticles/emissionRate burst per
    repeat, lifeTime ignored. In-engine such a composite never completes by
    itself (particle_duration), and how the stagept graph then advances is
    not recovered yet — switching chaining to the engine rule moves the
    camera/segment schedule of ~55 units, so it stays on this estimate."""
    t = 0.0
    for e in ems:
        rate = num(e.get("emissionRate"), 0) or num(e.get("maxParticles"), 1) or 1
        dur = num(e.get("duration"), -1)
        if dur is None or dur <= 0:
            dur = (num(e.get("maxParticles"), 0) or 0) / rate
        rep = max(1, int(num(e.get("repeat"), 1) or 1))
        life = (num(e.get("particleLifespan"), 0) or 0) \
             + (num(e.get("particleLifespanVariance"), 0) or 0)
        t = max(t, (num(e.get("startDelay"), 0) or 0) + dur * rep + life)
    return t


def prim_dur_s(cp: dict) -> float:
    """Visual duration of one COMPILED prim (excluding its delay)."""
    if "particle" in cp:
        return particle_burst_s(load_particle(cp["particle"]) or [])
    if _FX_CTX["dir"] and _stage_rig_once(cp["rig"]):
        return staged_rig_duration(_FX_CTX["dir"], cp["rig"])
    return 0.0


def compile_prims(source: str) -> list[dict]:
    """All renderable prims of a cfx, depth-sorted. ALL prims start at the
    cfx's spawn (plus any explicit ms delay): estelle's 4-scene ricochet
    rigs play SIMULTANEOUSLY and self-sequence via authored blank lead-ins —
    each scene's first attachment lands exactly when the previous scene
    detaches (verified against in-game video 2026-06-10: tower->old man
    0.34s, tower->kick 2.7s). globalZ is plain depth, never a chain."""
    prims = [compile_prim(p) for p in load_cfx(source) if prim_renderable(p)]
    prims.sort(key=lambda p: (p.get("gz", 0), p["z"]))
    return prims


def cfx_total_ms(source: str) -> float:
    """Completion time of an EFFECT node = its longest prim tail. The
    stagept graph chains nodes off EFFECT COMPLETION (estelle's finale
    fires when the 3.63s ricochet cfx completes)."""
    prims = compile_prims(source)
    return max(((p.get("delay") or 0) + prim_dur_s(p) for p in prims),
               default=0.0) * 1000.0


def prim_key(p: dict) -> str:
    """Identity of a COMPILED prim — spine rig stem or particle source."""
    return p.get("rig") or p.get("particle") or ""


def stage_particle(source: str, fx_dir: Path, force: bool) -> bool:
    """Stage <source>.particle.json + its decoded textures into fx_dir."""
    dst = fx_dir / f"{source}.particle.json"
    ems = load_particle(source)
    if ems is None:
        return False
    try:
        out = []
        for e in ems:
            e = dict(e)
            tex = Path(e.get("textureFileName", "")).stem
            png = fx_dir / f"{tex}.png"
            if force or not png.exists():
                decode_sct.decode_one(PARTICLE_DIR / f"{tex}.sct", png)
            e["textureFileName"] = f"{tex}.png"
            out.append(e)
        dst.write_text(json.dumps({"emitters": out}, separators=(",", ":"),
                                  default=str), encoding="utf-8")
        return True
    except Exception as e:
        print(f"  [fail] particle {source}: {e}")
        dst.unlink(missing_ok=True)
        return False


def stage_rig(rig: str, fx_dir: Path, force: bool) -> bool:
    """Convert one effect rig into fx_dir. Returns True when staged/cached."""
    dst_json = fx_dir / f"{rig}.json"
    dst_atlas = fx_dir / f"{rig}.atlas"
    dst_png = fx_dir / f"{rig}.png"
    if not force and dst_json.exists() and dst_atlas.exists() and dst_png.exists():
        return True
    try:
        scsp_convert(EFFECT_DIR / f"{rig}.scsp", dst_json)
        atlas_txt = (EFFECT_DIR / f"{rig}.atlas").read_text(encoding="utf-8")
        atlas_txt = atlas_txt.replace(f"{rig}.sct", f"{rig}.png")
        dst_atlas.write_text(atlas_txt, encoding="utf-8")
        decode_sct.decode_one(EFFECT_DIR / f"{rig}.sct", dst_png)
        return True
    except Exception as e:
        print(f"  [fail] fx rig {rig}: {e}")
        for f in (dst_json, dst_atlas, dst_png):
            f.unlink(missing_ok=True)
        return False


def num(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def compile_prim(p: dict) -> dict:
    """Normalize one cfx primitive (spine or particle) for the viewer."""
    key = "particle" if p.get("format") == "particle" else "rig"
    out = {key: p["source"]}
    z = num(p.get("z"), None)
    if z is None:
        z = num(p.get("globalZ"), 0)
    out["z"] = z or 0
    gv = num(p.get("globalZ"))
    if gv is not None:
        out["gz"] = gv
    if p.get("ani"):
        out["ani"] = str(p["ani"])  # may be "intro,loop"
    for k in ("delay", "x", "y", "rotate", "opacity",
              "timeScale", "lifeTime"):
        v = num(p.get(k))
        if v is not None:
            out[k] = v
    # cfx delay is authored in MILLISECONDS (ravi smoke: "924".."3762");
    # cue times are seconds — convert here so the viewer can just add it.
    if "delay" in out:
        out["delay"] = round(out["delay"] / 1000.0, 4)
    # scale may be uniform ("1.5") or per-axis ("1.5,1.4")
    sv = p.get("scale")
    if sv is not None:
        parts = str(sv).split(",")
        sx = num(parts[0])
        if sx is not None and sx != 1:
            out["scale"] = sx
        if len(parts) > 1:
            sy = num(parts[1])
            if sy is not None and sy != sx:
                out["scaleY"] = sy
    if p.get("loop"):
        out["loop"] = True
    return out


def stage_unit(stem: str, cslug: str, force: bool) -> bool:
    import shutil
    combat_dir = SITE_ASSETS / cslug / "combat"
    fx_dir = combat_dir / "fx"

    def skip(msg: str) -> bool:
        # remove any fx dir left behind by an earlier run with older rules so
        # the viewer never fetches a stale cues.json
        shutil.rmtree(fx_dir, ignore_errors=True)
        print(msg)
        return False

    char_json = combat_dir / f"{cslug}.json"
    if not char_json.exists():
        return skip(f"[skip] {cslug}: no staged combat rig")
    # duration-aware compilation (group chaining, EFFECT completion) stages
    # rigs on demand during cue compilation — point the context here first
    fx_dir.mkdir(parents=True, exist_ok=True)
    _FX_CTX.update(dir=fx_dir, force=force, staged={})
    # .timeline is OPTIONAL now: convention cues (TASKS #60) cover units
    # whose skill effects aren't authored there at all.
    tl = load_timeline(stem) or {}
    anims_out: dict[str, list] = {}
    rigs_needed: set[str] = set()      # spine effect rigs
    partis_needed: set[str] = set()    # cocos particle sources
    n_cues = 0

    def note_prims(prims):
        for p in prims:
            if "particle" in p:
                partis_needed.add(p["particle"])
            else:
                rigs_needed.add(p["rig"])
    for skin, anims in tl.get("timeline", {}).items():
        for anim, body in anims.items():
            if not ANIM_RE.match(anim):
                continue
            cues = []
            for fr in body.get("frames", []):
                func = fr.get("func")
                if func not in KEEP_FUNCS:
                    continue
                t = (num(fr.get("time"), 0) or 0) / 1000.0
                prm = fr.get("param", {}) or {}
                if func == "remove":
                    if prm.get("targetId"):
                        cues.append({"t": t, "remove": prm["targetId"]})
                    continue
                if func == "shake":
                    cues.append({"t": t, "shake": {
                        "duration": num(prm.get("duration"), 0.3),
                        "powerX": num(prm.get("powerX"), 5),
                        "powerY": num(prm.get("powerY"), 5)}})
                    continue
                source = prm.get("source")
                if not source:
                    continue
                prims = compile_prims(source)
                if not prims:
                    continue  # missing source
                spawn = {"prims": prims,
                         "loc": int(num(prm.get("location"), 1) or 1)}
                if prm.get("id"):
                    spawn["id"] = prm["id"]
                if prm.get("locationBone"):
                    spawn["bone"] = prm["locationBone"]
                for k in ("x", "y", "scale"):
                    v = num(prm.get(k))
                    if v is not None and v != 0:
                        spawn[k] = v
                cues.append({"t": t, "spawn": spawn})
                note_prims(prims)
                n_cues += 1
            # An animation whose cues are all remove/shake is useless — the
            # engine hides everything on animation switch anyway, and units
            # whose SKILL effects are cued by the spani-node system (e.g.
            # byblis c1154, yupine_m c2016) carry only idle-cleanup removes
            # in their skill timelines. Only ship anims that spawn something.
            if any("spawn" in c for c in cues):
                cues.sort(key=lambda c: c["t"])
                anims_out[anim] = cues

    # Convention + Lua-extra cues (TASKS #60) for skill anims the timeline
    # doesn't cover. The char's animation names come from the staged JSON.
    try:
        char_data = json.loads(char_json.read_text(encoding="utf-8"))
    except Exception:
        char_data = {}
    char_anims = set(char_data.get("animations", {}).keys())

    # stagept choreography (TASKS #57): the S3 schedule + the spawns no other
    # source carries. s3.json ships in combat/ for EVERY unit with a usable
    # graph — even ones where no fx cue survives (the bake needs the segment
    # holds + cut-in splice points regardless).
    s3, stg_raw = stg_schedule(stem, cslug, char_data)
    s3_path = combat_dir / "s3.json"
    if s3:
        s3_path.write_text(json.dumps(s3, separators=(",", ":")), encoding="utf-8")
    else:
        s3_path.unlink(missing_ok=True)
    # Rumble .rtg cues MERGE into timeline cues (they're complementary:
    # achates' rtg has the timed hit, her timeline has the heal swirl). A
    # light dedupe skips an rtg spawn when the timeline already fires the
    # same lead rig within 250 ms.
    rtg = rtg_cues(cslug, char_anims)
    for anim, cues in rtg.items():
        existing = anims_out.setdefault(anim, [])
        for c in cues:
            lead = prim_key(c["spawn"]["prims"][0])
            if any("spawn" in e and e["spawn"]["prims"]
                   and prim_key(e["spawn"]["prims"][0]) == lead
                   and abs(e["t"] - c["t"]) < 0.25 for e in existing):
                continue
            existing.append(c)
            note_prims(c["spawn"]["prims"])
            n_cues += 1
        existing.sort(key=lambda c: c["t"])

    for anim, cues in convention_cues(stem, char_anims).items():
        if anim in anims_out or anim in rtg:
            continue   # timeline/rtg are authoritative where they fire
        anims_out[anim] = cues
        for c in cues:
            note_prims(c["spawn"]["prims"])
        n_cues += sum(1 for c in cues if "spawn" in c)

    # stagept spawns (TASKS #57): attribute each global-time cue to the
    # segment active at that moment, re-based to segment-relative seconds
    # (cues firing during an engine HOLD legitimately exceed the animation's
    # duration — the viewer's tick uses uncapped trackTime for non-loop
    # tracks so the bake fires them; looped single-anim viewing skips them).
    stg_tails: list[tuple[float, list]] = []  # (global_ms, prim specs) for end extension
    if s3 and stg_raw:
        segs = s3["segments"]
        for c in stg_raw:
            seg = None
            for sg in segs:
                if sg["t"] <= c["t"] + 1e-6:
                    seg = sg
                else:
                    break
            if not seg:
                continue
            prims = compile_prims(c["source"])
            if not prims:
                continue
            spawn = {"prims": prims, "loc": 5 if c["tgt"] else 1}
            if c["tgt"]:
                spawn["tgt"] = True
            for ax in ("x", "y"):
                if c.get(ax):
                    spawn[ax] = c[ax]
            if c.get("scale") and c["scale"] != 1:
                spawn["scale"] = c["scale"]
            cue = {"t": max(0.0, round((c["t"] - seg["t"]) / 1000.0, 4)),
                   "spawn": spawn}
            # pre-roll cues belong to the schedule only: the live viewer
            # looping the idle anim must NOT fire the S3 cinematic
            if seg.get("pre"):
                cue["pre"] = True
            existing = anims_out.setdefault(seg["anim"], [])
            # dedupe on the FULL prim set — estelle's sk3_2 (4 chained
            # scenes) shares its lead rig with the sk3_1 opener fired 0.13s
            # earlier; lead-only matching dropped the whole ricochet
            keys = [prim_key(p) for p in prims]
            if any("spawn" in e
                   and [prim_key(p) for p in e["spawn"]["prims"]] == keys
                   and abs(e["t"] - cue["t"]) < 0.25 for e in existing):
                continue
            existing.append(cue)
            existing.sort(key=lambda x: x["t"])
            note_prims(prims)
            stg_tails.append((c["t"], prims))
            n_cues += 1

    if not anims_out:
        return skip(f"[skip] {cslug} ({stem}): no usable effect cues (timeline or convention)")

    staged, failed = [], []
    for rig in sorted(rigs_needed):
        (staged if _stage_rig_once(rig) else failed).append(rig)
    parti_failed = [s for s in sorted(partis_needed)
                    if not stage_particle(s, fx_dir, force)]
    # Static guard: a converted effect whose longest animation is ~0 would
    # render as a frozen sticker over the character — drop it like a failure.
    # (Spine rigs only — particles animate by simulation, not keyframes.)
    static = [r for r in staged if staged_rig_duration(fx_dir, r) < MIN_FX_DURATION]
    dropped = set(failed) | set(static) | set(parti_failed)
    if dropped:
        for anim, cues in list(anims_out.items()):
            kept = []
            for c in cues:
                if "spawn" in c:
                    c["spawn"]["prims"] = [p for p in c["spawn"]["prims"]
                                           if prim_key(p) not in dropped]
                    if not c["spawn"]["prims"]:
                        continue
                kept.append(c)
            if kept:
                anims_out[anim] = kept
            else:
                del anims_out[anim]
    # remove staged files that no surviving cue references (covers both this
    # run's drops and leftovers from earlier runs with older filter rules)
    used = {prim_key(p) for cues in anims_out.values() for c in cues
            if "spawn" in c for p in c["spawn"]["prims"]}
    keep_names: set[str] = set()
    for k in used:
        if k in partis_needed:
            keep_names.add(f"{k}.particle.json")
            for em in (load_particle(k) or []):
                keep_names.add(Path(em.get("textureFileName", "")).stem + ".png")
        else:
            keep_names.update((f"{k}.json", f"{k}.atlas", f"{k}.png"))
    for f in fx_dir.iterdir():
        if f.name == "cues.json" or not f.is_file():
            continue
        if f.name not in keep_names:
            f.unlink(missing_ok=True)

    if not anims_out:
        # nothing ships for this unit — remove the whole fx dir (incl. files
        # left behind by earlier staging runs with older filter rules)
        import shutil
        shutil.rmtree(fx_dir, ignore_errors=True)
        print(f"[skip] {cslug} ({stem}): no animated spine FX survive the filters"
              + (f" (static: {', '.join(static[:4])})" if static else ""))
        return False

    # Extend the schedule's end over hold-period effect tails (Ras's hits land
    # 2.4-3.7 s into a 1.5 s animation; Estelle's cinematic scenes run seconds
    # past her 0.2 s wind-up) and past the last cut-in splice point.
    if s3:
        end = s3["end"]
        for t_ms, prims in stg_tails:
            for p in prims:
                if prim_key(p) not in used:
                    continue
                dur = (particle_duration(load_particle(p["particle"]) or [],
                                         p.get("lifeTime"))
                       if "particle" in p
                       else staged_rig_duration(fx_dir, p["rig"]))
                if dur is None:
                    # a forever emitter: the skill's end removes it, so it
                    # sets no end of its own
                    continue
                tail = (p.get("delay", 0) or 0) * 1000.0 + dur * 1000.0
                end = max(end, t_ms + tail)
        for c in s3["cutins"]:
            end = max(end, c["t"])
        # END TRIM: when the authored field-restore lands AFTER the character
        # has finished animating (estelle: fieldback 6398 vs a 0.2s wind-up),
        # everything past the restore is a frozen combat model — in-game the
        # unit just returns to idle there. End the clip at the restore beat.
        # Units whose character keeps acting after the restore (ravi's axe
        # catch, doris's on-field tail) are untouched.
        fb = s3.get("fieldback")
        if fb is not None:
            ca = char_data.get("animations", {})
            last_seg_end = max(
                (s["t"] + anim_max_time(ca.get(s["anim"], {})) * 1000.0
                 for s in s3["segments"] if not s.get("pre")), default=0.0)
            if fb >= last_seg_end - 1:
                end = max(fb, max((c["t"] for c in s3["cutins"]), default=0))
        if round(end) != s3["end"]:
            s3["end"] = round(end)
            s3_path.write_text(json.dumps(s3, separators=(",", ":")), encoding="utf-8")

    cues_payload: dict = {"anims": anims_out}
    if s3 and s3.get("cutaway"):
        cues_payload["cutaway"] = True
        if s3.get("cutaway_t"):
            cues_payload["cutaway_t"] = s3["cutaway_t"]
        if s3.get("cinecam"):
            cues_payload["cinecam"] = True
    (fx_dir / "cues.json").write_text(
        json.dumps(cues_payload, separators=(",", ":")),
        encoding="utf-8")
    n_parti = sum(1 for k in used if k in partis_needed)
    print(f"[ok] {cslug} ({stem}): {n_cues} cues, {len(used) - n_parti} fx rigs"
          + (f", {n_parti} particle systems" if n_parti else "")
          + (f", {len(failed)} FAILED ({', '.join(failed[:4])})" if failed else "")
          + (f", {len(parti_failed)} particle-FAILED" if parti_failed else "")
          + (f", {len(static)} static-dropped" if static else ""))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pairs", nargs="*", default=[],
                    help="stem:cslug pairs, e.g. abigail:c1144")
    ap.add_argument("--all", action="store_true",
                    help="every has_combat unit via model_map_from_db + staged dirs")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    pairs: list[tuple[str, str]] = []
    for p in args.pairs:
        stem, _, cslug = p.partition(":")
        if not cslug:
            ap.error(f"bad pair {p!r}, want stem:cslug")
        pairs.append((stem, cslug))

    if args.all:
        # reuse the combat staging map: every staged combat dir whose rig stem
        # we can recover from the DB model map (cslug -> stem)
        mm = json.loads((REPO / "data_external" / "model_map_from_db.json")
                        .read_text(encoding="utf-8"))
        for cslug_dir in sorted(SITE_ASSETS.glob("*/combat")):
            cslug = cslug_dir.parent.name
            stem = mm.get(cslug)
            # no .timeline requirement — convention cues (TASKS #60) can
            # cover units without one
            if stem:
                pairs.append((stem, cslug))

    if not pairs:
        ap.error("nothing to do: pass --pairs or --all")

    done = sum(stage_unit(stem, cslug, args.force) for stem, cslug in pairs)
    print(f"done: {done}/{len(pairs)} units staged")


if __name__ == "__main__":
    main()
