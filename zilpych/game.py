"""Load a zilpy-generated Python game (e.g. ``zilpy/zork1``).

Two views of the game are collected:

* a *static* view, parsed from the Python files with :mod:`ast` (routines, object
  declarations, global/constant declarations), and
* a *runtime* view obtained by importing the game with its own ``zilrt`` runtime and
  linking it, which gives the compiler-generated tables (verbs, prepositions,
  action numbering, dictionary parts of speech).
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import io
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RoutineDef:
    py_name: str
    zil_name: str
    node: ast.FunctionDef
    module: str
    params: list[str] = field(default_factory=list)
    defaults: dict[str, ast.expr] = field(default_factory=dict)   # param -> non-zero default


@dataclass
class ObjectDef:
    py_name: str
    zil_name: str
    props: dict[str, ast.expr]
    module: str
    line: int = 0


@dataclass
class GlobalDef:
    name: str
    category: str          # const | state | scratch
    expr: ast.expr
    module: str = "ZilGlobal"


class GameError(Exception):
    pass


class Game:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.entry = self._find_entry()                  # e.g. zork1 -> zork1.py
        self.modules: list[str] = []
        self.routines: dict[str, RoutineDef] = {}
        self.objects: list[ObjectDef] = []
        self.globals: dict[str, GlobalDef] = {}
        self.toplevel_sets: dict[str, ast.expr] = {}      # ZG.X = value at module level
        self.comments: dict[str, str] = {}                # module -> title string
        self.local_names: dict[str, dict[str, str]] = {}  # routine -> {python local -> ZIL local}
        self.zil_names: dict[str, str] = {}               # python name -> ZIL name
        self.warnings: list[str] = []
        self.ctx = None                                    # runtime GameContext
        self._parse()

    # ------------------------------------------------------------------ static
    def _find_entry(self) -> str:
        """The game's main file: the one that calls ``ZG.GO()``."""
        best = None
        for p in sorted(self.root.glob("*.py")):
            txt = p.read_text(encoding="utf-8")
            if "ZG.GO()" in txt:
                if p.stem == self.root.name:
                    return p.stem
                best = best or p.stem
        if best is None:
            raise GameError(f"no entry file (calling ZG.GO()) in {self.root}")
        return best

    def _read(self, name: str) -> ast.Module:
        path = self.root / f"{name}.py"
        return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

    def _parse(self) -> None:
        entry = self._read(self.entry)
        for node in entry.body:
            if isinstance(node, ast.ImportFrom) and node.module not in ("ZilRuntime", "ZilGlobal"):
                self.modules.append(node.module)
        zm = self.root / "zilmap.json"
        if zm.exists():
            data = json.loads(zm.read_text(encoding="utf-8"))
            for py, zil in data.get("locals", {}).items():
                self.local_names[py] = {pyl: zl for zl, pyl in zil.items()}
            for py, info in data.get("definitions", {}).items():
                self.zil_names[py] = info.get("zil", py)
        # global / constant declarations
        gtree = self._read("ZilGlobal")
        for node in gtree.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                f = call.func
                if (
                    isinstance(f, ast.Attribute)
                    and f.attr == "_declare"
                    and isinstance(f.value, ast.Attribute)
                    and isinstance(f.value.value, ast.Name)
                    and f.value.value.id == "ZG"
                ):
                    name = call.args[0].value
                    lam = call.args[1]
                    if not isinstance(lam, ast.Lambda):
                        raise GameError(f"unexpected declaration for {name}")
                    self.globals[name] = GlobalDef(name, f.value.attr, lam.body)
        for mod in self.modules:
            self._parse_module(mod)

    def _parse_module(self, mod: str) -> None:
        tree = self._read(mod)
        self._toplevel(tree.body, mod)

    def _init_dict(self, ref: ast.expr, body: list[ast.stmt]) -> ast.Dict:
        """The property dict of an object declared with a named init function (`def _init_X(): ... return {...}`).

        The function may set temporaries with `if <constant>: _t = a else: _t = b`; those are resolved here
        (the conditions are GLOBAL constants) and substituted into the dict.
        """
        fn = next(n for n in body if isinstance(n, ast.FunctionDef) and isinstance(ref, ast.Name) and n.name == ref.id)
        env: dict[str, ast.expr] = {}

        def const(e: ast.expr):
            if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id == "ZG" and e.attr in self.globals:
                g = self.globals[e.attr].expr
                if isinstance(g, ast.Constant):
                    return g.value
            raise GameError(f"cannot resolve condition {ast.unparse(e)} in {fn.name}")

        ret = None
        for st in fn.body:
            if isinstance(st, ast.If):
                branch = st.body if const(st.test) else st.orelse
                for b in branch:
                    if isinstance(b, ast.Assign) and isinstance(b.targets[0], ast.Name):
                        env[b.targets[0].id] = b.value
            elif isinstance(st, ast.Assign) and isinstance(st.targets[0], ast.Name):
                env[st.targets[0].id] = st.value
            elif isinstance(st, ast.Return):
                ret = st.value

        class Sub(ast.NodeTransformer):
            def visit_Name(self, n):
                return env.get(n.id, n)

        return Sub().visit(ret)

    def _toplevel(self, body: list[ast.stmt], mod: str) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom, ast.Pass)):
                continue
            if isinstance(node, ast.Break):
                continue
            if isinstance(node, ast.Expr):
                v = node.value
                if isinstance(v, ast.Constant):
                    if isinstance(v.value, str) and mod not in self.comments:
                        self.comments[mod] = v.value
                    continue
                if isinstance(v, ast.Call):
                    fn = ast.unparse(v.func)
                    if fn == "ZG.world.declare_object":
                        py_name = v.args[0].value
                        zil_name = v.args[1].value
                        lam = v.args[2]
                        d = lam.body if isinstance(lam, ast.Lambda) else self._init_dict(lam, body)
                        props = {k.value: val for k, val in zip(d.keys, d.values)}
                        self.objects.append(ObjectDef(py_name, zil_name, props, mod, node.lineno))
                    # SYNTAX / SYNONYM / BUZZ / DIRECTIONS / PROPDEF / GDECL / VERSION / PRINC ...
                    # are handled through the runtime view.
                    continue
            if isinstance(node, ast.FunctionDef):
                self._routine(node, mod)
                continue
            if isinstance(node, ast.While):
                self._toplevel(node.body, mod)
                continue
            if isinstance(node, ast.Assign):
                t = node.targets[0]
                if isinstance(t, ast.Attribute) and ast.unparse(t.value) == "ZG":
                    self.toplevel_sets[t.attr] = node.value
                    continue
                if isinstance(t, ast.Name):      # e.g. REDEFINE = True
                    continue
            self.warnings.append(f"{mod}:{getattr(node, 'lineno', '?')}: unhandled top-level {type(node).__name__}")

    def _routine(self, node: ast.FunctionDef, mod: str) -> None:
        if node.name.startswith("_init_"):          # object init function: read by _init_dict
            return
        zil = None
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and ast.unparse(d.func) == "ZG.routine":
                zil = d.args[0].value
        if zil is None:
            self.warnings.append(f"{mod}:{node.lineno}: function {node.name} has no @ZG.routine decorator")
            zil = node.name
        rd = RoutineDef(node.name, zil, node, mod)
        rd.params = [a.arg for a in node.args.args]
        # optional-argument prologue:  if X is None:  X = <default>
        n = len(rd.params)
        for st in node.body[:n]:
            if (
                isinstance(st, ast.If)
                and isinstance(st.test, ast.Compare)
                and len(st.test.ops) == 1
                and isinstance(st.test.ops[0], ast.Is)
                and isinstance(st.test.left, ast.Name)
                and len(st.body) == 1
                and isinstance(st.body[0], ast.Assign)
                and not st.orelse
            ):
                var = st.test.left.id
                val = st.body[0].value
                if not (isinstance(val, ast.Constant) and val.value in (False, 0, None)):
                    rd.defaults[var] = val
        self.routines[node.name] = rd
        self.zil_names.setdefault(node.name, zil)

    # ----------------------------------------------------------------- runtime
    def load_runtime(self) -> None:
        """Import the generated game with its own runtime and link it."""
        sys.path.insert(0, str(self.root))
        cwd = os.getcwd()
        os.chdir(self.root)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                importlib.import_module(self.entry)
                zr = importlib.import_module("ZilRuntime")
                zr.ZG._link()
                self.ctx = zr.get_context()
                self.zr = zr
                self._apply_source_fixes()
        finally:
            os.chdir(cwd)

    def _apply_source_fixes(self) -> None:
        """zilpy repairs a few bugs of the original ZIL when it initialises a GLOBAL (``zilrt.source_fixes``).

        The generated Inform source must start from the repaired value, or it would reproduce the original bug
        (e.g. Zork III's ``YUKS`` table lacking the leading counter word that PICK-ONE expects).
        """
        try:
            fixes = importlib.import_module("zilrt.source_fixes")._SOURCE_FIXES
        except (ImportError, AttributeError):
            return
        for name in fixes:
            gd = self.globals.get(name)
            if gd is None:
                continue
            try:
                value = getattr(self.zr.ZG, name)
                words = [self.zr.GET(value, i) for i in range(value.size() // 2)]
            except Exception:  # noqa: BLE001 - not a plain table: keep the source expression
                continue
            if words and words[0] == len(words) - 1 and all(isinstance(w, (int, str)) and not isinstance(w, bool) for w in words):
                call = "LTABLE(" + ", ".join(repr(w) for w in words[1:]) + ")"
                gd.expr = ast.parse(call, mode="eval").body

