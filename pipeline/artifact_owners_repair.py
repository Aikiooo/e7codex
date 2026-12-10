"""Repair data_external/artifact_owners.json — drop cross-class links + known fixes.

Epic Seven exclusive artifacts share the hero's class. A unit→art pair whose
roles disagree (Kayron/assassin → Celestine/manauser) is always wrong and usually
comes from CeciliaBot covenant timelines that co-listed unrelated “new” items.

Usage:
  python pipeline/artifact_owners_repair.py           # rewrite owners file
  python pipeline/artifact_owners_repair.py --dry-run # report only

After repair, re-run `python pipeline/build_index.py` (or sync_pack) so units.json /
artifacts.json pick up signature_artifacts / owner_units.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data_external"
OWNERS = DATA / "artifact_owners.json"
UNITS = ROOT / "site" / "data" / "units.json"
ARTS = ROOT / "site" / "data" / "artifacts.json"
ARTS_DB = DATA / "artifacts_from_db.json"
HEROES = DATA / "HeroDatabase.json"

# Hand-curated exclusive pairs (unit base → art). Always applied after role scrub.
# Keep in sync with known community exclusives when bootstrap is wrong/missing.
KNOWN_EXCLUSIVES: dict[str, str] = {
    "c1023": "art0109",  # Kayron — Shepherd of the Hollow (was wrongly Celestine)
    "c1076": "art0032",  # Diene — Celestine (was wrongly Noble Oath)
}

_ROLE_NORM = {
    "soul-weaver": "manauser",
    "manauser": "manauser",
    "thief": "assassin",
    "assassin": "assassin",
    "warrior": "warrior",
    "knight": "knight",
    "ranger": "ranger",
    "mage": "mage",
}


def _norm(r: str | None) -> str | None:
    if not r:
        return None
    return _ROLE_NORM.get(r.lower(), r.lower())


def load_unit_roles() -> dict[str, tuple[str, str]]:
    """c#### → (display_name, norm_role)."""
    out: dict[str, tuple[str, str]] = {}
    if HEROES.exists():
        raw = json.loads(HEROES.read_text(encoding="utf-8"))
        for _k, v in raw.items():
            if not isinstance(v, dict):
                continue
            cid = (v.get("id") or "").lower()
            m = re.match(r"^(c\d{4})", cid)
            if not m:
                continue
            bare = m.group(1)
            role = _norm(v.get("role") or v.get("class"))
            name = v.get("name") or bare
            if role and (bare not in out or not out[bare][1]):
                out[bare] = (name, role)
    if UNITS.exists():
        for u in json.loads(UNITS.read_text(encoding="utf-8")):
            if u.get("kind") != "unit":
                continue
            base = (u.get("base_id") or u.get("id") or "").lower()
            m = re.match(r"^(c\d{4})", base)
            bare = m.group(1) if m else base
            role = _norm(u.get("role"))
            name = u.get("hero_name") or u.get("name") or bare
            if role and (bare not in out or not out[bare][1]):
                out[bare] = (name, role)
            elif bare not in out:
                out[bare] = (name, role or "")
    return out


def load_art_roles() -> dict[str, tuple[str, str]]:
    """art#### → (name, norm_role)."""
    out: dict[str, tuple[str, str]] = {}
    if ARTS_DB.exists():
        raw = json.loads(ARTS_DB.read_text(encoding="utf-8"))
        items = raw.values() if isinstance(raw, dict) else raw
        for a in items:
            if not isinstance(a, dict):
                continue
            aid = (a.get("id") or "").lower()
            if not aid.startswith("art"):
                continue
            out[aid] = (a.get("name") or aid, _norm(a.get("role")) or "")
    if ARTS.exists():
        for a in json.loads(ARTS.read_text(encoding="utf-8")):
            aid = (a.get("id") or "").lower()
            if not aid:
                continue
            name = a.get("name") or aid
            role = _norm(a.get("role")) or (out.get(aid) or ("", ""))[1]
            out[aid] = (name, role or "")
    return out


def rebuild_maps(
    unit_to_arts: dict[str, list[str]],
    pairs: list[dict],
) -> tuple[dict[str, list[str]], dict[str, str], list[dict]]:
    """Rebuild art_to_unit (first unit wins) and drop empty unit keys."""
    art_to_unit: dict[str, str] = {}
    clean_u2a: dict[str, list[str]] = {}
    clean_pairs: list[dict] = []
    seen_pair: set[tuple[str, str]] = set()

    # Prefer known exclusives first so they own the art slot.
    ordered_units = list(KNOWN_EXCLUSIVES.keys()) + [
        c for c in sorted(unit_to_arts) if c not in KNOWN_EXCLUSIVES
    ]
    for cid in ordered_units:
        aids = unit_to_arts.get(cid) or []
        kept: list[str] = []
        for aid in aids:
            if aid not in art_to_unit:
                art_to_unit[aid] = cid
            if art_to_unit[aid] == cid and aid not in kept:
                kept.append(aid)
        if kept:
            clean_u2a[cid] = kept

    for p in pairs:
        if not isinstance(p, dict):
            continue
        aid = str(p.get("art") or "").lower()
        cid = str(p.get("unit") or "").lower()
        if not aid or not cid:
            continue
        if art_to_unit.get(aid) != cid:
            continue
        key = (aid, cid)
        if key in seen_pair:
            continue
        seen_pair.add(key)
        clean_pairs.append(p)

    return clean_u2a, art_to_unit, clean_pairs


