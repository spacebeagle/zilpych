"""Whole-story generator: collects names, data and routines and writes the Inform 6 source."""

from __future__ import annotations

import ast
import json
import sys

from .builtins import HANDLERS
from .emit_code import RoutineCompiler, TranslateError, inform_string
from .game import Game
from .names import Symbols
from .split import module_sections

SEPARATORS = {"period": ".", "comma": ",", "quote": '"'}

# Property that holds a list of bytes behind an address (see README): exits, GLOBAL, ADJECTIVE.
INDIRECT_EXTRA = ("GLOBAL", "ADJECTIVE")

PS_CONSTS = {"PS_OBJECT": 128, "PS_VERB": 64, "PS_ADJECTIVE": 32, "PS_DIRECTION": 16, "PS_PREPOSITION": 8, "PS_BUZZ_WORD": 4,
  "P1_OBJECT": 128, "P1_VERB": 3, "P1_ADJECTIVE": 2, "P1_DIRECTION": 1, "P1_PREPOSITION": 0, "P1_BUZZ_WORD": 0}

HELPERS = [
    "zr_Loc", "zr_First", "zr_Next", "zr_In", "zr_Move", "zr_Remove", "zr_Fset", "zr_Fclear",
    "zr_Fsetp", "zr_Btst", "zr_Abs", "zr_GetP", "zr_PutP", "zr_IsIndirect", "zr_GetPT", "zr_PtSize",
    "zr_NextP", "zr_PrintD", "zr_Princ", "zr_PrintA", "zr_IGet", "zr_IPut", "zr_abuf", "zr_LoadW", "zr_LoadB", "zr_StoreW", "zr_StoreB",
    "zr_Enable", "zr_Save", "zr_Restore", "zr_Verify", "zr_Dirout", "zr_Value", "zr_Init", "zr_meta", "zr_Tr", "zr_Random", "zr_seed", "Main", "ZR_LOWDIR", "ZR_PGLOBAL", "ZR_PADJ", "ZR_CENABLED", "ZR_DET_RANDOM", "ZR_TRACE",
]


MAX_COMMON_PROPS = 28


EXIT_CONSTS = {"UEXIT": 1, "NEXIT": 2, "FEXIT": 3, "CEXIT": 4, "DEXIT": 5, "REXIT": 0, "NEXITSTR": 0,
               "FEXITFCN": 0, "CEXITFLAG": 1, "CEXITSTR": 1, "DEXITOBJ": 1, "DEXITSTR": 1}


