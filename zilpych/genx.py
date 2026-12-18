"""Glulx back end.

Unlike the V3 back end, the Glulx story does not use Inform objects, properties or arrays for ZIL data.  The ZIL
"memory" (tables, property blocks, vocabulary, dictionary) is laid out here, in Python, as one byte image
(``zr_mem``) with the same 16-bit cell layout the Z-machine has, and ``ZilGlulx.h`` reads and writes it.  Routines,
strings and dictionary words appear in 16-bit cells as small handles / image offsets.
"""

from __future__ import annotations

import ast

from .emit_code import RoutineCompiler, TranslateError, inform_string
from .gen import PS_CONSTS, SEPARATORS, Generator
from .split import module_sections

FIRST_CODE = {64: 3, 16: 1, 32: 2, 8: 0}
GHELPERS = ["zr_Nth", "zr_PrintZ",
    "zr_mem", "zr_pt", "zr_par", "zr_chi", "zr_sib", "zr_att", "zr_on", "zr_an", "zr_ss", "zr_dtxt", "zr_rt", "zr_bit",
    "zr_ev", "zr_lb", "zr_win", "zr_empty", "zr_Intbl", "zr_Input", "zr_Restart", "zr_capbuf", "zr_capstr", "zr_capt", "zr_up", "zr_Screen", "zr_Clear", "zr_Curset", "zr_Erase", "zr_SetOut", "zr_UPut", "zr_UFlush", "zr_RowFill", "zr_ShowUpper", "zr_us", "zr_uex", "zr_ubuf", "zr_rb", "zr_pk", "zr_pkn", "zr_pki", "zr_ustr", "zr_ur", "zr_uc", "zr_udirty", "ZR_UROWS", "ZR_UCOLS", "zr_FindP", "zr_Ap", "zr_PrintS", "zr_PrintB", "zr_Lookup", "zr_Read", "zr_OpenWin",
    "ZR_SIG", "ZR_ESZ", "ZR_PSO", "ZR_PSA", "ZR_PACT", "ZR_NOBJ", "ZR_ATTB", "ZR_DICT", "ZR_DN", "ZR_PSIZE", "ZR_NRT", "ZR_NSTR",
]


