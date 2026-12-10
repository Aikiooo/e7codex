"""Slug parsing: variant suffixes, the portrait child rigs, kind prefixes,
ceciliabot kebabs."""
from __future__ import annotations

import re

from .tables import EXTRA_SUFFIX, VARIANT_SUFFIXES

# The game builds one portrait as the base rig `<id>` plus up to three child
# rigs `<id>_1`, `<id>_2`, `<id>_3`, added at the SAME origin with the same
# animation/skin/time (LuaJIT `child_portraits`, rank 1 — see
# docs/reference/portrait_children.md). The loop stops at the first missing
# index, so `_2` never exists without `_1` and `_3` never without `_2`.
MAX_PORTRAIT_CHILDREN = 3


def portrait_layers(staged: set[str]) -> dict[str, list[str]]:
    """card slug -> ordered FRONT-layer slugs (`_2`, `_3`, …).

    The site's card for such a portrait is the `_1` rig (the character; the bare
    slug is the backdrop extra — see `tables.effective_swap_map`). Its `_2`/`_3`
    siblings are drawn ABOVE it in the game, so they are emitted on the card as
    `layers[]` instead of becoming units or extras of their own.

    Mirrors the game's loop exactly: start at `_2`, stop at the first missing
    index, never past `MAX_PORTRAIT_CHILDREN`. A pair alone (X, X_1) yields
    nothing, and an `_2` without a staged `_1` card is not a layer.
    """
    out: dict[str, list[str]] = {}
    for slug in staged:
        if not (slug.endswith(EXTRA_SUFFIX) and len(slug) > len(EXTRA_SUFFIX)):
            continue
        base = slug[: -len(EXTRA_SUFFIX)]
        if base not in staged:
            continue
        layers: list[str] = []
        for i in range(2, MAX_PORTRAIT_CHILDREN + 1):
            child = f"{base}_{i}"
            if child not in staged:
                break
            layers.append(child)
        if layers:
            out[slug] = layers
    return out


def split_variant(slug: str) -> tuple[str, str, bool]:
    """Return (base_id, suffix, is_extra).

    If the slug ends with `_1` we peel that first and mark `is_extra=True`;
    the bare slug then goes through the regular variant match. This lets
    `c1046_s02_1` resolve to (c1046, '_s02', True) — same variant key as
    `c1046_s02` but flagged so the caller can attach it as an extra rig
    rather than a separate unit/tab.
    """
    is_extra = False
    bare = slug
    if slug.endswith(EXTRA_SUFFIX) and len(slug) > len(EXTRA_SUFFIX):
        bare = slug[:-len(EXTRA_SUFFIX)]
        is_extra = True
    for suf in VARIANT_SUFFIXES:
        if bare.endswith(suf) and len(bare) > len(suf):
            return bare[:-len(suf)], suf, is_extra
    return bare, "", is_extra


def kind_of(slug: str) -> str:
    if slug.startswith("npc"):      return "npc"
    if slug.startswith("pet"):      return "pet"
    if slug.startswith("af"):       return "artifact"
    if re.match(r"^m\d", slug):     return "monster"
    if re.match(r"^d\d", slug):     return "monster"
    if re.match(r"^s\d", slug):     return "special"
    if re.match(r"^c\d", slug):     return "unit"
    return "other"


def kebab(s: str) -> str:
    """Make a name into a ceciliabot-style URL slug: 'Lionheart Cermia' ->
    'lionheart-cermia', "A Little Queen's Huge Crown" -> 'a-little-queens-huge-crown',
    'Air-to-Surface Missile: MISHA' -> 'airtosurface-missile-misha'. Matches
    ceciliabot's convention: punctuation (apostrophes, colons, intra-word hyphens)
    is DROPPED IN PLACE, not turned into a separator — only whitespace becomes a
    hyphen. Used to synthesise a slug when the community snapshot has none yet."""
    s = s.lower()
    s = re.sub(r"[^a-z0-9\s]", "", s)    # drop punctuation in place: queen's -> queens
    return re.sub(r"\s+", "-", s.strip())
