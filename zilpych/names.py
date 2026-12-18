"""Identifier management for the generated Inform 6 source.

Inform 6 identifiers are case-insensitive, limited to 32 characters and must not
collide with Inform keywords.  ``Symbols`` hands out unique identifiers and
remembers which ZIL / Python name each one came from.
"""

from __future__ import annotations

import hashlib
import re

MAX_IDENT = 32

# Inform 6 keywords, built-in functions/variables and the four metaclass objects.
# Compared case-insensitively.
RESERVED = {
    w.lower()
    for w in """
    abbreviate array attribute class constant default dictionary end endif extend
    fake_action global ifdef ifndef ifnot ifv3 ifv5 iftrue iffalse import include link
    lowstring message nearby object property release replace serial switches statusline
    stub system_file trace undef verb version zcharacter origsource
    box break continue do else font for give if inversion jump move new_line objectloop
    print print_ret quit read remove restore return rfalse rtrue save spaces string
    style switch until while to from with has hasnt in notin ofclass provides or
    private common individual additive meta only first last before after  bold roman
    reverse underline fixed on off
    parent child children sibling elder eldest younger youngest random metaclass
    indirect self sender sw__var sp true false nothing name routine
    inform number noun held multi multiheld multiexcept multiinside creature special
    topic scope reverse
    """.split()
}

_BAD = re.compile(r"[^A-Za-z0-9_]")


def sanitize(name: str) -> str:
    """Turn an arbitrary string into a legal Inform identifier body."""
    out = _BAD.sub("_", name)
    if not out or out[0].isdigit():
        out = "_" + out
    return out


class Symbols:
    """Allocates unique Inform identifiers."""

    def __init__(self) -> None:
        self.taken: dict[str, str] = {}      # lower-case identifier -> owner description
        self.table: dict[tuple[str, str], str] = {}  # (kind, key) -> identifier

    def exact(self, ident: str, owner: str) -> str:
        """Claim a fixed identifier (runtime helpers).  It must be free."""
        low = ident.lower()
        if low in self.taken or low in RESERVED:
            raise ValueError(f"identifier {ident!r} already taken by {self.taken.get(low)}")
        self.taken[low] = owner
        return ident

    def get(self, kind: str, key: str, base: str | None = None, prefix: str = "") -> str:
        """Return the identifier for (kind, key), allocating it on first use."""
        k = (kind, key)
        if k in self.table:
            return self.table[k]
        ident = self._fit(prefix + sanitize(base if base is not None else key))
        cand = ident
        n = 1
        while cand.lower() in self.taken or cand.lower() in RESERVED:
            n += 1
            suffix = "_" if n == 2 else f"_{n - 1}"
            cand = ident[: MAX_IDENT - len(suffix)] + suffix
        self.taken[cand.lower()] = f"{kind}:{key}"
        self.table[k] = cand
        return cand

    def _fit(self, ident: str) -> str:
        if len(ident) <= MAX_IDENT:
            return ident
        digest = hashlib.md5(ident.encode()).hexdigest()[:4]
        return ident[: MAX_IDENT - 5] + "_" + digest

    def lookup(self, kind: str, key: str) -> str | None:
        return self.table.get((kind, key))

