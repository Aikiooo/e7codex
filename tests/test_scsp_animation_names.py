"""2.1.27 converter: an animation that shares its name with a bone (c1004 Silk's 'skill3')."""
import io
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "convert" / "vendor" / "epic7_scsp2json_v1_0"))
import _epic7_scsp2json_v2_1_27 as conv  # noqa: E402

REFS = b"hash\0skill3\0skill3\0"            # one copy for the bone (5), one for the animation (12)


def header(ref):
    return io.BytesIO(struct.pack("<IfI", ref, 1.5, 40) + bytes(12))


def plausible(ref, read_refs):
    return conv._scsp_isPlausibleAnimHeader(header(ref), 0, REFS, 24, len(REFS), "hash", set(), {"skill3"}, read_refs)[0]


def test_first_pass_rejects_every_bone_name():
    assert not plausible(5, None) and not plausible(12, None)


def test_second_pass_tells_the_animation_from_the_bone_by_string_offset():
    assert not plausible(5, {5})
    assert plausible(12, {5})