class Generator:
    glulx = False
    extra_helpers: list = []
    max_common = MAX_COMMON_PROPS

    def __init__(self, game: Game, trace: bool = False, det_random: bool = False, lint: bool = False):
        self.det_random = det_random
        self.trace = trace
        self.lint = lint
        self.trace_names: list[str] = []
        self.game = game
        self.symbols = Symbols()
        for h in HELPERS + self.extra_helpers:
            self.symbols.exact(h, "runtime")
        self.errors: list[str] = []
        self.auto_globals: list[str] = []
        self.extra_globals: list[str] = []
        self.undef_names: list[str] = []
        self.skipped_routines: list[tuple[str, str]] = []
        self.skipped_globals: list[tuple[str, str]] = []
        self.dropped_props: list[str] = []
        self.dict_count: int = 0
        self.var_global_count: int = 0
        self.indiv_props: list[str] = []
        self.idents: dict[str, str] = {}          # python name -> identifier
        self.kinds: dict[str, str] = {}           # python name -> routine|object|const|var
        self.arrays: list[str] = []               # array definitions (text)
        self.init_stmts: list[str] = []
        self.table_idents: dict[str, str] = {}    # global name -> array identifier
        self.cexit_flags: list[str] = []          # global names, index+1 = flag index
        self.flags: list[str] = []                # attribute names in declaration order
        self.props: list[str] = []                # property names, common first
        self.individual = ("ADVFCN", "CONTFCN")
        self.dir_names: list[str] = []
        self._register()

    # ------------------------------------------------------------------ names
    def _register(self) -> None:
        g = self.game
        stored: set[str] = set()                  # names assigned at run time: a <SETG X ..> "constant" that is changed is a variable
        for r in g.routines.values():
            body = getattr(r, "node", None)
            if body is None:
                continue
            for n in ast.walk(body):
                if isinstance(n, (ast.Assign, ast.AugAssign)):
                    for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                        if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "ZG":
                            stored.add(t.attr)
                elif (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "_set"
                      and isinstance(n.func.value, ast.Name) and n.func.value.id == "ZG" and n.args
                      and isinstance(n.args[0], ast.Constant)):
                    stored.add(n.args[0].value)
        for name, gd in g.globals.items():
            if gd.category == "const" and name in stored:
                gd.category = "state"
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
            self.idents[name] = self.symbols.get("z", name)
        # routines with non-trivial defaults get a separate "full" body
        self.full: dict[str, str] = {}
        for name, rd in g.routines.items():
            if rd.defaults:
                self.full[name] = self.symbols.get("zf", name, prefix="zf_")

    def ref(self, name: str, store: bool = False) -> str:
        if name not in self.idents and name in EXIT_CONSTS and not store:
            return str(EXIT_CONSTS[name])      # compiler-defined exit layout constants (zilrt.vocab._PROVIDERS)
        if name not in self.idents:
            # referenced but never declared: treat as an undeclared global initialised to 0
            self.idents[name] = self.symbols.get("z", name)
            self.kinds[name] = "var"
            self.auto_globals.append(name)
            self.errors.append(f"warning: ZG.{name} is not declared; created as a global = 0")
        return self.idents[name]

    def _log(self, msg: str) -> None:
        if self.lint:
            print(f"[lint] {msg}", file=sys.stderr)

    def builtin_name(self, name: str) -> str:
        if name == "SERIAL":
            return "840726"
        if name in self.idents:
            return self.idents[name]
        if self.glulx:
            if name not in self.undef_names:
                self.undef_names.append(name)
            return "0"        # an undefined name in the source (the Python version would raise NameError if it were ever reached)
        raise TranslateError(f"unknown bare name {name}")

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
        first = True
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
        gname = self.symbols.get("spill", f"{routine}.{local}", prefix="zs_" + local[2:])
        self.extra_globals.append(gname)
        return gname

    def unreferenced(self, name: str) -> bool:
        """True if nothing but the routine itself mentions ZG.<name> (e.g. an MDL <DEFINE> that only ran at compile time)."""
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

    def trace_id(self, name: str) -> int:
        if name not in self.trace_names:
            self.trace_names.append(name)
        return self.trace_names.index(name)

    def routine_ident(self, py_name: str) -> str:
        return self.full.get(py_name) or self.idents[py_name]

    # ------------------------------------------------------------- properties
    def prop_ident(self, name: str) -> str:
        if name not in self.props:
            raise TranslateError(f"unknown property {name}")
        return self.symbols.get("prop", name, prefix="pr_")

    def prop_kind(self, name: str) -> str:
        if name not in self.props:
            raise TranslateError(f"unknown property {name}")
        return "common"

    def attr_ident(self, name: str) -> str:
        name = name.replace("-", "_")
        if name not in self.flags:
            raise TranslateError(f"unknown flag {name}")
        return self.symbols.get("attr", name)

    def word(self, text: str) -> str:
        text = str(text)
        key = SEPARATORS.get(text, text).lower()
        key = key.replace("'", "^")
        if "/" in key or "@" in key or "~" in key or "\\" in key:
            raise TranslateError(f"unsupported dictionary word {text!r}")
        return f"'{key}//'"

    def symbol(self, name: str) -> str:
        v = self.game.zr.SYMBOL(name)
        if not isinstance(v, int):
            raise TranslateError(f"SYMBOL {name} is not an integer: {v!r}")
        return str(v)

    # ------------------------------------------------------------------ calls
    def call_routine(self, name: str, args: list[str], rc, raw=None) -> str:
        kind = self.kinds.get(name)
        if kind != "routine":
            if name not in self.idents:
                raise TranslateError(f"call of unknown ZG.{name}")
            return ("zr_Ap(" if self.glulx else "indirect(") + self.idents[name] + "".join(", " + a for a in args) + ")"
        rd = self.game.routines[name]
        args = list(args)
        if len(args) > len(rd.params):
            args = args[: len(rd.params)]
        if rd.defaults:
            last = max(i for i, p in enumerate(rd.params) if p in rd.defaults)
            for i in range(len(args), last + 1):
                p = rd.params[i]
                if p in rd.defaults:
                    args.append(RoutineCompiler(self, rd).arg(rd.defaults[p]))
                else:
                    args.append("0")
            return f"{self.full[name]}(" + ", ".join(args) + ")"
        if len(args) > 3 and not self.glulx:
            raise TranslateError(f"call of {name} with {len(args)} arguments")
        return f"{self.idents[name]}(" + ", ".join(args) + ")"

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
        scan_roots = [r.node for r in g.routines.values()] + [gd.expr for gd in g.globals.values()]
        for root in scan_roots:
            for n in ast.walk(root):
                if (
                    isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name)
                    and n.func.id == "Flag"
                    and isinstance(n.args[0], ast.Constant)
                ):
                    addf(n.args[0].value)
        for syn in ctx.dictionary.syntaxes:
            for tok in syn:
                if isinstance(tok, tuple) and tok and tok[0] == "FIND":
                    addf(str(tok[1]))
        if len(flags) > 32 and not self.glulx:
            self.errors.append(f"{len(flags)} flags (max 32 attributes)")
        self.flags = flags
        dirs = [str(d) for d in ctx.dictionary.direction_names]
        self.dir_names = dirs
        for d in dirs:
            if d not in props:
                props.append(d)
        for p in INDIRECT_EXTRA:
            if p not in props:
                props.append(p)
        others = [p for p in props if p not in dirs and p not in self.individual]
        # V3 has room for 28 common properties; demote the least used surplus ones to individual properties
        if len(others) + len(dirs) > self.max_common:
            from collections import Counter

            use = Counter(k for o in self.game.objects for k in o.props)
            keep = set(INDIRECT_EXTRA) | {"SIZE"}
            cand = sorted((p for p in others if p not in keep), key=lambda p: (use[p], p))
            extra = cand[: len(others) + len(dirs) - self.max_common]
            self.individual = tuple(self.individual) + tuple(extra)
            others = [p for p in others if p not in extra]
            self.errors.append("note: individual (non-common) properties: " + ", ".join(extra))
        # declaration order: common others, then directions in reverse ZIL order (NORTH last = highest number)
        self.props = others + [d for d in reversed(dirs)] + [p for p in self.individual if p in props]
        self.common_order = others + list(reversed(dirs))
        for p in self.props:
            self.prop_ident(p)
        for f in self.flags:
            self.attr_ident(f)

    # ---------------------------------------------------------------- tables
    def cell(self, node: ast.expr, owner: str):
        """Return ('w'|'b', text) for a table item."""
        if isinstance(node, ast.Constant):
            v = node.value
            if v is None or v is False:
                return ("w", "0")
            if v is True:
                return ("w", "1")
            if isinstance(v, int):
                return ("w", str(v) if v >= 0 else f"({v})")
            if isinstance(v, str):
                if v in self.dir_names and v in self.props:
                    # a direction name used as a table key stands for its property number (ZIL ,P?NORTH)
                    return ("w", self.prop_ident(v))
                return ("w", inform_string(v))
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            return ("w", f"({-node.operand.value})")
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
            name = node.attr
            if name in self.table_exprs:
                return ("w", self.table_array(name))
            if self.kinds.get(name) == "var":
                raise TranslateError(f"table item references variable ZG.{name}")
            return ("w", self.ref(name))
        if isinstance(node, ast.BinOp):
            op = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*"}[type(node.op)]
            return ("w", f"({self.cell(node.left, owner)[1]} {op} {self.cell(node.right, owner)[1]})")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            if fn == "TBYTE":
                return ("b", self.cell(node.args[0], owner)[1])
            if fn in ("TABLE", "LTABLE", "PTABLE", "PLTABLE", "ITABLE"):
                self._nest = getattr(self, "_nest", 0) + 1
                return ("w", self.table_from_call(f"{owner}_{self._nest}", node))
            if fn == "WORD":
                return ("w", self.word(node.args[0].value))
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
        if isinstance(node, ast.Attribute) and node.attr in self.game.globals:
            return self.const_int(self.game.globals[node.attr].expr)
        raise TranslateError(f"non-constant table size {ast.unparse(node)[:50]}")

    def table_array(self, gname: str) -> str:
        if gname in self.table_idents:
            return self.table_idents[gname]
        ident = self.symbols.get("tbl", gname, prefix="t_")
        self.table_idents[gname] = ident
        self.table_from_call(gname, self.table_exprs[gname], ident)
        return ident

    def table_from_call(self, owner: str, node: ast.Call, ident: str | None = None) -> str:
        if ident is None:
            ident = self.symbols.get("tbl", owner, prefix="t_")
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
                self.arrays.append(f"Array {ident} -> {total};")
                self.init_stmts.append(f"{ident}->0 = {count};")
                return ident
            byte = "BYTE" in flags
            if spec in ("BYTE", "WORD"):
                self.arrays.append(f"Array {ident} {'->' if spec == 'BYTE' else '-->'} {count + 1};")
                self.init_stmts.append(f"{ident}{'->' if spec == 'BYTE' else '-->'}0 = {count};")
                return ident
            if pattern and not (len(pattern) == 1 and isinstance(pattern[0], ast.Constant) and pattern[0].value in (0, False, None)):
                cells = [self.cell(p, owner) for p in pattern] * count
                self._write(ident, cells, byte=False)
                return ident
            n = count + (1 if "LENGTH" in flags else 0)
            self.arrays.append(f"Array {ident} {'->' if byte else '-->'} {n};")
            if "LENGTH" in flags:
                self.init_stmts.append(f"{ident}{'->' if byte else '-->'}0 = {count};")
            return ident
        if items and isinstance(items[0], ast.Tuple) and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in items[0].elts):
            flags |= {e.value for e in items.pop(0).elts}
        if "STRING" in flags:
            raise TranslateError("STRING tables not supported")
        cells = [self.cell(i, owner) for i in items]
        byte = "BYTE" in flags
        if fn in ("LTABLE", "PLTABLE"):
            cells = [("b" if byte else "w", str(len(items)))] + cells
        elif "LENGTH" in flags:
            cells = [("b" if byte else "w", str(len(items)))] + cells
        self._write(ident, cells, byte)
        return ident

    def _write(self, ident: str, cells, byte: bool) -> None:
        if byte:
            cells = [("b", t) for _k, t in cells]
        kinds = {k for k, _ in cells}
        if kinds <= {"w"}:
            self.arrays.append(f"Array {ident} --> " + " ".join(t for _k, t in cells) + ";")
            return
        if kinds <= {"b"}:
            self.arrays.append(f"Array {ident} -> " + " ".join(t for _k, t in cells) + ";")
            return
        out: list[str] = []
        for k, t in cells:
            if k == "b":
                out.append(t)
            else:
                try:
                    n = int(t.strip("()"))
                except ValueError:
                    raise TranslateError(f"mixed byte/word table {ident} has a non-constant word {t}")
                n &= 0xFFFF
                out += [str(n >> 8), str(n & 255)]
        self.arrays.append(f"Array {ident} -> " + " ".join(out) + ";")

    # ------------------------------------------------------------ constants
    def const_value(self, gd) -> str:
        e = gd.expr
        try:
            return self.cell(e, gd.name)[1]
        except TranslateError:
            raise TranslateError(f"unsupported constant {gd.name}: {ast.unparse(e)[:60]}")

    def var_init(self, gd) -> str:
        e = gd.expr
        if isinstance(e, ast.Call) and isinstance(e.func, ast.Name) and e.func.id in ("TABLE", "LTABLE", "ITABLE", "PTABLE", "PLTABLE"):
            return self.table_array(gd.name)
        if isinstance(e, (ast.UnaryOp, ast.Constant, ast.Attribute, ast.BinOp)):
            return self.cell(e, gd.name)[1]
        raise TranslateError(f"unsupported global init {gd.name}: {ast.unparse(e)[:60]}")

    # -------------------------------------------------------------- objects
    def exit_array(self, owner: str, prop: str, v: ast.expr) -> str:
        ident = self.symbols.get("exit", f"{owner}.{prop}", prefix=f"ex_{owner}_{prop}"[:20] + "_")
        pr = self.prop_ident(prop)
        if isinstance(v, ast.Constant) and isinstance(v.value, str):
            size, body = 2, [inform_string(v.value)]
        else:
            elts = [e.value if isinstance(e, ast.Constant) else e for e in v.elts]
            if elts[0] == "PER":
                size, body = 3, [self.ref(elts[1].attr), "0"]
            elif elts[0] == "TO":
                room = self.ref(elts[1].attr)
                rest = elts[2:]
                if not rest:
                    size, body = 1, [f"({self.hi(room)})"]
                elif rest[0] == "IF" and len(rest) >= 4 and rest[2] == "IS" and rest[3] == "OPEN":
                    door = self.ref(rest[1])
                    msg = inform_string(rest[5]) if len(rest) >= 6 and rest[4] == "ELSE" else "0"
                    size, body = 5, [f"({self.hi(room)}+{door})", msg, "0"]
                elif rest[0] == "IF":
                    flag = rest[1]
                    if flag not in self.cexit_flags:
                        self.cexit_flags.append(flag)
                    idx = self.cexit_flags.index(flag) + 1
                    msg = inform_string(rest[3]) if len(rest) >= 4 and rest[2] == "ELSE" else "0"
                    size, body = 4, [f"({self.hi(room)}+{idx})", msg]
                else:
                    raise TranslateError(f"exit shape {elts}")
            else:
                raise TranslateError(f"exit shape {elts}")
        self.arrays.append(f"Array {ident} --> ({(size - 1) * 32}+{pr}) " + " ".join(body) + ";")
        return ident

    @staticmethod
    def hi(room: str) -> str:
        return f"({room} % 128) * 256 + (-32768) * ({room} / 128)"

    def byte_list(self, owner: str, prop: str, values: list[str]) -> str:
        ident = self.symbols.get("bl", f"{owner}.{prop}", prefix=f"bl_{owner}_{prop}"[:20] + "_")
        pr = self.prop_ident(prop)
        if not 1 <= len(values) <= 8:
            raise TranslateError(f"{owner}.{prop}: property of {len(values)} bytes")
        self.arrays.append(f"Array {ident} -> 0 ({(len(values) - 1) * 32}+{pr}) " + " ".join(values) + ";")
        return ident

    def prop_value(self, o, k: str, v: ast.expr) -> str:
        ident = o.py_name
        dirs = set(self.dir_names)
        if k in dirs:
            return self.exit_array(ident, k, v)
        elts = v.elts if isinstance(v, ast.Tuple) else [v]
        if k == "GLOBAL":
            return self.byte_list(ident, k, [self.ref(e.attr) for e in elts])
        if k == "ADJECTIVE":
            ids = self.game.ctx.dictionary.adjective_ids
            nums = []
            for e in elts:
                key = e.value[:6].lower()
                if key not in ids:
                    raise TranslateError(f"adjective {e.value} has no number")
                nums.append(str(ids[key]))
            return self.byte_list(ident, k, nums)
        if k == "SYNONYM":
            return " ".join(self.word(e.value) for e in elts)
        if k == "PSEUDO":
            out = []
            for e in elts:
                if isinstance(e, ast.Constant):
                    out.append(self.word(e.value))
                else:
                    out.append(self.ref(e.attr))
            return " ".join(out)
        if k == "VTYPE" and isinstance(v, ast.Constant) and isinstance(v.value, str):
            return self.attr_ident(v.value)
        c = self.cell(v, ident)
        return c[1]

    def object_text(self, o) -> str:
        ident = self.ref(o.py_name)
        desc = o.props.get("DESC")
        name = desc.value if isinstance(desc, ast.Constant) else o.zil_name
        parts = []
        for k, v in o.props.items():
            if k in ("LOC", "DESC", "FLAGS"):
                continue
            if (
                k not in self.dir_names
                and isinstance(v, ast.Tuple)
                and v.elts
                and isinstance(v.elts[0], ast.Constant)
                and v.elts[0].value in ("PER", "TO")
            ):
                # exit-shaped data on a property that is not a dictionary direction (e.g. zork3 ENTER); never read
                if k not in self.dropped_props:
                    self.dropped_props.append(k)
                continue
            if k in self.indiv_props:
                self.init_stmts.append(f"zr_ip_{self.indiv_props.index(k)}-->{ident} = {self.prop_value(o, k, v)};")
                continue
            parts.append(f"{self.prop_ident(k)} {self.prop_value(o, k, v)}")
        flags = o.props.get("FLAGS")
        has = ""
        if flags is not None:
            fl = [e.value for e in (flags.elts if isinstance(flags, ast.Tuple) else [flags]) if isinstance(getattr(e, "value", None), str)]
            has = ("\n  has " + " ".join(self.attr_ident(f) for f in fl)) if fl else ""
        txt = f"Object {ident} {inform_string(name)}"
        if parts:
            txt += "\n  with " + ",\n       ".join(parts)
        return txt + has + ";"

    # --------------------------------------------------------------- vocab
    def vocab_tables(self) -> None:
        ctx = self.game.ctx
        zr = self.game.zr
        d = ctx.dictionary
        zr.SYMBOL("V?" + "TAKE")  # force finalisation
        # per-verb syntax tables (bytes)
        from_zr = zr  # runtime module exposing the vocab helpers
        built = None
        for modname in ("zilrt.vocab", "vocab"):
            pass
        import importlib

        vocab = importlib.import_module("zilrt.vocab")
        vocab._finalize_vocabulary()
        per_verb: list[list[list]] = [[] for _ in d.verb_names]
        loc_names = vocab._LOCATION_BITS
        for syntax in d.syntaxes:
            verb, preps, finds, locs, action, _pre, count = vocab._syntax_slots(syntax)
            idx = d.verb_index[verb[:6].lower()]

            def locexpr(t):
                if not t:
                    return "0"
                names = [self.ref(loc_names[n]) for n in t if n in loc_names]
                return "(" + "+".join(names) + ")" if names else "0"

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
        names = []
        for i, entries in enumerate(per_verb):
            entries.reverse()
            ident = self.symbols.get("verb", str(i), prefix=f"vb_{i}_x")
            body = [str(len(entries))] + [x for e in entries for x in e]
            self.arrays.append(f"Array {ident} -> " + " ".join(body) + ";")
            names.append(ident)
        self.arrays.append(f"Array {self.ref('VERBS')} --> " + " ".join(names) + ";")
        pre = ["" + str(len(d.prep_words))]
        for key in d.prep_words:
            pre += [self.word(key), str(d.prep_numbers[key])]
        self.arrays.append(f"Array {self.ref('PREPOSITIONS')} --> " + " ".join(pre) + ";")
        for gname, source in (("ACTIONS", ctx.actions.action_names), ("PREACTIONS", ctx.actions.preaction_names)):
            items = source.items() if isinstance(source, dict) else enumerate(source)
            n = len(ctx.actions.action_names)
            routines = ["0"] * max(n, 1)
            for num, rname in items:
                if rname:
                    py = vocab._identifier(rname)
                    if py in self.game.routines:
                        routines[num] = self.ref(py)
            self.arrays.append(f"Array {self.ref(gname)} --> " + " ".join(routines) + ";")

    def dictionary_data(self) -> tuple[list[str], dict]:
        d = self.game.ctx.dictionary
        pnum = {n: self.symbols.lookup("prop", n) for n in self.dir_names}
        words = {}
        lines = []
        dirvalue = {}
        # property numbers are filled in by the patcher from the compiled story
        for key, w in d.words.items():
            if not w.parts:
                continue
            rec = {"ps": sum(w.parts), "vals": []}
            valued = []
            for bit in (64, 16, 32, 8):
                if bit in w.parts:
                    val = w.parts[bit]
                    if bit == 16:
                        valued.append({"dir": str(val)})
                    else:
                        valued.append({"v": int(val)})
                    rec.setdefault("kinds", []).append(bit)
            rec["vals"] = valued
            words[key] = rec
            lines.append(f"Dictionary {self.word(key)} 0 0;")
        return lines, words

    # ----------------------------------------------------------------- main
    def generate(self) -> tuple[str, dict]:
        if self.glulx:
            return self.generate_glulx()
        g = self.game
        self.table_exprs = {
            n: gd.expr
            for n, gd in g.globals.items()
            if isinstance(gd.expr, ast.Call) and isinstance(gd.expr.func, ast.Name)
            and gd.expr.func.id in ("TABLE", "LTABLE", "ITABLE", "PTABLE", "PLTABLE")
        }
        self._log(f"target=V3 det_random={self.det_random} trace={self.trace}")
        self._log("collecting flags, properties, and directions...")
        self.collect()
        self._log(f"collected {len(self.flags)} flags, {len(self.props)} properties "
                  f"({len(self.common_order)} common, {len(self.dir_names)} directions)")
        out: list[str] = []
        out.append('Release 88;\nSerial "840726";\nConstant Story "ZORK I";\n')
        out.append("! ---- attributes")
        for f in self.flags:
            out.append(f"Attribute {self.attr_ident(f)};")
        out.append("! ---- properties")
        sizes = {"SIZE": 5}
        for p in self.common_order:
            dflt = sizes.get(p)
            out.append(f"Property {self.prop_ident(p)}" + (f" {dflt}" if dflt else "") + ";")
        # "individual" properties (ADVFCN, CONTFCN, ...) live in per-object word arrays: V3 has no room for them as
        # real properties and the raw get_prop opcode masks property numbers to 5 bits
        self.indiv_props = [p for p in self.individual if p in self.props]
        out.append("! ---- individual properties")
        for i, p in enumerate(self.indiv_props):
            out.append(f"Constant {self.prop_ident(p)} = {100 + i};")
            out.append(f"Array zr_ip_{i} --> {len(g.objects) + 6};")
        out.append("! ---- constants")
        for n, gd in g.globals.items():
            if gd.category == "const":
                try:
                    out.append(f"Constant {self.ref(n)} = {self.const_value(gd)};")
                except TranslateError as e:
                    self.errors.append(str(e))
        for n, v in PS_CONSTS.items():
            if n not in g.globals:
                out.append(f"Constant {self.ref(n)} = {v};")
        out.append(f"Constant {self.ref('LOW_DIRECTION')} = {self.prop_ident(self.dir_names[-1])};")
        out.append("! ---- globals")
        first = [n for n in ("HERE", "SCORE", "MOVES") if n in g.globals]
        order = first + [n for n, gd in g.globals.items() if gd.category != "const" and n not in first]
        self.var_global_count = len(order) + 1  # +1 for DEBUG
        for n in order:
            gd = g.globals[n]
            try:
                out.append(f"Global {self.ref(n)} = {self.var_init(gd)};")
            except TranslateError as e:
                self.errors.append(str(e))
        out.append(f"Global {self.ref('DEBUG')} = 0;")
        self.global_hook = len(out)
        self._log(f"emitting {len(g.objects)} objects and startup tree...")
        out.append("! ---- objects")
        for o in g.objects:
            try:
                out.append(self.object_text(o))
            except TranslateError as e:
                self.errors.append(f"object {o.py_name}: {e}")
        # startup tree
        moves = []
        for o in self.creation_order():
            loc = self.loc_name(o)
            if loc is not None:
                moves.append(f"    move {self.ref(o.py_name)} to {self.ref(loc)};")
        self._log(f"compiling {len(g.routines)} routines...")
        # routines
        code: list[tuple[str, str]] = []   # (module, text)
        for name, rd in g.routines.items():
            try:
                rc = RoutineCompiler(self, rd)
                code.append((rd.module, rc.compile()))
                if rd.defaults:
                    code.append((rd.module, self.wrapper(rd)))
            except (TranslateError, Exception) as e:  # noqa: BLE001
                msg = str(e) if isinstance(e, TranslateError) else f"{type(e).__name__}: {e}"
                if self.unreferenced(name):
                    self.skipped_routines.append((name, msg))
                    self.errors.append(f"note: routine {name} not translated (never used at run time): {msg}")
                else:
                    self.errors.append(f"routine {name}: {msg}")
        self._log("emitting vocabulary tables and dictionary...")
        try:
            self.vocab_tables()
        except TranslateError as e:
            self.errors.append(f"vocab: {e}")
        dict_lines, words = self.dictionary_data()
        self.dict_count = len(words)
        out.append("! ---- tables")
        out.extend(self.arrays)
        out.append("Array zr_meta --> $5A52 $4D45 $5441 " + " ".join(self.prop_ident(d) for d in self.dir_names) + ";")
        out.append("! ---- dictionary")
        out.extend(dict_lines)
        for n in self.auto_globals:
            out.append(f"Global {self.idents[n]} = 0;")
        for n in self.extra_globals:
            out.append(f"Global {n} = 0;")
        out.append("! ---- routines")
        out.extend(module_sections(code))
        # zr_Value: condition globals used by CEXITs
        cases = "".join(f"        {i}: return {self.ref(f)};\n" for i, f in enumerate(self.cexit_flags, 1))
        gets = "".join(f"        {self.prop_ident(p)}: return zr_ip_{i}-->o;\n" for i, p in enumerate(self.indiv_props))
        puts = "".join(f"        {self.prop_ident(p)}: zr_ip_{i}-->o = v;\n" for i, p in enumerate(self.indiv_props))
        out.append(f"[ zr_IGet o p;\n    switch (p) {{\n{gets}    }}\n    return 0;\n];")
        out.append(f"[ zr_IPut o p v;\n    switch (p) {{\n{puts}    }}\n    rtrue;\n];")
        out.append(f"[ zr_Value n;\n    switch (n) {{\n{cases}    }}\n    return 0;\n];")
        out.append("[ zr_Init;\n" + "\n".join(moves) + "\n" + "\n".join("    " + s for s in self.init_stmts) + "\n];")
        out.append("! ---- runtime (ZilInform.h)")
        out.append(f"Constant ZR_LOWDIR = {self.ref('LOW_DIRECTION')};")
        out.append(f"Constant ZR_PGLOBAL = {self.prop_ident('GLOBAL')};")
        out.append(f"Constant ZR_PADJ = {self.prop_ident('ADJECTIVE')};")
        out.append(f"Constant ZR_CENABLED = {self.ref('C_ENABLED_p')};")
        if self.det_random:
            out.append("Constant ZR_DET_RANDOM;")
        if self.trace:
            out.append("Constant ZR_TRACE;")
        out.append('Include "ZilInform";')
        out.append(f"[ Main; zr_Init(); {self.ref('GO')}(); ];")
        meta = {"trace": self.trace_names, "words": words, "dirs": self.dir_names, "props": {p: self.prop_ident(p) for p in self.props}}
        return "\n".join(out) + "\n", meta

    def loc_name(self, o):
        """Python name of the object's parent, or None."""
        loc = o.props.get("LOC")
        if isinstance(loc, ast.Attribute):
            return loc.attr
        if isinstance(loc, ast.Constant) and isinstance(loc.value, str):
            for p in self.game.objects:
                if p.zil_name == loc.value or p.py_name == loc.value:
                    return p.py_name
        return None

    def creation_order(self):
        """Objects in the order the Python runtime finishes creating (and MOVE-ing) them.

        The runtime builds an object lazily: evaluating its property dict creates every object
        it mentions first (depth-first, in source order), and the object is placed in the tree
        after that.  Children of a container therefore end up in this order.
        """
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

    def lint_report(self) -> list[str]:
        """Detailed build diagnostics and limit checks for the V3 backend."""
        g = self.game
        lines = ["--- zilpych lint summary (V3) ---"]
        nobj = len(g.objects)
        nflags = len(self.flags)
        ncommon = len(self.common_order)
        nglob = self.var_global_count + len(self.auto_globals) + len(self.extra_globals)
        lines.append(f"  objects      : {nobj} / 251 (Inform 6 V3 limit; Z-machine V3 raw max 255)")
        lines.append(f"  attributes   : {nflags} / 32")
        lines.append(f"  properties   : {ncommon} / {self.max_common} common ({len(self.dir_names)} directions), "
                     f"{len(self.indiv_props)} individual")
        lines.append(f"  globals (var): {nglob} / 233 "
                     f"(declared={self.var_global_count}, auto={len(self.auto_globals)}, spill={len(self.extra_globals)})")
        lines.append(f"  routines     : {len(g.routines)} (default-arg wrappers={len(self.full)}, "
                     f"skipped={len(self.skipped_routines)})")
        lines.append(f"  tables/dict  : {len(self.arrays)} arrays, {self.dict_count} dictionary words, "
                     f"{len(self.cexit_flags)} CEXIT flags")
        if self.indiv_props:
            lines.append("  individual properties: " + ", ".join(self.indiv_props))
        if self.auto_globals:
            lines.append("  LINT: auto-created undeclared globals (initialized to 0): " + ", ".join(self.auto_globals))
        if self.extra_globals:
            lines.append(f"  LINT: locals spilled to globals (>15 locals, {len(self.extra_globals)}): "
                         + ", ".join(self.extra_globals))
        if nobj > 251:
            lines.append(f"  LINT: object count {nobj} exceeds Inform 6 V3 limit (251) — use --glulx")
        elif nobj >= 245:
            lines.append(f"  LINT: object count {nobj} is close to Inform 6 V3 limit (251)")
        if nflags > 32:
            lines.append(f"  LINT: attribute count {nflags} exceeds V3 limit (32)")
        if nglob > 233:
            lines.append(f"  LINT: global variable count {nglob} exceeds Inform 6 V3 limit (233)")
        if self.skipped_routines:
            lines.append(f"  LINT: {len(self.skipped_routines)} unreferenced routine(s) skipped")
        return lines

    def wrapper(self, rd) -> str:
        ident = self.idents[rd.py_name]
        params = ["l_" + p for p in rd.params]
        lines = []
        rc = RoutineCompiler(self, rd)
        for p, e in rd.defaults.items():
            lines.append(f"    if (l_{p} == 0) l_{p} = {rc.arg(e)};")
        call = f"{self.full[rd.py_name]}(" + ", ".join(params) + ")"
        return f"[ {ident} {' '.join(params)};\n" + "\n".join(lines) + f"\n    return {call};\n];\n"

