class GlulxGenerator(Generator):
    glulx = True
    extra_helpers = GHELPERS
    max_common = 10 ** 6

    def __init__(self, game, trace=False, det_random=False, lint=False):
        super().__init__(game, trace, det_random, lint=lint)
        self.individual = ()
        self.dict_truncated: list[tuple[str, int, int]] = []
        self.img_sections: dict[str, int] = {}
        self.var_global_count = 0
        self.img = bytearray(64)            # offset 0..63 reserved (Z-machine header area)
        self.img[2:4] = (88).to_bytes(2, "big")   # release number (header word 1)
        self.img[18:24] = b"840726"               # serial number
        self.img[32], self.img[33] = 25, 80       # screen height / width in the header (Trinity checks GETB 0 33)
        self.dpatch: list[tuple[int, int]] = []
        self.strs: list[str] = []
        self.str_ix: dict[str, int] = {}
        self.dwords: list[str] = []
        self.dix: dict[str, int] = {}
        self.rhand = {n: i + 1 for i, n in enumerate(game.routines)}
        self.objnum = {o.py_name: i + 1 for i, o in enumerate(game.objects)}
        self.tbl_addr: dict[str, int] = {}
        self.init_sets: dict[str, int] = {}
        self.active: set[str] = set()
        self.const_addr: dict[str, int] = {}   # VERBS, PREPOSITIONS, ...
        self.wide = False                       # exits hold rooms as words (UEXIT = 2), Trinity/AMFV
        self.sig = 6                            # significant characters of a dictionary word (9 from V4 on)
        self.pslen = 4                          # bytes of text before the data bytes of a dictionary entry

    # -------------------------------------------------------------- handles
    def str_h(self, text: str) -> int:
        if text not in self.str_ix:
            self.strs.append(text)
            self.str_ix[text] = len(self.strs)
        return self.str_ix[text]

    def widx(self, text) -> int:
        text = str(text)
        key = SEPARATORS.get(text, text).lower()[: self.sig]
        if key not in self.dix:
            self.dix[key] = len(self.dwords)
            self.dwords.append(key)
        return self.dix[key]

    def word(self, text: str) -> str:
        # replaced by the final signed 16-bit address once the image is laid out (16-bit cells are signed)
        return f"@W{self.widx(text)}@"

    def rh_ident(self, name: str) -> str:
        return self.symbols.get("rh", name, prefix="rh_")

    def ref(self, name: str, store: bool = False) -> str:
        r = super().ref(name, store)
        if self.kinds.get(name) == "routine":
            return self.rh_ident(name)
        return r

    def attr_ident(self, name: str) -> str:
        return super().attr_ident(name)

    # ------------------------------------------------------------ evaluation
    def num(self, name: str) -> int:
        k = self.kinds.get(name)
        if k == "object":
            return self.objnum[name]
        if k == "routine":
            return self.rhand[name]
        if name in self.const_addr:
            return self.const_addr[name]
        if k == "const":
            kind, v = self.val(self.game.globals[name].expr, name)
            if isinstance(v, tuple):
                raise TranslateError(f"constant {name} is a dictionary word")
            return v
        raise TranslateError(f"ZG.{name} has no compile-time value")

    def val(self, node, owner: str):
        """('w'|'b', int | ('d', dictionary index)) for a table item."""
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "STRING"
                and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args)):
            node = ast.Constant("".join(a.value for a in node.args))
        if isinstance(node, ast.Constant):
            v = node.value
            if v is None or v is False:
                return ("w", 0)
            if v is True:
                return ("w", 1)
            if isinstance(v, int):
                return ("w", v)
            if isinstance(v, str):
                if v in self.dir_names and v in self.props:
                    return ("w", self.pnum[v])
                return ("w", self.str_h(v))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            return ("w", -node.operand.value)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
            name = node.attr
            if name in self.table_exprs:
                return ("w", self.table_array(name))
            if self.kinds.get(name) == "var":
                if name in self.init_sets:                  # compile-time value set by <SETG name v>
                    return ("w", self.init_sets[name])
                late = self.late_value(name)
                if late is not None:
                    return ("w", late)
                raise TranslateError(f"table item references variable ZG.{name}")
            return ("w", self.num(name))
        if isinstance(node, ast.BinOp):
            a, b = self.val(node.left, owner)[1], self.val(node.right, owner)[1]
            if isinstance(a, tuple) or isinstance(b, tuple):
                raise TranslateError("arithmetic on a dictionary word")
            ops = {ast.Add: lambda: a + b, ast.Sub: lambda: a - b, ast.Mult: lambda: a * b,
                   ast.FloorDiv: lambda: int(a / b), ast.Mod: lambda: a - b * int(a / b),
                   ast.BitOr: lambda: a | b, ast.BitAnd: lambda: a & b, ast.BitXor: lambda: a ^ b}
            if type(node.op) not in ops:
                raise TranslateError(f"unsupported table arithmetic {ast.unparse(node)[:70]}")
            return ("w", ops[type(node.op)]())
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_set"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "ZG"):
            r = self.val(node.args[1], owner)           # <SETG X v> inside an initialiser: X starts with v
            tgt = node.args[0].value
            self.init_sets[tgt] = r[1]
            if tgt not in self.idents:
                self.ref(tgt)                              # undeclared: becomes a global
            return r
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            if fn == "TBYTE":
                return ("b", self.val(node.args[0], owner)[1])
            if fn in ("TABLE", "LTABLE", "PTABLE", "PLTABLE", "ITABLE"):
                self._nest = getattr(self, "_nest", 0) + 1
                return ("w", self.table_from_call(f"{owner}_{self._nest}", node))
            if fn == "PSEUDO":
                import importlib

                vocab = importlib.import_module("zilrt.vocab")
                entries = [ast.literal_eval(e) for e in node.args]
                try:
                    self.game.zr.PSEUDO(*entries)        # registers the nouns/adjectives with their parts of speech
                except Exception:  # noqa: BLE001
                    pass
                two = not self.game.ctx.dictionary.pseudo_triples
                cells = []
                for adj, noun, routine in entries:
                    a = ("w", ("d", self.widx(adj))) if adj else ("w", 0)
                    n = ("w", ("d", self.widx(noun)))
                    if two:
                        cells += [a, n]
                    else:
                        cells += [n, a, ("w", self.rhand.get(vocab._identifier(routine), 0))]
                return ("w", self.alloc([("w", len(cells))] + cells))
            if fn == "ASCII" and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                return ("w", ord(node.args[0].value[0]))
            if fn == "VOC":
                args = [ast.literal_eval(a) for a in node.args]
                word = self.game.zr.VOC(*args)                 # registers the word and its part of speech
                return ("w", ("d", self.widx(str(word))))
            if fn == "WORD":
                return ("w", ("d", self.widx(node.args[0].value)))
            if fn == "Flag":
                return ("w", self.anum[node.args[0].value.replace("-", "_")])
            if fn == "SYMBOL":
                return ("w", int(self.symbol(node.args[0].value)))
        raise TranslateError(f"unsupported table item {ast.unparse(node)[:70]}")

    def late_value(self, name: str):
        """Object number a global holds once the start-up routine has run, for a table that the Python runtime
        builds lazily (Cutthroats: CHARACTER-TABLE holds ,PLAYER, set once by `ZG.WINNER = ZG.ADVENTURER; ZG.PLAYER = ZG.WINNER`).
        Needs exactly one assignment to `name`, from a variable that the same routine has just set to an object."""
        sets: dict[str, list] = {}
        for rname, r in self.game.routines.items():
            body = getattr(r, "node", None)
            if body is None:
                continue
            for n in ast.walk(body):
                if (isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Attribute)
                        and isinstance(n.targets[0].value, ast.Name) and n.targets[0].value.id == "ZG"):
                    sets.setdefault(n.targets[0].attr, []).append((rname, n))
        mine = sets.get(name, [])

        def obj_of(v):
            return v.attr if isinstance(v, ast.Attribute) and self.kinds.get(v.attr) == "object" else None
        if len(mine) != 1:
            return None
        rname, asg = mine[0]
        o = obj_of(asg.value)
        if o is not None:
            return self.objnum[o]
        if isinstance(asg.value, ast.Attribute):
            src = asg.value.attr
            for rn, a in sets.get(src, []):
                if rn == rname and a.lineno < asg.lineno and obj_of(a.value) is not None:
                    return self.objnum[obj_of(a.value)]
        return None

    def alloc(self, cells) -> int:
        addr = len(self.img)
        for k, v in cells:
            if k == "b":
                self.img.append(v & 255)
            elif isinstance(v, tuple):
                self.dpatch.append((len(self.img), v[1]))
                self.img += b"\0\0"
            else:
                self.img += bytes([(v >> 8) & 255, v & 255])
        return addr

    def table_array(self, gname: str) -> int:
        if gname in self.tbl_addr:
            return self.tbl_addr[gname]
        if gname in self.active:
            raise TranslateError(f"table {gname} refers to itself")
        self.active.add(gname)
        addr = self.table_from_call(gname, self.table_exprs[gname])
        self.active.discard(gname)
        self.tbl_addr[gname] = addr
        return addr

    def table_from_call(self, owner: str, node: ast.Call) -> int:
        fn = node.func.id
        items = list(node.args)
        flags: set[str] = set()
        if fn == "ITABLE":
            spec = None
            if items and isinstance(items[0], ast.Constant) and isinstance(items[0].value, str):
                spec = items.pop(0).value
            count = self.const_int(items.pop(0))
            if items and isinstance(items[0], ast.Tuple):
                flags |= {e.value for e in items.pop(0).elts}
            pattern = items
            byte = "BYTE" in flags
            if "LEXV" in flags:
                return self.alloc([("b", count), ("b", 0)] + [("b", 0)] * (4 * count))
            if spec in ("BYTE", "WORD"):
                if spec == "BYTE":
                    return self.alloc([("b", count)] + [("b", 0)] * count)
                return self.alloc([("w", count)] + [("w", 0)] * count)
            if pattern and not (len(pattern) == 1 and isinstance(pattern[0], ast.Constant) and pattern[0].value in (0, False, None)):
                cells = [self.val(p, owner) for p in pattern] * count
                return self.alloc(cells)
            n = count + (1 if "LENGTH" in flags else 0)
            first = [("b" if byte else "w", count)] if "LENGTH" in flags else []
            return self.alloc(first + [("b" if byte else "w", 0)] * count)
        if items and isinstance(items[0], ast.Tuple) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in items[0].elts):
            flags |= {e.value for e in items.pop(0).elts}
        if "STRING" in flags:                       # string items become ASCII bytes; the table is a byte table
            flags.add("BYTE")
            items = [ast.Constant(ord(ch)) if False else x for x in items]
            expanded = []
            for it in items:
                if isinstance(it, ast.Constant) and isinstance(it.value, str):
                    expanded += [ast.Constant(ord(ch)) for ch in it.value]
                else:
                    expanded.append(it)
            items = expanded
        cells = [self.val(i, owner) for i in items]
        byte = "BYTE" in flags
        if byte:
            cells = [("b", v) for _k, v in cells]
        if fn in ("LTABLE", "PLTABLE") or "LENGTH" in flags:
            cells = [("b" if byte else "w", len(items))] + cells
        return self.alloc(cells)

    def vtext(self, v) -> str:
        if isinstance(v, tuple):
            return f"@W{v[1]}@"
        return str(v) if v >= 0 else f"({v})"

    # --------------------------------------------------------------- objects
    def exit_data(self, owner: str, v):
        """(PTSIZE, cells) of an exit, laid out like zilrt._encode_exit (narrow: room = 1 byte; wide: room = 1 word)."""
        wide = self.wide
        room_cell = (lambda r: ("w", r)) if wide else (lambda r: ("b", r))
        if isinstance(v, ast.Tuple) and len(v.elts) == 2 and isinstance(v.elts[0], ast.Constant) and v.elts[0].value == "SORRY":
            v = v.elts[1]                                   # (NE SORRY "...") is a plain NEXIT
        elif (isinstance(v, ast.Tuple) and v.elts and isinstance(v.elts[0], ast.Constant) and isinstance(v.elts[0].value, str)
              and v.elts[0].value not in ("PER", "TO", "SORRY")):
            self.errors.append(f"note: object {owner}: exit {v.elts[1:] and ast.unparse(v.elts[1])} after the message is ignored (NEXIT)")
            v = v.elts[0]                                   # ("message" CR): a misspelt NEXIT in the original
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            cells = [("w", self.str_h(v.value))] + ([("b", 0)] if wide else [])
            return len(cells) * 0 + (3 if wide else 2), cells
        elts = [e.value if isinstance(e, ast.Constant) else e for e in v.elts]
        if elts[0] == "PER":
            fn = ("w", self.num(elts[1].attr))
            return (4, [fn, ("b", 0), ("b", 0)]) if wide else (3, [fn, ("b", 0)])
        if elts[0] == "TO":
            room = self.num(elts[1].attr)
            rest = elts[2:]
            if not rest:
                return (2, [room_cell(room)]) if wide else (1, [room_cell(room)])
            msg = 0
            if "ELSE" in rest:
                m = rest[rest.index("ELSE") + 1]
                msg = self.str_h(m) if isinstance(m, str) else 0
            if "IS" in rest:                                # door exit: (TO room IF door IS OPEN [ELSE msg])
                door = self.num(rest[1])
                if wide:
                    return 6, [room_cell(room), ("w", door), ("w", msg)]
                return 5, [room_cell(room), ("b", door), ("w", msg), ("b", 0)]
            flag = rest[1]                                  # conditional exit: (TO room IF flag [ELSE msg])
            if flag not in self.cexit_flags:
                self.cexit_flags.append(flag)
            idx = self.cexit_flags.index(flag) + 1
            if wide:
                return 5, [room_cell(room), ("w", msg), ("b", idx)]
            return 4, [room_cell(room), ("b", idx), ("w", msg)]
        raise TranslateError(f"exit shape {elts}")

    def prop_data(self, o, k: str, v):
        """(ptsize, cells) of one property of an object."""
        ident = o.py_name
        if (k not in self.dir_names and isinstance(v, ast.Tuple) and len(v.elts) == 2 and all(isinstance(e, ast.Constant) for e in v.elts)
                and v.elts[1].value == "CR" and isinstance(v.elts[0].value, str) and " " in v.elts[0].value):
            v = v.elts[0]                                   # ("text" CR): a stray CR after a description string (Hollywood Hijinx LDESC)
        if k in self.dir_names and (isinstance(v, ast.Tuple) or (isinstance(v, ast.Constant) and isinstance(v.value, str))):
            return self.exit_data(ident, v)                 # an ordinary value (e.g. Cutthroats' price in (NORTH 1)) is a plain property
        elts = v.elts if isinstance(v, ast.Tuple) else [v]
        if k == "GLOBAL":
            def gnum(e):
                name = e.attr if isinstance(e, ast.Attribute) else str(e.value).replace("-", "_")
                if self.kinds.get(name) != "object":        # an undefined atom in the original (Python keeps the bare string)
                    self.errors.append(f"note: object {ident}: GLOBAL {name} is not an object (written as 0)")
                    return 0
                return self.num(name)
            if self.wide:
                cells = [("w", gnum(e)) for e in elts]
                return 2 * len(cells), cells
            cells = [("b", gnum(e)) for e in elts]
            return len(cells), cells
        if k == "ADJECTIVE" and self.wide:
            cells = [("w", ("d", self.widx(e.value))) for e in elts]
            return 2 * len(cells), cells
        if k == "ADJECTIVE":
            ids = self.game.ctx.dictionary.adjective_ids
            cells = []
            for e in elts:
                key = e.value[: self.sig].lower()
                if key not in ids:
                    raise TranslateError(f"adjective {e.value} has no number")
                cells.append(("b", ids[key]))
            return len(cells), cells
        if k == "SYNONYM":
            cells = [("w", ("d", self.widx(e.value))) for e in elts]
            return 2 * len(cells), cells
        if k == "PSEUDO":
            cells = []
            for e in elts:
                cells.append(("w", ("d", self.widx(e.value))) if isinstance(e, ast.Constant) else ("w", self.num(e.attr)))
            return 2 * len(cells), cells
        if k == "VTYPE" and isinstance(v, ast.Constant) and isinstance(v.value, str):
            return 2, [("w", self.anum[v.value.replace("-", "_")])]
        if isinstance(v, ast.Tuple) and v.elts and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in v.elts):
            # a list of flag names (e.g. (FLAG NARTICLEBIT INVISIBLE)): the attribute numbers, one byte each
            cells = [("b", self.anum.get(e.value.replace("-", "_"), 0)) for e in v.elts]
            return len(cells), cells
        kind, x = self.val(v, ident)
        return (1 if kind == "b" else 2), [(kind, x)]

    def object_block(self, o) -> int:
        blocks = []
        for k, v in o.props.items():
            if k in ("LOC", "DESC", "FLAGS"):
                continue
            if self.pso and o.py_name == "PSEUDO_OBJECT" and k == "ACTION":
                continue
            if k not in self.dir_names and isinstance(v, ast.Tuple) and v.elts and isinstance(v.elts[0], ast.Constant) and v.elts[0].value in ("PER", "TO"):
                if k not in self.dropped_props:
                    self.dropped_props.append(k)
                continue
            ptsize, cells = self.prop_data(o, k, v)
            n = sum(1 if c[0] == "b" else 2 for c in cells)
            blocks.append((self.pnum[k], [("b", self.pnum[k]), ("b", ptsize), ("b", n)] + cells))
        blocks.sort(key=lambda b: -b[0])
        cells = [c for _n, b in blocks for c in b] + [("b", 0)]
        return self.alloc(cells)

    # ----------------------------------------------------------------- vocab
    def vocab_image(self) -> None:
        import importlib

        ctx = self.game.ctx
        d = ctx.dictionary
        self.game.zr.SYMBOL("V?" + "TAKE")
        vocab = importlib.import_module("zilrt.vocab")
        vocab._finalize_vocabulary()
        per_verb: list[list[list[int]]] = [[] for _ in d.verb_names]
        loc_names = vocab._LOCATION_BITS
        for syntax in d.syntaxes:
            verb, preps, finds, locs, action, _pre, count = vocab._syntax_slots(syntax)
            idx = d.verb_index[verb[: self.sig].lower()]

            def locv(t):
                return sum(self.num(loc_names[n]) for n in t if n in loc_names) if t else 0

            def find(f):
                return self.anum[str(f).replace("-", "_")] if f else 0

            per_verb[idx].append([min(count, 2), vocab._prep_number(preps[0]), vocab._prep_number(preps[1]),
                                  find(finds[0]), find(finds[1]), locv(locs[0]), locv(locs[1]), vocab._action_id(action)])
        addrs = []
        for entries in per_verb:
            entries.reverse()
            body = [("b", len(entries))] + [("b", x) for e in entries for x in e]
            addrs.append(self.alloc(body))
        self.const_addr["VERBS"] = self.alloc([("w", a) for a in addrs])
        pre = [("w", len(d.prep_words))]
        for key in d.prep_words:
            pre += [("w", ("d", self.widx(key))), ("w", d.prep_numbers[key])]
        self.const_addr["PREPOSITIONS"] = self.alloc(pre)
        for gname, source in (("ACTIONS", ctx.actions.action_names), ("PREACTIONS", ctx.actions.preaction_names)):
            items = source.items() if isinstance(source, dict) else enumerate(source)
            n = len(ctx.actions.action_names)
            routines = [0] * max(n, 1)
            for num, rname in items:
                if rname:
                    py = vocab._identifier(rname)
                    if py in self.game.routines:
                        routines[num] = self.rhand[py]
            self.const_addr[gname] = self.alloc([("w", r) for r in routines])

    def dictionary_image(self) -> tuple[int, list[str]]:
        d = self.game.ctx.dictionary
        for sep in ".,\"":
            self.widx(sep)
        recs = {}
        for key, w in d.words.items():
            if not w.parts:
                continue
            self.widx(key)
            vals, kinds = [], []
            bits = [b for b in (64, 16, 32, 8) if b in w.parts]
            if len(bits) > 2 and 32 in bits:
                bits.remove(32)         # two value slots only: with three valued parts ZILCH drops the adjective's (zilrt Word.getb)
            for bit in bits:
                val = w.parts[bit]
                vals.append(self.pnum[str(val)] if bit == 16 else int(val))
                kinds.append(bit)
            recs[str(key).lower()[: self.sig]] = (sum(w.parts), vals, kinds)
        base = len(self.img)
        esz = self.pslen + 3
        for key in self.dwords:
            ps, vals, kinds = recs.get(key, (0, [], []))
            for v in vals[:2]:
                if v < 0 or v > 255:
                    self.dict_truncated.append((key, v, v & 255))
            # a value is one byte.  The only readers of an adjective number use it as a truth value (WT? with B1 <= 4), so a
            # multiple of 256 (low byte 0) is written as 1 to stay true, as it is in the Python runtime
            vals = [1 if (v > 255 and v & 255 == 0) else v for v in vals]
            b4 = ps | (FIRST_CODE[kinds[0]] if vals else 0)
            idx = (len(self.img) - base) // esz
            self.img += bytes([0x80 | (idx >> 8), idx & 255] + [0] * (self.pslen - 2)
                              + [b4, (vals[0] if len(vals) > 0 else 0) & 255, (vals[1] if len(vals) > 1 else 0) & 255])
        for off, idx in self.dpatch:
            a = base + esz * idx
            self.img[off], self.img[off + 1] = (a >> 8) & 255, a & 255
        return base, self.dwords

    # -------------------------------------------------------------------- main
    def generate_glulx(self):
        g = self.game
        self.table_exprs = {
            n: gd.expr for n, gd in g.globals.items()
            if isinstance(gd.expr, ast.Call) and isinstance(gd.expr.func, ast.Name)
            and gd.expr.func.id in ("TABLE", "LTABLE", "ITABLE", "PTABLE", "PLTABLE")
        }
        self._log(f"target=Glulx det_random={self.det_random} trace={self.trace}")
        self._log("collecting flags, properties, and vocabulary layout...")
        self.collect()
        import importlib

        self.pslen, _v1 = importlib.import_module("zilrt.vocab")._word_layout()
        self.sig = 9 if self.pslen > 4 else 6
        try:
            self.wide = int(self.game.zr.ZG.UEXIT) == 2
        except Exception:  # noqa: BLE001
            self.wide = False
        self._log(f"layout: exits={'wide' if self.wide else 'narrow'}, dict_sig={self.sig} chars, "
                  f"entry_size={self.pslen + 3}B, {len(self.flags)} flags, {len(self.props)} properties "
                  f"({len(self.dir_names)} directions)")
        # Direction properties take the top property numbers (255, 254, ...).  A parsed direction becomes PRSO, and ZIL
        # code compares PRSO with specific objects (NOT-HERE-OBJECT, ...), so the objects that routines mention most
        # get the lowest object numbers and only rarely referenced ones can share a number with a direction.
        others = [p for p in self.props if p not in self.dir_names]
        self.pnum = {p: i + 1 for i, p in enumerate(others)}
        for i, d in enumerate(self.dir_names):
            self.pnum[d] = 255 - i
        self.anum = {f: i + 1 for i, f in enumerate(self.flags)}
        from collections import Counter

        uses = Counter()
        for rd in g.routines.values():
            for x in ast.walk(rd.node):
                if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "ZG":
                    uses[x.attr] += 1
        order = sorted(range(len(g.objects)), key=lambda i: (-uses[g.objects[i].py_name], i))
        self.objnum = {g.objects[i].py_name: n + 1 for n, i in enumerate(order)}
        self.maxobj = len(g.objects)
        attb = len(self.flags) // 8 + 1
        out: list[str] = ['Release 88;\nSerial "840726";\nConstant Story "ZORK I";\n']
        # --- routines first: they collect strings and dictionary words
        self._log(f"compiling {len(g.routines)} routines...")
        code: list[tuple[str, str]] = []   # (module, text)
        failed: set[str] = set()
        for name, rd in g.routines.items():
            try:
                code.append((rd.module, RoutineCompiler(self, rd).compile()))
                if rd.defaults:
                    code.append((rd.module, self.wrapper(rd)))
            except Exception as e:  # noqa: BLE001
                failed.add(name)
                msg = str(e) if isinstance(e, TranslateError) else f"{type(e).__name__}: {e}"
                if self.unreferenced(name):
                    self.skipped_routines.append((name, msg))
                    self.errors.append(f"note: routine {name} not translated (never used at run time): {msg}")
                else:
                    self.errors.append(f"routine {name}: {msg}")
        # --- the data image
        self._log(f"laying out data image for {self.maxobj} objects, vocabulary, tables, and dictionary...")
        self.img_sections["header"] = len(self.img)
        # The parser turns PSEUDO-OBJECT into whatever the player typed: it stores the routine with PUTP ACTION, then
        # copies the noun's dictionary text over the object's short name with PUT <BACK <GETPT PSEUDO-OBJECT ACTION> 5>.
        # That name area and the ACTION value live in a special 4+1+2 byte record.
        self.pso = self.objnum.get("PSEUDO_OBJECT", 0)
        self.psa = 0
        if self.pso and "ACTION" in self.pnum:
            obj = next(o for o in g.objects if o.py_name == "PSEUDO_OBJECT")
            desc = obj.props.get("DESC")
            act = obj.props.get("ACTION")
            av = self.val(act, "PSEUDO_OBJECT")[1] if act is not None else 0
            self.psa = self.alloc([("w", self.str_h(desc.value if isinstance(desc, ast.Constant) else "pseudo")), ("w", 0),
                                   ("b", 0), ("w", av)])
        else:
            self.pso = 0
        self.img_sections["pseudo"] = len(self.img) - self.img_sections["header"]
        _p0 = len(self.img)
        pts = [0] * (self.maxobj + 1)
        for o in g.objects:
            try:
                pts[self.objnum[o.py_name]] = self.object_block(o)
            except TranslateError as e:
                self.errors.append(f"object {o.py_name}: {e}")
                pts[self.objnum[o.py_name]] = self.alloc([("b", 0)])
        self.img_sections["objects"] = len(self.img) - _p0
        _p0 = len(self.img)
        try:
            self.vocab_image()
        except TranslateError as e:
            self.errors.append(f"vocab: {e}")
        self.img_sections["vocab"] = len(self.img) - _p0
        _p0 = len(self.img)
        consts, globs = [], []
        for n, gd in g.globals.items():
            try:
                if gd.category == "const":
                    consts.append(f"Constant {self.idents[n]} = {self.vtext(self.val(gd.expr, n)[1])};")
                else:
                    e = gd.expr
                    if n in self.table_exprs:
                        v = self.table_array(n)
                    elif isinstance(e, (ast.UnaryOp, ast.Constant, ast.Attribute, ast.BinOp, ast.Call)):
                        v = self.val(e, n)[1]
                    else:
                        raise TranslateError(f"unsupported global init {n}: {ast.unparse(e)[:60]}")
                    globs.append((n, self.vtext(v)))
            except TranslateError as e:
                if self.unreferenced(n):
                    self.skipped_globals.append((n, str(e)))
                    self.errors.append(f"note: global {n} not translated (never used at run time): {e}")
                else:
                    self.errors.append(str(e))
        self.var_global_count = len(globs) + 1  # +1 for DEBUG
        self.img_sections["tables"] = len(self.img) - _p0
        for n, v in PS_CONSTS.items():
            if n not in g.globals:
                consts.append(f"Constant {self.ref(n)} = {v};")
        names, vowels = [0] * (self.maxobj + 1), [0] * (self.maxobj + 1)
        for o in g.objects:
            desc = o.props.get("DESC")
            nm = desc.value if isinstance(desc, ast.Constant) else o.zil_name
            names[self.objnum[o.py_name]] = self.str_h(nm)
            vowels[self.objnum[o.py_name]] = 1 if nm[:1].lower() in "aeiou" else 0
        _p0 = len(self.img)
        dbase, dwords = self.dictionary_image()
        self.img_sections["dictionary"] = len(self.img) - _p0
        self.dict_count = len(dwords)
        if len(self.img) > 65535:
            self.errors.append(f"data image is {len(self.img)} bytes (16-bit addresses overflow)")
        out.append("! ---- attributes / properties / objects / routines")
        for f, i in self.anum.items():
            out.append(f"Constant {self.attr_ident(f)} = {i};")
        for p, i in self.pnum.items():
            out.append(f"Constant {self.prop_ident(p)} = {i};")
        for name, i in self.objnum.items():
            out.append(f"Constant {self.idents[name]} = {i};")
        for name, i in self.rhand.items():
            out.append(f"Constant {self.rh_ident(name)} = {i};")
        for name, a in self.const_addr.items():
            out.append(f"Constant {self.idents[name]} = {a};")
        out.append(f"Constant {self.ref('LOW_DIRECTION')} = {self.pnum[self.dir_names[-1]]};")
        out.extend(consts)
        out.append("! ---- globals")
        for n, v in globs:
            out.append(f"Global {self.idents[n]} = {self.vtext(self.init_sets[n]) if n in self.init_sets else v};")
        out.append(f"Global {self.ref('DEBUG')} = 0;")
        for n in self.auto_globals:
            out.append(f"Global {self.idents[n]} = 0;")
        for n in self.extra_globals:
            out.append(f"Global {n} = 0;")
        nobj = self.maxobj
        out.append(f"Constant ZR_NOBJ = {nobj}; Constant ZR_ATTB = {attb}; Constant ZR_DICT = {dbase}; Constant ZR_DN = {len(dwords)};")
        out.append(f"Constant ZR_PSIZE = {self.pnum.get('SIZE', 0)}; Constant ZR_NRT = {len(self.rhand)}; Constant ZR_NSTR = {len(self.strs)};")
        out.append(f"Constant ZR_CENABLED = {self.num('C_ENABLED_p') if 'C_ENABLED_p' in self.kinds else 0};")
        out.append(f"Constant ZR_SIG = {self.sig}; Constant ZR_ESZ = {self.pslen + 3};")
        out.append(f"Constant ZR_PSO = {self.pso}; Constant ZR_PSA = {self.psa}; Constant ZR_PACT = {self.pnum.get('ACTION', 0)};")
        if self.det_random:
            out.append("Constant ZR_DET_RANDOM;")
        if self.trace:
            out.append("Constant ZR_TRACE;")
        out.append("! ---- data")
        out.append("Array zr_mem -> " + " ".join(map(str, self.img)) + ";")
        out.append("Array zr_pt --> " + " ".join(map(str, pts)) + ";")
        zeros = " ".join(["0"] * (nobj + 1))
        for a in ("zr_par", "zr_chi", "zr_sib"):
            out.append(f"Array {a} --> {zeros};")
        out.append("Array zr_att -> " + " ".join(["0"] * ((nobj + 1) * attb)) + ";")
        out.append("Array zr_on --> " + " ".join(map(str, names)) + ";")
        out.append("Array zr_an -> " + " ".join(map(str, vowels)) + ";")
        txt = []
        for k in dwords:
            txt += [ord(c) for c in k.ljust(self.sig, "\0")]
        out.append("Array zr_dtxt -> " + " ".join(map(str, txt)) + ";")
        # strings come last: routines and objects have already registered theirs
        out.append("Array zr_ss --> 0 " + " ".join(inform_string(s) for s in self.strs) + ";")
        out.append("Array zr_rt --> 0 " + " ".join("0" if n in failed else self.idents[n] for n in g.routines) + ";")
        out.append("Include \"ZilGlulx\";")
        out.append("! ---- routines")
        out.extend(module_sections(code))
        cases = "".join(f"        {i}: return {self.ref(f)};\n" for i, f in enumerate(self.cexit_flags, 1))
        out.append(f"[ zr_Value n;\n    switch (n) {{\n{cases}    }}\n    return 0;\n];")
        moves = []
        for o in self.creation_order():
            loc = self.loc_name(o)
            if loc is not None:
                moves.append(f"    zr_Move({self.idents[o.py_name]}, {self.idents[loc]});")
        flagsets = []
        for o in g.objects:
            fl = o.props.get("FLAGS")
            if fl is not None:
                for e in (fl.elts if isinstance(fl, ast.Tuple) else [fl]):
                    if isinstance(getattr(e, "value", None), str):
                        flagsets.append(f"    zr_Fset({self.idents[o.py_name]}, {self.attr_ident(e.value.replace('-', '_'))});")
        out.append("[ zr_Init;\n    zr_OpenWin();\n" + "\n".join(moves) + "\n" + "\n".join(flagsets) + "\n];")
        out.append(f"[ Main; zr_Init(); {self.idents['GO']}(); ];")
        import re

        def signed(m):
            a = dbase + (self.pslen + 3) * int(m.group(1))
            a = a - 65536 if a >= 32768 else a
            return str(a) if a >= 0 else f"({a})"

        meta = {"trace": self.trace_names, "glulx": True}
        return re.sub(r"@W(\d+)@", signed, "\n".join(out) + "\n"), meta

    def lint_report(self) -> list[str]:
        """Detailed build diagnostics and memory layout summary for the Glulx backend."""
        g = self.game
        lines = ["--- zilpych lint summary (Glulx) ---"]
        img_sz = len(self.img)
        pct = img_sz * 100.0 / 65535
        nglob = self.var_global_count + len(self.auto_globals) + len(self.extra_globals)
        lines.append(f"  mode         : exits={'wide' if self.wide else 'narrow'}, "
                     f"dict_sig={self.sig} chars, entry_size={self.pslen + 3}B")
        lines.append(f"  objects      : {self.maxobj} (PSEUDO_OBJECT=#{self.pso})")
        lines.append(f"  attributes   : {len(self.flags)} ({len(self.flags) // 8 + 1} bytes/obj)")
        lines.append(f"  properties   : {len(self.props)} ({len(self.dir_names)} directions, "
                     f"dir range={255 - len(self.dir_names) + 1}..255)")
        lines.append(f"  globals (var): {nglob} "
                     f"(declared={self.var_global_count}, auto={len(self.auto_globals)}, spill={len(self.extra_globals)})")
        lines.append(f"  routines     : {len(g.routines)} (default-arg wrappers={len(self.full)}, "
                     f"skipped={len(self.skipped_routines)})")
        lines.append(f"  strings/dict : {len(self.strs)} string handles, {self.dict_count} dictionary words, "
                     f"{len(self.cexit_flags)} CEXIT flags")
        sec = ", ".join(f"{k}={v}B" for k, v in self.img_sections.items())
        lines.append(f"  zr_mem image : {img_sz} / 65535 bytes ({pct:.1f}%) [{sec}]")
        if img_sz > 65535:
            lines.append(f"  LINT: zr_mem image ({img_sz}B) overflows 16-bit address space (65535B)!")
        elif img_sz > 58000:
            lines.append(f"  LINT: zr_mem image ({img_sz}B) is close to 16-bit limit (65535B)")
        min_dir = 255 - len(self.dir_names) + 1
        overlap = [name for name, num in self.objnum.items() if min_dir <= num <= 255]
        if overlap:
            sample = ", ".join(f"{n}(#{self.objnum[n]})" for n in overlap[:8])
            more = f" (+{len(overlap) - 8} more)" if len(overlap) > 8 else ""
            lines.append(f"  LINT: {len(overlap)} low-frequency object(s) overlap direction property range "
                         f"{min_dir}..255: {sample}{more}")
        if self.dict_truncated:
            sample = ", ".join(f"{w!r}({v}->{t})" for w, v, t in self.dict_truncated[:10])
            more = f" (+{len(self.dict_truncated) - 10} more)" if len(self.dict_truncated) > 10 else ""
            lines.append(f"  LINT: {len(self.dict_truncated)} dictionary value(s) >255 truncated to 1 byte: "
                         f"{sample}{more}")
        if self.undef_names:
            lines.append("  LINT: undefined bare name(s) replaced with 0: " + ", ".join(self.undef_names))
        if self.auto_globals:
            lines.append("  LINT: auto-created undeclared globals (initialized to 0): " + ", ".join(self.auto_globals))
        if self.extra_globals:
            lines.append(f"  LINT: locals spilled to globals (>15 locals, {len(self.extra_globals)}): "
                         + ", ".join(self.extra_globals))
        if self.skipped_routines:
            lines.append(f"  LINT: {len(self.skipped_routines)} unreferenced routine(s) skipped")
        if self.skipped_globals:
            lines.append(f"  LINT: {len(self.skipped_globals)} unreferenced global(s) skipped")
        return lines