def repair(*, dry_run: bool = False) -> int:
    if not OWNERS.exists():
        print(f"missing {OWNERS}", file=sys.stderr)
        return 1

    owners = json.loads(OWNERS.read_text(encoding="utf-8"))
    unit_to_arts: dict[str, list[str]] = {
        str(k).lower(): [str(a).lower() for a in (v or [])]
        for k, v in (owners.get("unit_to_arts") or {}).items()
        if isinstance(v, list)
    }
    pairs: list[dict] = list(owners.get("pairs") or [])

    unit_roles = load_unit_roles()
    art_roles = load_art_roles()

    dropped: list[str] = []
    for cid, aids in list(unit_to_arts.items()):
        u_name, u_role = unit_roles.get(cid, (cid, None))
        keep: list[str] = []
        for aid in aids:
            a_name, a_role = art_roles.get(aid, (aid, None))
            if u_role and a_role and u_role != a_role:
                dropped.append(
                    f"DROP role-mismatch  {cid} {u_name} ({u_role}) "
                    f"<- {aid} {a_name} ({a_role})"
                )
                continue
            keep.append(aid)
        if keep:
            unit_to_arts[cid] = keep
        else:
            unit_to_arts.pop(cid, None)

    # Apply known exclusives (replace that unit's list with the exclusive).
    applied: list[str] = []
    for cid, aid in KNOWN_EXCLUSIVES.items():
        a_name, a_role = art_roles.get(aid, (aid, ""))
        u_name, u_role = unit_roles.get(cid, (cid, ""))
        # Steal art from any wrong previous owner.
        for other, aids in list(unit_to_arts.items()):
            if other == cid:
                continue
            if aid in aids:
                unit_to_arts[other] = [x for x in aids if x != aid]
                if not unit_to_arts[other]:
                    unit_to_arts.pop(other, None)
                dropped.append(
                    f"STEAL {aid} {a_name} from {other} → {cid} {u_name}"
                )
        prev = unit_to_arts.get(cid) or []
        if prev != [aid]:
            applied.append(
                f"SET  {cid} {u_name} ({u_role}) -> {aid} {a_name} ({a_role}) "
                f"(was {prev or '[]'})"
            )
        unit_to_arts[cid] = [aid]
        pairs.append({
            "art": aid,
            "unit": cid,
            "source": "repair_known_exclusive",
            "note": f"{u_name} exclusive",
        })

    # Drop pair records that no longer match unit_to_arts.
    valid = {(cid, aid) for cid, aids in unit_to_arts.items() for aid in aids}
    pairs = [
        p for p in pairs
        if isinstance(p, dict)
        and (str(p.get("unit") or "").lower(), str(p.get("art") or "").lower()) in valid
    ]

    unit_to_arts, art_to_unit, pairs = rebuild_maps(unit_to_arts, pairs)

    print(f"role-mismatch / steal drops: {len(dropped)}")
    for line in dropped:
        print(f"  {line}")
    print(f"known exclusives applied: {len(applied)}")
    for line in applied:
        print(f"  {line}")
    print(f"result: {len(unit_to_arts)} units, {len(art_to_unit)} arts")

    # Spot-check the reported bug.
    for cid in ("c1023", "c1076"):
        print(f"  check {cid} -> {unit_to_arts.get(cid)}")
    print(f"  check art0032 owner -> {art_to_unit.get('art0032')}")
    print(f"  check art0109 owner -> {art_to_unit.get('art0109')}")

    if dry_run:
        print("dry-run — not writing")
        return 0

    src = str(owners.get("source") or "")
    if "repair_roles" not in src:
        src = (src + " + repair_roles/known_exclusives").strip(" +")
    out = {
        "source": src or "repair_roles/known_exclusives",
        "unit_to_arts": dict(sorted(unit_to_arts.items())),
        "art_to_unit": dict(sorted(art_to_unit.items())),
        "pairs": pairs,
    }
    OWNERS.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n",
                      encoding="utf-8")
    print(f"wrote {OWNERS}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    return repair(dry_run=args.dry_run)


if __name__ == "__main__":
    raise SystemExit(main())
