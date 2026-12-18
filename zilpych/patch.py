"""Post-compile patcher: write the ZIL parts-of-speech data into the Z-machine dictionary.

Inform ORs 128 into byte 4 of every dictionary entry and only lets us set two values, so the
generated story's dictionary data bytes (4..6 of each entry) are rewritten here from the
``.json`` metadata produced by zilpych.  The header checksum is recomputed.
"""

from __future__ import annotations

import json
import sys

A0 = "abcdefghijklmnopqrstuvwxyz"
A1 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
A2 = "\x00\n0123456789.,!?_#'\"/\\-:()"
FIRST_CODE = {64: 3, 16: 1, 32: 2, 8: 0}


def decode_word(data: bytes) -> str:
    zc: list[int] = []
    for i in range(0, len(data), 2):
        w = (data[i] << 8) | data[i + 1]
        zc += [(w >> 10) & 31, (w >> 5) & 31, w & 31]
    out = []
    shift = 0
    for z in zc:
        if z == 0:
            out.append(" ")
        elif z in (4, 5):
            shift = z - 3
            continue
        elif z >= 6:
            if shift == 0:
                out.append(A0[z - 6])
            elif shift == 1:
                out.append(A1[z - 6])
            else:
                if 7 <= z <= 31:
                    out.append(A2[z - 6])
        shift = 0
    return "".join(out).rstrip()


def zkey(word: str) -> str:
    """The prefix of ``word`` that fits in 6 Z-characters (the V3 dictionary resolution)."""
    out, used = "", 0
    for ch in word.lower():
        cost = 1 if ch in A0 else 2 if ch in A2[1:] else 4
        if used + cost > 6:
            break
        out += ch
        used += cost
    return out


def patch(story_path: str, meta_path: str) -> dict:
    data = bytearray(open(story_path, "rb").read())
    meta = json.load(open(meta_path, encoding="utf-8"))
    magic = bytes([0x5A, 0x52, 0x4D, 0x45, 0x54, 0x41])
    at = bytes(data).find(magic)
    if at < 0:
        raise SystemExit("patch: metadata marker not found in story")
    propnum = {}
    for i, d in enumerate(meta["dirs"]):
        a = at + 6 + 2 * i
        propnum[d] = (data[a] << 8) | data[a + 1]
    d_addr = (data[8] << 8) | data[9]
    nsep = data[d_addr]
    elen = data[d_addr + 1 + nsep]
    count = (data[d_addr + 2 + nsep] << 8) | data[d_addr + 3 + nsep]
    base = d_addr + 4 + nsep
    words = {}
    for k, v in meta["words"].items():
        words[zkey(k)] = v
    seen = set()
    for i in range(count):
        e = base + i * elen
        key = decode_word(bytes(data[e : e + 4]))
        rec = words.get(key)
        b4 = b5 = b6 = 0
        if rec is not None:
            seen.add(key)
            vals = []
            for v in rec["vals"]:
                vals.append(propnum[v["dir"]] if "dir" in v else v["v"])
            b4 = rec["ps"]
            if rec["vals"]:
                b4 |= FIRST_CODE[rec["kinds"][0]]
            b5 = vals[0] if len(vals) > 0 else 0
            b6 = vals[1] if len(vals) > 1 else 0
        data[e + 4], data[e + 5], data[e + 6] = b4, b5, b6
    missing = sorted(set(words) - seen)
    # checksum
    length = ((data[0x1A] << 8) | data[0x1B]) * 2
    total = sum(data[0x40:length]) & 0xFFFF
    data[0x1C], data[0x1D] = total >> 8, total & 255
    open(story_path, "wb").write(bytes(data))
    return {"entries": count, "separators": bytes(data[d_addr + 1 : d_addr + 1 + nsep]).decode("latin1"), "missing": missing, "propnum": propnum}


if __name__ == "__main__":
    print(patch(sys.argv[1], sys.argv[2]))


