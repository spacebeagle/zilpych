"""ZAP assembly back end (Z-machine V3) for zilpych.

Emits a self-contained ``.zap`` file that ``zapf.exe`` assembles directly into a native
Z-machine V3 story file (``.z3``) without Inform 6's object/property/dictionary limits.
"""

from __future__ import annotations

import ast
import hashlib
import importlib
import sys

from .emit_code import TranslateError
from .emit_zap import ZapRoutineCompiler, zap_string
from .game import Game
from .gen import EXIT_CONSTS, PS_CONSTS, SEPARATORS
from .split import module_sections

FIRST_CODE = {64: 3, 16: 1, 32: 2, 8: 0}

_ZAP_RESERVED = {
    "GLOBAL", "OBJECT", "IMPURE", "VOCAB", "WORDS", "START", "STACK",
    "TRUE", "FALSE", "FLAGS2", "EXTAB", "TCHARS",
}


def _san(name: str) -> str:
    s = "".join(c if (c.isalnum() or c in "?-") else "-" for c in name)
    return s.upper() or "X"


class ZapGenerator:
    """Whole-story generator producing ZAP assembly for Z-machine V3."""

    glulx = False
    zap = True

    def __init__(self, game: Game, trace: bool = False, det_random: bool = False, lint: bool = False):
        self.game = game
        self.trace = trace
        self.det_random = det_random
        self.lint = lint
        self.trace_names: list[str] = []
        self.errors: list[str] = []
        self.taken: set[str] = set(_ZAP_RESERVED)
        self.idents: dict[str, str] = {}
        self.kinds: dict[str, str] = {}
        self.full: dict[str, str] = {}
        self.flags: list[str] = []
        self.props: list[str] = []
        self.dir_names: list[str] = []
        self.pnum: dict[str, int] = {}
        self.anum: dict[str, int] = {}
        self.auto_globals: list[str] = []
        self.extra_globals: list[str] = []
        self.skipped_routines: list[tuple[str, str]] = []
        self.failed_routines: set[str] = set()
        self.dropped_props: list[str] = []
        self.cexit_flags: list[str] = []
        self.init_stmts: list[str] = []
        self.tables: list[str] = []
        self.table_idents: dict[str, str] = {}
        self.table_exprs: dict[str, ast.Call] = {}
        self.init_sets: dict[str, str] = {}
        self.skipped_globals: list[tuple[str, str]] = []
        self.strs: list[str] = []
        self.str_ix: dict[str, str] = {}
        self.words_used: dict[str, str] = {}  # lower-key -> W?label
        self.word_order: list[str] = []
        self.var_global_count: int = 0
        self.dict_count: int = 0
        self.zver: int = 3
        self.wide: bool = False
        self.sig: int = 6
        self.pslen: int = 4
        self.undef_names: list[str] = []
        self._register()

    def _log(self, msg: str) -> None:
        if self.lint:
            print(f"[lint] {msg}", file=sys.stderr)

    def _alloc_sym(self, prefix: str, name: str) -> str:
        base = prefix + _san(name)
        cand = base
        if cand in self.taken:
            h = hashlib.md5(name.encode("utf-8")).hexdigest()[:4].upper()
            cand = f"{base}-{h}"
            n = 2
            while cand in self.taken:
                cand = f"{base}-{h}-{n}"
                n += 1
        self.taken.add(cand)
        return cand

    # ------------------------------------------------------------------ names
    def _register(self) -> None:
        g = self.game
        for name, gd in g.globals.items():
            self.kinds[name] = "const" if gd.category == "const" else "var"
        for o in g.objects:
            self.kinds[o.py_name] = "object"
        for name in g.routines:
            self.kinds[name] = "routine"
        for extra in ("VERBS", "PREPOSITIONS", "ACTIONS", "PREACTIONS"):
            self.kinds.setdefault(extra, "array")
        self.kinds.setdefault("DEBUG", "var")
        self.kinds.setdefault("LOW_DIRECTION", "const")
        for n in PS_CONSTS:
            self.kinds.setdefault(n, "const")
        for name in self.kinds:
            self.idents[name] = self._alloc_sym("Z?", name)
        for name, rd in g.routines.items():
            if rd.defaults:
                self.full[name] = self._alloc_sym("ZF?", name)

    def ref(self, name: str, store: bool = False) -> str:
        if name not in self.idents and name in EXIT_CONSTS and not store:
            return str(EXIT_CONSTS[name])
        if name not in self.idents:
            self.idents[name] = self._alloc_sym("Z?", name)
            self.kinds[name] = "var"
            self.auto_globals.append(name)
            self.errors.append(f"warning: ZG.{name} is not declared; created as a global = 0")
        return self.idents[name]

    def builtin_name(self, name: str) -> str:
        if name == "SERIAL":
            return "840726"
        if name in self.idents:
            return self.idents[name]
        if self.zver >= 4:
            if name not in self.undef_names:
                self.undef_names.append(name)
            return "0"
        raise TranslateError(f"unknown bare name {name}")

    def routine_ident(self, py_name: str) -> str:
        return self.full.get(py_name) or self.idents[py_name]

    def prop_ident(self, name: str) -> str:
        if name not in self.pnum:
            raise TranslateError(f"unknown property {name}")
        return f"P?{_san(name)}"

    def attr_ident(self, name: str) -> str:
        name = name.replace("-", "_")
        if name not in self.anum:
            raise TranslateError(f"unknown flag {name}")
        return f"F?{_san(name)}"

    def str_label(self, text: str) -> str:
        if text not in self.str_ix:
            lbl = f"STR?{len(self.strs) + 1}"
            self.strs.append(text)
            self.str_ix[text] = lbl
        return self.str_ix[text]

    def word_label(self, text: str) -> str:
        text = str(text)
        key = SEPARATORS.get(text, text).lower()[: self.sig]
        if key not in self.words_used:
            lbl = self._alloc_sym("W?", key if key.isalnum() else hashlib.md5(key.encode("utf-8")).hexdigest()[:6])
            self.words_used[key] = lbl
            self.word_order.append(key)
        return self.words_used[key]

    def symbol(self, name: str) -> str:
        v = self.game.zr.SYMBOL(name)
        if not isinstance(v, int):
            raise TranslateError(f"SYMBOL {name} is not an integer: {v!r}")
        return str(v)

    def trace_id(self, name: str) -> int:
        if name not in self.trace_names:
            self.trace_names.append(name)
        return self.trace_names.index(name)

    def is_recursive(self, name: str) -> bool:
        if not hasattr(self, "_calls"):
            self._calls = {}
            for n, rd in self.game.routines.items():
                s = set()
                for x in ast.walk(rd.node):
                    if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "ZG":
                        s.add(x.attr)
                self._calls[n] = s
        seen, stack = set(), [name]
        while stack:
            cur = stack.pop()
            for nxt in self._calls.get(cur, ()):
                if nxt == name:
                    return True
                if nxt not in seen and nxt in self._calls:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    def spill_global(self, routine: str, local: str) -> str:
        gname = self._alloc_sym("ZS?", f"{routine}_{local}")
        self.extra_globals.append(gname)
        return gname

    def unreferenced(self, name: str) -> bool:
        if not hasattr(self, "_refs"):
            refs: dict[str, set] = {}
            roots = [(n, rd.node) for n, rd in self.game.routines.items()]
            roots += [("$g", gd.expr) for gd in self.game.globals.values()]
            roots += [("$o", v) for o in self.game.objects for v in o.props.values()]
            for owner, node in roots:
                for x in ast.walk(node):
                    if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "ZG":
                        refs.setdefault(x.attr, set()).add(owner)
            self._refs = refs
        return not (self._refs.get(name, set()) - {name})

    # -------------------------------------------------------- collection pass
    def collect(self) -> None:
        g = self.game
        ctx = g.ctx
        flags: list[str] = []
        props: list[str] = []

        def addf(f) -> None:
            if not isinstance(f, str):
                return
            f = f.replace("-", "_")
            if f not in flags:
                flags.append(f)

        for o in g.objects:
            for k, v in o.props.items():
                if k == "FLAGS":
                    for e in (v.elts if isinstance(v, ast.Tuple) else [v]):
                        addf(getattr(e, "value", None))
                if k in ("LOC", "DESC", "FLAGS"):
                    continue
                if k not in props:
                    props.append(k)
                if k == "VTYPE" and isinstance(v, ast.Constant) and isinstance(v.value, str):
                    addf(v.value)
        for root in [r.node for r in g.routines.values()] + [gd.expr for gd in g.globals.values()]:
            for n in ast.walk(root):
                if (isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                        and n.func.id == "Flag" and isinstance(n.args[0], ast.Constant)):
                    addf(n.args[0].value)
        for syn in ctx.dictionary.syntaxes:
            for tok in syn:
                if isinstance(tok, tuple) and tok and tok[0] == "FIND":
                    addf(str(tok[1]))
        self.pslen, _v1 = importlib.import_module("zilrt.vocab")._word_layout()
        self.sig = 9 if self.pslen > 4 else 6
        try:
            self.wide = int(self.game.zr.ZG.UEXIT) == 2
        except Exception:  # noqa: BLE001
            self.wide = False

        dirs = [str(d) for d in ctx.dictionary.direction_names]
        self.dir_names = dirs
        for d in dirs:
            if d not in props:
                props.append(d)
        for p in ("GLOBAL", "ADJECTIVE"):
            if p not in props:
                props.append(p)
        others = [p for p in props if p not in dirs]

        # Auto-select Z-machine V4 (.NEW 4) when V3 limits are exceeded or V4+ layout is used
        if (self.pslen > 4 or self.wide or len(g.objects) > 255
                or len(flags) > 32 or len(others) + len(dirs) > 31):
            self.zver = 4
        max_attr = 48 if self.zver >= 4 else 32
        max_prop = 63 if self.zver >= 4 else 31
        if len(flags) > max_attr:
            self.errors.append(f"{len(flags)} flags (max {max_attr} attributes in V{self.zver})")
        # attribute 0 stays unused when there is room: ZIL code compares a syntax's FIND bit (0 = none) with flags, e.g.
        # GWIM's GBIT == RMUNGBIT in suspended, which would be true for every verb if that flag were number 0
        if len(flags) < max_attr:
            flags = ["ZR_NOFLAG"] + flags
        self.flags = flags
        self.anum = {f: i for i, f in enumerate(flags)}
        if len(others) + len(dirs) > max_prop:
            self.errors.append(f"{len(others) + len(dirs)} properties (max {max_prop} in V{self.zver})")
        # Directions get highest property numbers (NORTH = 31 in V3 / 63 in V4)
        for i, d in enumerate(dirs):
            self.pnum[d] = max_prop - i
        for i, p in enumerate(others, 1):
            self.pnum[p] = i
        self.props = others + list(reversed(dirs))

    # ---------------------------------------------------------------- tables
    def cell(self, node: ast.expr, owner: str) -> tuple[str, str]:
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "STRING"
                and all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args)):
            node = ast.Constant("".join(a.value for a in node.args))
        if isinstance(node, ast.Constant):
            v = node.value
            if v is None or v is False:
                return ("w", "0")
            if v is True:
                return ("w", "1")
            if isinstance(v, int):
                return ("w", str(v))
            if isinstance(v, str):
                if v in self.dir_names and v in self.pnum:
                    return ("w", self.prop_ident(v))
                return ("w", self.str_label(v))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            return ("w", str(-node.operand.value))
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
            name = node.attr
            if name in self.table_exprs:
                return ("w", self.table_array(name))
            if self.kinds.get(name) == "var":
                if name in self.init_sets:
                    return ("w", self.init_sets[name])
                raise TranslateError(f"table item references variable ZG.{name}")
            return ("w", self.ref(name))
        if isinstance(node, ast.BinOp):
            try:
                return ("w", str(self.const_int(node)))
            except TranslateError:
                pass
            if isinstance(node.op, ast.Add):
                return ("w", f"{self.cell(node.left, owner)[1]}+{self.cell(node.right, owner)[1]}")
            if isinstance(node.op, ast.Sub):
                l = self.cell(node.left, owner)[1]
                r = self.cell(node.right, owner)[1]
                if r.lstrip("-").isdigit():
                    return ("w", f"{l}+{-int(r)}")
                return ("w", f"{l}-{r}")
            raise TranslateError(f"unsupported non-constant operator {type(node.op).__name__} in ZAP expression")
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "_set"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "ZG"):
            r = self.cell(node.args[1], owner)
            tgt = node.args[0].value
            self.init_sets[tgt] = r[1]
            if tgt not in self.idents:
                self.ref(tgt)
            return r
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            if fn == "TBYTE":
                arg0 = node.args[0]
                if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str) and len(arg0.value) == 1:
                    return ("b", str(ord(arg0.value)))
                return ("b", self.cell(arg0, owner)[1])
            if fn in ("TABLE", "LTABLE", "PTABLE", "PLTABLE", "ITABLE"):
                self._nest = getattr(self, "_nest", 0) + 1
                return ("w", self.table_from_call(f"{owner}_{self._nest}", node))
            if fn == "PSEUDO":
                vocab = importlib.import_module("zilrt.vocab")
                entries = [ast.literal_eval(e) for e in node.args]
                try:
                    self.game.zr.PSEUDO(*entries)
                except Exception:  # noqa: BLE001
                    pass
                two = not self.game.ctx.dictionary.pseudo_triples
                cells = []
                for adj, noun, routine in entries:
                    a = ("w", self.word_label(adj)) if adj else ("w", "0")
                    n = ("w", self.word_label(noun))
                    if two:
                        cells += [a, n]
                    else:
                        py = vocab._identifier(routine)
                        r = self.ref(py) if py in self.game.routines else "0"
                        cells += [n, a, ("w", r)]
                self._nest = getattr(self, "_nest", 0) + 1
                ident = self._alloc_sym("T?", f"{owner}_PS_{self._nest}")
                self._emit_table(ident, [("w", str(len(cells)))] + cells)
                return ("w", ident)
            if fn == "ASCII" and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                return ("w", str(ord(node.args[0].value[0])))
            if fn == "VOC":
                args = [ast.literal_eval(a) for a in node.args]
                word = self.game.zr.VOC(*args)
                return ("w", self.word_label(str(word)))
            if fn == "WORD":
                return ("w", self.word_label(node.args[0].value))
            if fn == "Flag":
                return ("w", self.attr_ident(node.args[0].value))
            if fn == "SYMBOL":
                return ("w", self.symbol(node.args[0].value))
        raise TranslateError(f"unsupported table item {ast.unparse(node)[:70]}")

    def const_int(self, node) -> int:
        if isinstance(node, ast.Constant):
            return int(node.value)
        if isinstance(node, ast.BinOp):
            a, b = self.const_int(node.left), self.const_int(node.right)
            return {ast.Add: a + b, ast.Sub: a - b, ast.Mult: a * b, ast.FloorDiv: a // b}[type(node.op)]
        if isinstance(node, ast.Attribute) and node.attr in self.init_sets:
            v = self.init_sets[node.attr]
            if v.lstrip("-").isdigit():
                return int(v)
        if isinstance(node, ast.Attribute) and node.attr in self.game.globals:
            return self.const_int(self.game.globals[node.attr].expr)
        raise TranslateError(f"non-constant table size {ast.unparse(node)[:50]}")

    def table_array(self, gname: str) -> str:
        if gname in self.table_idents:
            return self.table_idents[gname]
        ident = self._alloc_sym("T?", gname)
        self.table_idents[gname] = ident
        self.table_from_call(gname, self.table_exprs[gname], ident)
        return ident

    def _emit_table(self, ident: str, cells: list[tuple[str, str]]) -> None:
        lines = [f"{ident}:: .TABLE"]
        # Group consecutive items of the same kind (byte/word) up to 8 per line
        i = 0
        while i < len(cells):
            k = cells[i][0]
            chunk = []
            while i < len(cells) and cells[i][0] == k and len(chunk) < 8:
                chunk.append(cells[i][1])
                i += 1
            dir_ = ".BYTE" if k == "b" else ".WORD"
            lines.append(f"\t{dir_} " + ",".join(chunk))
        lines.append("\t.ENDT")
        self.tables.append("\n".join(lines))

    def _emit_zero_table(self, ident: str, nbytes: int, prefix_cells: list[tuple[str, str]] | None = None) -> None:
        lines = [f"{ident}:: .TABLE"]
        if prefix_cells:
            for k, v in prefix_cells:
                lines.append(f"\t{'.BYTE' if k == 'b' else '.WORD'} {v}")
        rem = nbytes - sum(1 if k == "b" else 2 for k, _ in (prefix_cells or []))
        if rem > 0:
            lines.append(f"\t.BYTE 0" if rem == 1 else f"\t.TABLE {rem}\n\t.ENDT")
            # Cleaner: use .BYTE/.WORD zeros? ZAP supports .BLKB or repeated zeros; safest is .BYTE 0 chunks or .WORD 0
        # Actually use standard ZAP .WORD 0 / .BYTE 0 (100% portable across all ZAPF versions)
        lines = [f"{ident}:: .TABLE"]
        if prefix_cells:
            for k, v in prefix_cells:
                lines.append(f"\t{'.BYTE' if k == 'b' else '.WORD'} {v}")
        w = rem // 2
        b = rem % 2
        while w > 0:
            c = min(w, 16)
            lines.append("\t.WORD " + ",".join(["0"] * c))
            w -= c
        if b:
            lines.append("\t.BYTE 0")
        lines.append("\t.ENDT")
        self.tables.append("\n".join(lines))

    def table_from_call(self, owner: str, node: ast.Call, ident: str | None = None) -> str:
        if ident is None:
            ident = self._alloc_sym("T?", owner)
        fn = node.func.id
        items = list(node.args)
        flags: set[str] = set()
        spec = None
        if fn == "ITABLE":
            if items and isinstance(items[0], ast.Constant) and isinstance(items[0].value, str):
                spec = items.pop(0).value
            count = self.const_int(items.pop(0))
            if items and isinstance(items[0], ast.Tuple):
                flags |= {e.value for e in items.pop(0).elts}
            pattern = items
            if "LEXV" in flags:
                total = 2 + 4 * count
                self._emit_zero_table(ident, total, [("b", str(count)), ("b", "0")])
                return ident
            byte = "BYTE" in flags
            if spec in ("BYTE", "WORD"):
                if spec == "BYTE":
                    # byte 0 = capacity (a READ buffer).  dfrotz does not stop at that capacity: a longer line is stored whole with its
                    # terminating 0, which lands in the next table (seastalker: the max-words byte of YES-LEXV, so "y" stopped being
                    # read).  Pad small buffers so that the usual command lines fit.
                    self._emit_zero_table(ident, max(count + 2, 80), [("b", str(count))])
                else:
                    self._emit_zero_table(ident, (count + 1) * 2, [("w", str(count))])
                return ident
            if pattern and not (len(pattern) == 1 and isinstance(pattern[0], ast.Constant) and pattern[0].value in (0, False, None)):
                cells = [self.cell(p, owner) for p in pattern] * count
                if byte:
                    cells = [("b", v) for _, v in cells]
                self._emit_table(ident, cells)
                return ident
            n = count + (1 if "LENGTH" in flags else 0)
            pref = [("b" if byte else "w", str(count))] if "LENGTH" in flags else None
            self._emit_zero_table(ident, n if byte else n * 2, pref)
            return ident
        if items and isinstance(items[0], ast.Tuple) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in items[0].elts):
            flags |= {e.value for e in items.pop(0).elts}
        if "STRING" in flags:
            flags.add("BYTE")
            expanded = []
            for it in items:
                if isinstance(it, ast.Constant) and isinstance(it.value, str):
                    expanded += [ast.Constant(ord(ch)) for ch in it.value]
                else:
                    expanded.append(it)
            items = expanded
        cells = [self.cell(i, owner) for i in items]
        byte = "BYTE" in flags
        if byte:
            cells = [("b", v) for _, v in cells]
        if fn in ("LTABLE", "PLTABLE") or "LENGTH" in flags:
            cells = [("b" if byte else "w", str(len(items)))] + cells
        self._emit_table(ident, cells)
        return ident

    # -------------------------------------------------------------- objects
    def _prop_cells(self, o, k: str, v: ast.expr) -> list[tuple[str, str]]:
        """Return native Z-machine property bytes/words for property ``k`` on ``o``."""
        wide = self.wide
        if k in self.dir_names:
            if isinstance(v, ast.Tuple) and len(v.elts) == 2 and isinstance(v.elts[0], ast.Constant) and v.elts[0].value == "SORRY":
                v = v.elts[1]
            if isinstance(v, ast.Constant) and isinstance(v.value, str):
                return [("w", self.str_label(v.value))] + ([("b", "0")] if wide else [])  # NEXIT (2B / 3B)
            elts = [e.value if isinstance(e, ast.Constant) else e for e in v.elts]
            if elts[0] == "PER":
                fn = ("w", self.ref(elts[1].attr))
                return [fn, ("b", "0"), ("b", "0")] if wide else [fn, ("b", "0")]  # FEXIT (3B / 4B)
            if elts[0] == "TO":
                room = self.ref(elts[1].attr)
                rc = ("w", room) if wide else ("b", room)
                rest = elts[2:]
                if not rest:
                    return [rc]  # UEXIT (1B / 2B)
                msg = "0"
                if "ELSE" in rest:
                    m = rest[rest.index("ELSE") + 1]
                    msg = self.str_label(m) if isinstance(m, str) else "0"
                if "IS" in rest:
                    door = self.ref(rest[1])
                    if wide:
                        return [rc, ("w", door), ("w", msg)]  # DEXIT (6B)
                    return [rc, ("b", door), ("w", msg), ("b", "0")]  # DEXIT (5B)
                flag = rest[1]
                if flag not in self.cexit_flags:
                    self.cexit_flags.append(flag)
                idx = str(self.cexit_flags.index(flag) + 1)
                if wide:
                    return [rc, ("w", msg), ("b", idx)]  # CEXIT (5B)
                return [rc, ("b", idx), ("w", msg)]  # CEXIT (4B)
            raise TranslateError(f"exit shape {elts}")

        elts = v.elts if isinstance(v, ast.Tuple) else [v]
        if k == "GLOBAL":
            return [("w" if wide else "b", self.ref(e.attr)) for e in elts]
        if k == "ADJECTIVE" and wide:
            return [("w", self.word_label(e.value)) for e in elts]
        if k == "ADJECTIVE":
            ids = self.game.ctx.dictionary.adjective_ids
            out = []
            for e in elts:
                key = e.value[: self.sig].lower()
                if key not in ids:
                    raise TranslateError(f"adjective {e.value} has no number")
                out.append(("b", str(ids[key])))
            return out
        if k == "SYNONYM":
            return [("w", self.word_label(e.value)) for e in elts]
        if k == "PSEUDO":
            out = []
            for e in elts:
                if isinstance(e, ast.Constant):
                    out.append(("w", self.word_label(e.value)))
                else:
                    out.append(("w", self.ref(e.attr)))
            return out
        if k == "VTYPE" and isinstance(v, ast.Constant) and isinstance(v.value, str):
            return [("w", self.attr_ident(v.value))]
        if (isinstance(v, ast.Tuple) and v.elts
                and all(isinstance(e, ast.Constant) and isinstance(e.value, str)
                        and e.value.replace("-", "_") in self.anum for e in v.elts)):
            return [("b", self.attr_ident(e.value)) for e in v.elts]
        return [self.cell(v, o.py_name)]

    def _object_defs(self) -> tuple[list[str], list[str]]:
        """Return (OBJECT table lines, property table definitions)."""
        obj_lines = ["OBJECT:: .TABLE"]
        max_prop = 63 if self.zver >= 4 else 31
        by_num = {num: name for name, num in self.pnum.items()}
        for num in range(1, max_prop + 1):
            pname = by_num.get(num)
            dflt = 5 if pname == "SIZE" else 0
            obj_lines.append(f"\t.WORD {dflt}\t; #{num} {pname or 'unused'}")

        # Put the least-referenced objects in slots 1..max_prop (which overlap property/direction numbers)
        # so frequently compared objects (NOT-HERE-OBJECT, ME, ROOMS, etc.) get numbers > max_prop and
        # can NEVER collide with any direction property number.
        from collections import Counter

        uses: Counter[str] = Counter()
        for rd in self.game.routines.values():
            for x in ast.walk(rd.node):
                if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "ZG":
                    uses[x.attr] += 1
        ordered_objs = sorted(self.game.objects, key=lambda o: (uses[o.py_name], o.py_name))
        # a direction left in PRSO names the object with the direction's property number.  The Python runtime treats a
        # direction as object 0, so put an object without an ACTION routine in those slots, swapping with the least
        # used such object (enchanter: DOWN was GLIMPSE, whose action answered "You can't see that anymore.")
        dir_nums = {self.pnum[d] for d in self.dir_names if d in self.pnum}
        for i, o in enumerate(ordered_objs):
            if i + 1 in dir_nums and "ACTION" in o.props:
                for j in range(i + 1, len(ordered_objs)):
                    if j + 1 not in dir_nums and "ACTION" not in ordered_objs[j].props and not uses[ordered_objs[j].py_name]:
                        ordered_objs[i], ordered_objs[j] = ordered_objs[j], ordered_objs[i]
                        break

        # Pre-compute the exact initial object tree in creation_order() so .OBJECT entries carry
        # parent/sibling/child links directly (saves ~1 KB of startup MOVE instructions).
        parent_of: dict[str, str] = {}
        child_of: dict[str, str] = {}
        sibling_of: dict[str, str] = {}
        for o in self.creation_order():
            loc = self.loc_name(o)
            if loc is not None:
                a, b = o.py_name, loc
                parent_of[a] = b
                if b in child_of:
                    sibling_of[a] = child_of[b]
                child_of[b] = a

        ptbl_lines: list[str] = []
        for o in ordered_objs:
            ident = self.ref(o.py_name)
            ptbl = f"?PTBL?{ident}"
            fl1, fl2, fl3 = 0, 0, 0
            fl_node = o.props.get("FLAGS")
            if fl_node is not None:
                for e in (fl_node.elts if isinstance(fl_node, ast.Tuple) else [fl_node]):
                    if isinstance(getattr(e, "value", None), str):
                        bit = self.anum[e.value.replace("-", "_")]
                        if bit < 16:
                            fl1 |= 1 << (15 - bit)
                        elif bit < 32:
                            fl2 |= 1 << (31 - bit)
                        else:
                            fl3 |= 1 << (47 - bit)
            par = self.ref(parent_of[o.py_name]) if o.py_name in parent_of else "0"
            sib = self.ref(sibling_of[o.py_name]) if o.py_name in sibling_of else "0"
            chi = self.ref(child_of[o.py_name]) if o.py_name in child_of else "0"
            if self.zver >= 4:
                obj_lines.append(f"\t.OBJECT {ident},{fl1},{fl2},{fl3},{par},{sib},{chi},{ptbl}")
            else:
                obj_lines.append(f"\t.OBJECT {ident},{fl1},{fl2},{par},{sib},{chi},{ptbl}")

            desc = o.props.get("DESC")
            name = desc.value if isinstance(desc, ast.Constant) else o.zil_name
            plines = [f"{ptbl}:: .TABLE", f"\t.STRL {zap_string(name)}"]
            # Properties MUST be emitted in descending property number order in Z-machine!
            items: list[tuple[int, str, list[tuple[str, str]]]] = []
            for k, v in o.props.items():
                if k in ("LOC", "DESC", "FLAGS"):
                    continue
                if (k not in self.dir_names and isinstance(v, ast.Tuple) and v.elts
                        and isinstance(v.elts[0], ast.Constant) and v.elts[0].value in ("PER", "TO")):
                    if k not in self.dropped_props:
                        self.dropped_props.append(k)
                    continue
                try:
                    cells = self._prop_cells(o, k, v)
                    items.append((self.pnum[k], k, cells))
                except TranslateError as e:
                    self.errors.append(f"object {o.py_name}.{k}: {e}")
            items.sort(key=lambda x: -x[0])
            for _num, k, cells in items:
                nbytes = sum(1 if ck == "b" else 2 for ck, _ in cells)
                plines.append(f"\t.PROP {nbytes},{self.prop_ident(k)}")
                for ck, cv in cells:
                    plines.append(f"\t{'.BYTE' if ck == 'b' else '.WORD'} {cv}")
            plines.append("\t.BYTE 0")
            plines.append("\t.ENDT")
            ptbl_lines.append("\n".join(plines))
        obj_lines.append("\t.ENDT")
        return obj_lines, ptbl_lines

    # --------------------------------------------------------------- vocab
    def vocab_tables(self) -> None:
        ctx = self.game.ctx
        zr = self.game.zr
        d = ctx.dictionary
        zr.SYMBOL("V?TAKE")
        vocab = importlib.import_module("zilrt.vocab")
        vocab._finalize_vocabulary()
        per_verb: list[list[list[str]]] = [[] for _ in d.verb_names]
        loc_names = vocab._LOCATION_BITS
        for syntax in d.syntaxes:
            verb, preps, finds, locs, action, _pre, count = vocab._syntax_slots(syntax)
            idx = d.verb_index[verb[: self.sig].lower()]

            def locexpr(t):
                if not t:
                    return "0"
                names = [self.ref(loc_names[n]) for n in t if n in loc_names]
                return "+".join(names) if names else "0"

            def find(f):
                return self.attr_ident(str(f)) if f else "0"

            entry = [
                str(min(count, 2)),
                str(vocab._prep_number(preps[0])),
                str(vocab._prep_number(preps[1])),
                find(finds[0]),
                find(finds[1]),
                locexpr(locs[0]),
                locexpr(locs[1]),
                str(vocab._action_id(action)),
            ]
            per_verb[idx].append(entry)
        vnames = []
        for i, entries in enumerate(per_verb):
            entries.reverse()
            ident = self._alloc_sym("VB?", str(i))
            cells = [("b", str(len(entries)))] + [("b", x) for e in entries for x in e]
            self._emit_table(ident, cells)
            vnames.append(ident)
        self._emit_table(self.ref("VERBS"), [("w", x) for x in vnames])
        pre = [("w", str(len(d.prep_words)))]
        for key in d.prep_words:
            pre += [("w", self.word_label(key)), ("w", str(d.prep_numbers[key]))]
        self._emit_table(self.ref("PREPOSITIONS"), pre)
        for gname, source in (("ACTIONS", ctx.actions.action_names), ("PREACTIONS", ctx.actions.preaction_names)):
            items = source.items() if isinstance(source, dict) else enumerate(source)
            n = len(ctx.actions.action_names)
            routines = ["0"] * max(n, 1)
            for num, rname in items:
                if rname:
                    py = vocab._identifier(rname)
                    if py in self.game.routines and py not in self.failed_routines:
                        routines[num] = self.ref(py)
            self._emit_table(self.ref(gname), [("w", r) for r in routines])

    def _vocab_section(self) -> list[str]:
        d = self.game.ctx.dictionary
        for sep in '.,"':
            self.word_label(sep)
        recs: dict[str, tuple[int, list[int], list[int]]] = {}
        for key, w in d.words.items():
            if not w.parts:
                continue
            k = str(key).lower()[: self.sig]
            self.word_label(k)
            vals, kinds = [], []
            for bit in (64, 16, 32, 8):
                if bit in w.parts:
                    val = w.parts[bit]
                    vals.append(self.pnum[str(val)] if bit == 16 else int(val))
                    kinds.append(bit)
            recs[k] = (sum(w.parts), vals, kinds)
        self.dict_count = len(self.word_order)
        esz = self.pslen + 3
        lines = [
            "VOCAB:: .TABLE",
            "\t.BYTE 3",
            "\t.BYTE 46",
            "\t.BYTE 44",
            "\t.BYTE 34",
            f"\t.BYTE {esz}",
            f"\t.WORD {self.dict_count}",
            f"\t.VOCBEG {esz},{self.pslen}",
        ]
        for key in self.word_order:
            lbl = self.words_used[key]
            ps, vals, kinds = recs.get(key, (0, [], []))
            b4 = ps | (FIRST_CODE[kinds[0]] if vals else 0)
            b5 = (vals[0] if len(vals) > 0 else 0) & 255
            b6 = (vals[1] if len(vals) > 1 else 0) & 255
            lines.append(f"{lbl}:: .ZWORD {zap_string(key)}")
            lines.append(f"\t.BYTE {b4},{b5},{b6}")
        lines.append("\t.VOCEND")
        lines.append("\t.ENDT")
        return lines

    # -------------------------------------------------------- runtime helpers
    def _runtime_routines(self) -> list[str]:
        """Minimal Z-machine runtime helpers (only for ops without a single native opcode)."""
        out = [
            "\t.FUNCT ZR-PRINTA,O,C",
            "\tZERO? O /TRUE",
            "\tPUT ZR-ABUF,0,0",
            "\tDIROUT 3,ZR-ABUF",
            "\tPRINTD O",
            "\tDIROUT -3",
            "\tGETB ZR-ABUF,2 >C",
            "\tEQUAL? C,97,101,105 /?AN",
            "\tEQUAL? C,111,117,65 /?AN",
            "\tEQUAL? C,69,73,79 /?AN",
            "\tEQUAL? C,85 /?AN",
            '\tPRINTI "a "',
            "\tJUMP ?PR",
            '?AN:\tPRINTI "an "',
            "?PR:\tPRINTD O",
            "\tRTRUE",
            "",
            "\t.FUNCT ZR-ABS,A",
            "\tLESS? A,0 \\?L1",
            "\tSUB 0,A >STACK",
            "\tRSTACK",
            "?L1:\tRETURN A",
            "",
            "\t.FUNCT ZR-ENABLE,I",
            f"\tPUT I,{self.ref('C_ENABLED_p') if 'C_ENABLED_p' in self.kinds else '0'},1",
            "\tRTRUE",
            "",
            "\t.FUNCT ZR-SAVE",
            "\tSAVE >STACK" if self.zver >= 4 else "\tSAVE /TRUE",
            "\tRSTACK" if self.zver >= 4 else "\tRFALSE",
            "",
            "\t.FUNCT ZR-RESTORE",
            "\tRESTORE >STACK" if self.zver >= 4 else "\tRESTORE /TRUE",
            "\tRSTACK" if self.zver >= 4 else "\tRFALSE",
            "",
            "\t.FUNCT ZR-VERIFY",
            "\tVERIFY /TRUE",
            "\tRFALSE",
            "",
        ]
        # ZR-VALUE for CEXIT condition globals
        out.append("\t.FUNCT ZR-VALUE,N")
        for i, flag in enumerate(self.cexit_flags, 1):
            out.append(f"\tEQUAL? N,{i} \\?V{i}")
            out.append(f"\tRETURN {self.ref(flag)}")
            out.append(f"?V{i}:")
        out.append("\tRFALSE")
        out.append("")
        if self.det_random:
            out += [
                "\t.FUNCT ZR-RANDOM,N",
                "\tGRTR? N,0 /?R1",
                "\tSUB 0,N >STACK",
                "\tBAND STACK,32767 >ZR-SEED",
                "\tRFALSE",
                "?R1:\tMUL ZR-SEED,25173 >STACK",
                "\tADD STACK,13849 >STACK",
                "\tBAND STACK,32767 >ZR-SEED",
                "\tDIV ZR-SEED,16 >STACK",
                "\tMOD STACK,N >STACK",
                "\tADD STACK,1 >STACK",
                "\tRSTACK",
                "",
            ]
        if self.trace:
            out += [
                "\t.FUNCT ZR-TR,N",
                '\tPRINTI "<<"',
                "\tPRINTN N",
                '\tPRINTI ">>"',
                "\tCRLF",
                "\tRTRUE",
                "",
            ]
        return out

    def _wrapper(self, rd) -> str:
        ident = self.idents[rd.py_name]
        rc = ZapRoutineCompiler(self, rd)
        params = [rc.locals[p] for p in rd.params]
        lines = [f"\t.FUNCT {ident}" + ("," + ",".join(params) if params else "")]
        for p, e in rd.defaults.items():
            loc = rc.locals[p]
            skip = rc.new_lbl()
            lines.append(f"\tZERO? {loc} \\{skip}")
            sub = ZapRoutineCompiler(self, rd)
            sub.eval_to(e, loc, dir_as_prop=True)
            lines.extend(sub.lines)
            lines.append(f"{skip}:")
        if params:
            lines.append(f"\tCALL {self.full[rd.py_name]},{','.join(params)} >STACK")
        else:
            lines.append(f"\tCALL {self.full[rd.py_name]} >STACK")
        lines.append("\tRSTACK")
        return "\n".join(lines) + "\n"

    def loc_name(self, o):
        loc = o.props.get("LOC")
        if isinstance(loc, ast.Attribute):
            return loc.attr
        if isinstance(loc, ast.Constant) and isinstance(loc.value, str):
            for p in self.game.objects:
                if p.zil_name == loc.value or p.py_name == loc.value:
                    return p.py_name
        return None

    def creation_order(self):
        by = {o.py_name: o for o in self.game.objects}
        done: set[str] = set()
        active: set[str] = set()
        order = []

        def refs(node):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
                yield node.attr
                return
            for ch in ast.iter_child_nodes(node):
                yield from refs(ch)

        def create(name: str) -> None:
            if name in done or name in active:
                return
            active.add(name)
            o = by[name]
            for v in o.props.values():
                for r in refs(v):
                    if r in by:
                        create(r)
            active.discard(name)
            done.add(name)
            order.append(o)

        for o in self.game.objects:
            create(o.py_name)
        return order

    # ------------------------------------------------------------------ main
    def generate(self) -> tuple[str, dict]:
        g = self.game
        self._log(f"target=ZAP(V3) det_random={self.det_random} trace={self.trace}")
        self.table_exprs = {
            n: gd.expr
            for n, gd in g.globals.items()
            if isinstance(gd.expr, ast.Call) and isinstance(gd.expr.func, ast.Name)
            and gd.expr.func.id in ("TABLE", "LTABLE", "ITABLE", "PTABLE", "PLTABLE")
        }
        self._log("collecting flags, properties, and directions...")
        self.collect()
        self._log(f"collected {len(self.flags)} flags, {len(self.props)} properties ({len(self.dir_names)} directions)")

        # Compile routines first (they may register strings, words, auto_globals, extra_globals)
        import re as _re

        self._log(f"compiling {len(g.routines)} routines to ZAP...")
        code: list[tuple[str, str]] = []   # (module, text)
        for name, rd in g.routines.items():
            if _re.fullmatch(r"HERE__\d+", name):
                continue  # inlined directly at call sites
            try:
                rc = ZapRoutineCompiler(self, rd)
                code.append((rd.module, rc.compile()))
                if rd.defaults:
                    code.append((rd.module, self._wrapper(rd)))
            except Exception as e:  # noqa: BLE001
                self.failed_routines.add(name)
                msg = str(e) if isinstance(e, TranslateError) else f"{type(e).__name__}: {e}"
                if self.unreferenced(name):
                    self.skipped_routines.append((name, msg))
                    self.errors.append(f"note: routine {name} not translated (never used at run time): {msg}")
                else:
                    self.errors.append(f"routine {name}: {msg}")

        self._log(f"building {len(g.objects)} objects and property tables...")
        obj_lines, ptbl_lines = self._object_defs()

        self._log("building vocabulary tables and dictionary...")
        try:
            self.vocab_tables()
        except TranslateError as e:
            self.errors.append(f"vocab: {e}")

        # Constants
        const_lines = [
            "\t; Generated by zilpych (--zap, Z-machine V3)",
            "\tFLAGS2=0",
            "\tEXTAB=0",
            "\tTCHARS=0",
        ]
        for f, i in self.anum.items():
            const_lines.append(f"\t{self.attr_ident(f)}={i}")
        for p, num in sorted(self.pnum.items(), key=lambda x: x[1]):
            const_lines.append(f"\t{self.prop_ident(p)}={num}")
        const_lines.append(f"\t{self.ref('LOW_DIRECTION')}={self.prop_ident(self.dir_names[-1])}")
        for n, gd in g.globals.items():
            if gd.category == "const":
                try:
                    const_lines.append(f"\t{self.ref(n)}={self.cell(gd.expr, n)[1]}")
                except TranslateError as e:
                    if self.unreferenced(n):
                        self.skipped_globals.append((n, str(e)))
                        self.errors.append(f"note: const {n} not translated (never used at run time): {e}")
                    else:
                        self.errors.append(str(e))
        for n, v in PS_CONSTS.items():
            if n not in g.globals:
                const_lines.append(f"\t{self.ref(n)}={v}")

        # Globals (HERE, SCORE, MOVES first for V3 status line)
        first = [n for n in ("HERE", "SCORE", "MOVES") if n in g.globals]
        gorder = first + [n for n, gd in g.globals.items() if gd.category != "const" and n not in first]
        glob_inits: list[tuple[str, str]] = []
        for n in gorder:
            gd = g.globals[n]
            e = gd.expr
            if n not in ("HERE", "SCORE", "MOVES") and n not in self.cexit_flags and self.unreferenced(n):
                continue
            try:
                if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("TABLE", "LTABLE", "ITABLE", "PTABLE", "PLTABLE"):
                    init = self.table_array(n)
                elif isinstance(e, (ast.UnaryOp, ast.Constant, ast.Attribute, ast.BinOp, ast.Call)):
                    init = self.cell(e, n)[1]
                else:
                    raise TranslateError(f"unsupported global init {n}: {ast.unparse(e)[:60]}")
                glob_inits.append((n, init))
            except TranslateError as err:
                if self.unreferenced(n):
                    self.skipped_globals.append((n, str(err)))
                    self.errors.append(f"note: global {n} not translated (never used at run time): {err}")
                else:
                    self.errors.append(str(err))
                glob_inits.append((n, "0"))
        glob_lines = ["GLOBAL:: .TABLE"]
        for n, init in glob_inits:
            glob_lines.append(f"\t.GVAR {self.ref(n)}={self.init_sets.get(n, init)}")
        need_debug = "DEBUG" not in g.globals and not self.unreferenced("DEBUG")
        if need_debug:
            glob_lines.append(f"\t.GVAR {self.ref('DEBUG')}=0")
        for n in self.auto_globals:
            glob_lines.append(f"\t.GVAR {self.idents[n]}={self.init_sets.get(n, '0')}")
        for n in self.extra_globals:
            glob_lines.append(f"\t.GVAR {n}=0")
        if self.det_random:
            glob_lines.append("\t.GVAR ZR-SEED=12345")
        glob_lines.append("\t.ENDT")
        self.var_global_count = (
            len(glob_inits)
            + (1 if need_debug else 0)
            + len(self.auto_globals)
            + len(self.extra_globals)
            + (1 if self.det_random else 0)
        )

        # PrintA scratch buffer in dynamic memory
        self._emit_zero_table("ZR-ABUF", 66)

        # Startup tree is now baked directly into .OBJECT entries
        vocab_lines = self._vocab_section()

        # Assemble final ZAP file
        out: list[str] = []
        if self.zver >= 4:
            out.append(f"\t.NEW {self.zver}")
            out.append("")
        out.append("WORDS:: .TABLE")
        out.append("\t.ENDT")
        out.append("")
        out.extend(const_lines)
        out.append("")
        out.extend(glob_lines)
        out.append("")
        out.extend(obj_lines)
        out.append("")
        out.extend(ptbl_lines)
        out.append("")
        out.extend(self.tables)
        out.append("")
        out.append("IMPURE::")
        out.append("")
        out.extend(vocab_lines)
        out.append("")
        out.append("ENDLOD::")
        out.append("")
        out.append("\t.FUNCT ZR-MAIN")
        out.append("START::")
        if self.init_stmts:
            out.append("\tCALL ZR-INIT")
        out.append(f"\tCALL {self.ref('GO')}")
        out.append("\tQUIT")
        out.append("")
        if self.init_stmts:
            out.append("\t.FUNCT ZR-INIT")
            out.extend(self.init_stmts)
            out.append("\tRTRUE")
            out.append("")
        out.extend(self._runtime_routines())
        out.extend(module_sections(code))
        out.append("")
        out.append("\t; ---- global strings")
        for i, s in enumerate(self.strs, 1):
            out.append(f"\t.GSTR STR?{i},{zap_string(s)}")
        out.append("\t.END")

        meta = {"trace": self.trace_names, "zap": True, "zver": self.zver}
        return "\n".join(out) + "\n", meta

    def lint_report(self) -> list[str]:
        g = self.game
        nobj = len(g.objects)
        max_obj = 65535 if self.zver >= 4 else 255
        max_attr = 48 if self.zver >= 4 else 32
        max_prop = 63 if self.zver >= 4 else 31
        lines = [f"--- zilpych lint summary (ZAP / V{self.zver}) ---"]
        lines.append(f"  mode         : zver=V{self.zver}, exits={'wide' if self.wide else 'narrow'}, "
                     f"dict_sig={self.sig} chars, entry_size={self.pslen + 3}B")
        lines.append(f"  objects      : {nobj} / {max_obj} (Z-machine V{self.zver} native limit)")
        lines.append(f"  attributes   : {len(self.flags)} / {max_attr}")
        lines.append(f"  properties   : {len(self.props)} / {max_prop} ({len(self.dir_names)} directions)")
        lines.append(f"  globals (var): {self.var_global_count} / 240 "
                     f"(auto={len(self.auto_globals)}, spill={len(self.extra_globals)})")
        lines.append(f"  routines     : {len(g.routines)} (default-arg wrappers={len(self.full)}, "
                     f"skipped={len(self.skipped_routines)})")
        lines.append(f"  strings/dict : {len(self.strs)} .GSTR strings, {self.dict_count} dictionary words, "
                     f"{len(self.tables)} tables, {len(self.cexit_flags)} CEXIT flags")
        if nobj > max_obj:
            lines.append(f"  LINT: object count {nobj} exceeds Z-machine V{self.zver} limit ({max_obj})")
        if len(self.flags) > max_attr:
            lines.append(f"  LINT: attribute count {len(self.flags)} exceeds V{self.zver} limit ({max_attr})")
        if len(self.props) > max_prop:
            lines.append(f"  LINT: property count {len(self.props)} exceeds V{self.zver} limit ({max_prop})")
        if self.var_global_count > 240:
            lines.append(f"  LINT: global variable count {self.var_global_count} exceeds Z-machine limit (240)")
        if self.undef_names:
            lines.append("  LINT: undefined bare name(s) replaced with 0: " + ", ".join(self.undef_names))
        if self.auto_globals:
            lines.append("  LINT: auto-created undeclared globals: " + ", ".join(self.auto_globals))
        if self.extra_globals:
            lines.append("  LINT: locals spilled to globals: " + ", ".join(self.extra_globals))
        return lines
