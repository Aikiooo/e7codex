"""Read node geometry from a Cocos Studio layout (`output/wnd/*.csb`, FlatBuffers).

Only what a layout question needs: each node's name, position, scale, anchor,
size and sprite file, exactly as the game's `cc.CSLoader` reads them
(CSParseBinary schema: NodeTree{classname, children, options}, WidgetOptions).
Positions are in the parent's space with y pointing up, as in cocos2d-x.
"""
from __future__ import annotations

import struct
from pathlib import Path

__all__ = ["load_nodes"]

_NAME, _POS, _SCALE, _ANCHOR, _SIZE = 0, 7, 8, 9, 11     # WidgetOptions field ids


def load_nodes(path: Path) -> list[dict]:
    """Every node of a layout, depth-first: {depth, cls, name, pos, scale, anchor, size, file}."""
    b = Path(path).read_bytes()

    def u32(o):
        return struct.unpack_from("<I", b, o)[0]

    def field(table, i):
        vt = table - struct.unpack_from("<i", b, table)[0]
        at = 4 + 2 * i
        if at >= struct.unpack_from("<H", b, vt)[0]:
            return 0
        off = struct.unpack_from("<H", b, vt + at)[0]
        return table + off if off else 0

    def ref(o):
        return o + u32(o)

    def text(o):
        if not o:
            return ""
        p = ref(o)
        return b[p + 4:p + 4 + u32(p)].decode("utf-8", "replace")

    out: list[dict] = []

    def walk(node, depth):
        cls = text(field(node, 0))
        rec = {"depth": depth, "cls": cls, "name": "", "file": ""}
        options = field(node, 2)
        if options:
            data = ref(field(ref(options), 0))
            widget = data
            if cls in ("Sprite", "ImageView"):       # {nodeOptions, fileNameData, ...}
                widget = ref(field(data, 0))
                image = field(data, 1)
                if image:
                    rec["file"] = text(field(ref(image), 0))
            if cls in ("Sprite", "ImageView", "Node"):
                rec["name"] = text(field(widget, _NAME))
                for key, i in (("pos", _POS), ("scale", _SCALE), ("anchor", _ANCHOR), ("size", _SIZE)):
                    at = field(widget, i)
                    if at:
                        rec[key] = struct.unpack_from("<2f", b, at)
        out.append(rec)
        children = field(node, 1)
        if children:
            p = ref(children)
            for k in range(u32(p)):
                walk(ref(p + 4 + 4 * k), depth + 1)

    walk(ref(field(u32(0), 3)), 0)
    return out
