"""Translate the Python routine bodies into Inform 6 routines."""

from __future__ import annotations

import ast
import re

from .game import RoutineDef

MAX_LOCALS = 15

PURE_BUILTINS = {
    "GET", "GETB", "REST", "BACK", "LOC", "FIRST_p", "NEXT_p", "IN_p", "FSET_p", "GETP", "GETPT",
    "PTSIZE", "BTST", "ABS", "WORD", "Flag", "SYMBOL", "VERB_p", "PRSO_p", "PRSI_p", "ROOM_p",
    "FLAMING_p", "OPENABLE_p", "BSET_p", "NTH", "VALUE",
}


class TranslateError(Exception):
    pass


# Builtins that are statements in Inform; as a Python expression they yield True.
STMT_BUILTINS = {
    "TELL", "PRINT", "PRINTI", "PRINTB", "PRINTD", "PRINTN", "PRINTC", "PRINTA", "CRLF", "PRINC",
    "PUT", "PUTB", "PUTP", "MOVE", "REMOVE", "FSET", "FCLEAR", "BSET", "BCLEAR", "ENABLE",
    "QUIT", "RESTART", "READ", "DIROUT", "DIRIN", "USL", "BUFOUT", "HLIGHT", "SCREEN", "SPLIT",
    "CLEAR", "CURSET", "ERASE", "SOUND",
}

_CMP = {
    ast.Eq: "==", ast.NotEq: "~=", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">=",
}
_BIN = {
    ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.FloorDiv: "/", ast.Mod: "%",
    ast.BitAnd: "&", ast.BitOr: "|",
}

TELL_TOKENS = {
    "CR": "nl", "CRLF": "nl",
    "D": "obj", "DESC": "obj", "OBJ": "obj", "O": "obj",
    "A": "art", "AN": "art",
    "N": "num", "NUM": "num",
    "C": "chr", "CHR": "chr", "CHAR": "chr",
}


def inform_string(text: str) -> str:
    """Quote ``text`` as an Inform 6 string literal."""
    out = []
    for ch in text:
        o = ord(ch)
        if ch == '"':
            out.append("~")
        elif ch == "\n":
            out.append("^")
        elif ch == "\t":
            out.append("    ")
        elif ch in "~^@\\":
            out.append(f"@@{o}")
        elif 32 <= o < 127:
            out.append(ch)
        else:
            raise TranslateError(f"cannot represent character {ch!r} in an Inform string")
    return '"' + "".join(out) + '"'


class RoutineCompiler:
    def __init__(self, gen, rd: RoutineDef):
        self.g = gen
        self.rd = rd
        self.lines: list[str] = []
        self.ind = 1
        self.pre: list[str] = []
        self.tmp_names: list[str] = []
        self.tmp_i = 0
        self.synth: dict[str, str] = {}
        self.locals: dict[str, str] = {}
        self.assigned_as_param: set[str] = set()
        self._collect_locals()

    # ---------------------------------------------------------------- locals
    def _collect_locals(self) -> None:
        names: list[str] = list(self.rd.params)
        for n in ast.walk(self.rd.node):
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id not in names:
                names.append(n.id)
        zmap = self.g.game.local_names.get(self.rd.py_name, {})
        used: set[str] = set()
        for py in names:
            base = zmap.get(py, py)
            if base.endswith("_l") and base[:-2] not in names:
                base = base[:-2]
            ident = "l_" + base.replace("-", "_").replace("?", "_p")
            ident = "".join(c if (c.isalnum() or c == "_") else "_" for c in ident)
            cand = ident
            n = 1
            while cand.lower() in used or cand.lower() in self.g.symbols.taken:
                n += 1
                cand = f"{ident}_{n}"
            used.add(cand.lower())
            self.locals[py] = cand

    def new_tmp(self) -> str:
        self.tmp_i += 1
        name = f"l__t{self.tmp_i}"
        if name not in self.tmp_names:
            self.tmp_names.append(name)
        return name

    # -------------------------------------------------- evaluation-order helpers
    # Inform evaluates call arguments and binary-operator operands right to left, Python
    # left to right.  Where side effects could be observed, operands are spilled to temps.
    def impure(self, node: ast.expr) -> bool:
        for n in ast.walk(node):
            if isinstance(n, ast.NamedExpr):
                return True
            if isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name) and f.id in PURE_BUILTINS:
                    continue
                return True
        return False

    def nonconst(self, node: ast.expr) -> bool:
        if isinstance(node, ast.Constant):
            return False
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
            return self.g.kinds.get(node.attr) not in ("const", "object", "routine", "array")
        return True

    def spill(self, nodes: list) -> list:
        nc = [self.nonconst(n) for n in nodes]
        if not (any(self.impure(n) for n in nodes) and sum(nc) >= 2):
            return list(nodes)
        last = max(i for i, x in enumerate(nc) if x)
        out = []
        for i, n in enumerate(nodes):
            if nc[i] and i < last:
                e = self.arg(n)
                t = self.new_tmp()
                self.pre.append(f"{t} = {e};")
                key = f"$t{len(self.synth)}"
                self.synth[key] = t
                out.append(ast.Name(id=key, ctx=ast.Load()))
            else:
                out.append(n)
        return out

    def capture(self, fn, *a):
        saved = self.pre
        self.pre = []
        e = fn(*a)
        out = self.pre
        self.pre = saved
        return out, e

    def lift_boolop(self, n: ast.BoolOp, fn) -> str:
        """Translate and/or into statements assigning a temp (keeps short-circuit and value semantics)."""
        t = self.new_tmp()
        is_and = isinstance(n.op, ast.And)
        parts = [self.capture(fn, v) for v in n.values]
        self.pre.extend(parts[0][0])
        self.pre.append(f"{t} = {parts[0][1]};")
        for pre, e in parts[1:]:
            guard = t if is_and else f"~~{t}"
            self.pre.append(f"if ({guard}) {{")
            self.pre.extend("    " + x for x in pre)
            self.pre.append(f"    {t} = {e};")
            self.pre.append("}")
        return t

    # ----------------------------------------------------------------- output
    def emit(self, line: str) -> None:
        self.lines.append("    " * self.ind + line)

    def flush_pre(self) -> None:
        for p in self.pre:
            self.emit(p)
        self.pre = []

    # ------------------------------------------------------------ expressions
    def ex(self, node: ast.expr) -> str:
        """Translate an expression evaluated for its value."""
        m = getattr(self, "x_" + type(node).__name__, None)
        if m is None:
            raise TranslateError(f"unsupported expression {type(node).__name__}: {ast.unparse(node)[:80]}")
        return m(node)

    def cond(self, node: ast.expr) -> str:
        """Translate an expression evaluated for its truth."""
        if isinstance(node, ast.BoolOp):
            parts = [self.capture(self.cond, v) for v in node.values]
            if not any(p for p, _ in parts):
                op = " && " if isinstance(node.op, ast.And) else " || "
                return "(" + op.join(e for _, e in parts) + ")"
            return self.lift_boolop(node, self.cond)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return "(~~" + self.paren(self.cond(node.operand)) + ")"
        return self.ex(node)

    @staticmethod
    def paren(s: str) -> str:
        return s if (s.startswith("(") and s.endswith(")") and _balanced(s)) else f"({s})"

    def x_Constant(self, n: ast.Constant) -> str:
        v = n.value
        if v is None or v is False:
            return "0"
        if v is True:
            return "1"
        if isinstance(v, int):
            return str(v) if v >= 0 else f"({v})"
        if isinstance(v, str):
            return str(self.g.str_h(v)) if self.g.glulx else inform_string(v)
        raise TranslateError(f"unsupported constant {v!r}")

    def x_Name(self, n: ast.Name) -> str:
        if n.id in self.synth:
            return self.synth[n.id]
        if n.id in self.locals:
            return self.locals[n.id]
        return self.g.builtin_name(n.id)

    def x_Attribute(self, n: ast.Attribute) -> str:
        if isinstance(n.value, ast.Name) and n.value.id == "ZG":
            return self.g.ref(n.attr)
        raise TranslateError(f"unsupported attribute {ast.unparse(n)}")

    def x_BinOp(self, n: ast.BinOp) -> str:
        op = _BIN.get(type(n.op))
        if op is None and isinstance(n.op, ast.BitXor) and self.g.glulx:
            l, r = self.spill([n.left, n.right])
            return f"zr_Xor({self.ex(l)}, {self.ex(r)})"
        if op is None:
            raise TranslateError(f"unsupported operator {type(n.op).__name__}")
        l, r = self.spill([n.left, n.right])
        return f"({self.ex(l)} {op} {self.ex(r)})"

    def x_UnaryOp(self, n: ast.UnaryOp) -> str:
        if isinstance(n.op, ast.USub):
            if isinstance(n.operand, ast.Constant) and isinstance(n.operand.value, int):
                return f"({-n.operand.value})"
            return f"(-{self.paren(self.ex(n.operand))})"
        if isinstance(n.op, ast.Not):
            return "(~~" + self.paren(self.cond(n.operand)) + ")"
        if isinstance(n.op, ast.Invert):
            return f"(~{self.paren(self.ex(n.operand))})"
        raise TranslateError(f"unsupported unary {type(n.op).__name__}")

    def x_Compare(self, n: ast.Compare) -> str:
        if len(n.ops) != 1:
            raise TranslateError("chained comparison")
        op, right = n.ops[0], n.comparators[0]
        left = n.left
        if isinstance(op, (ast.Is, ast.IsNot)):
            # `X is None`: argument not supplied (V3 cannot tell; zero means unassigned)
            if not (isinstance(right, ast.Constant) and right.value is None):
                raise TranslateError("`is` with a non-None operand")
            return f"({self.ex(left)} {'==' if isinstance(op, ast.Is) else '~='} 0)"
        if isinstance(op, (ast.In, ast.NotIn)):
            if not isinstance(right, ast.Tuple):
                raise TranslateError("`in` with a non-tuple operand")
            items = " or ".join(self.arg(e) for e in right.elts)
            s = f"({self.arg(left)} == {items})"
            return s if isinstance(op, ast.In) else f"(~~{s})"
        sym = _CMP.get(type(op))
        if sym is None:
            raise TranslateError(f"unsupported comparison {type(op).__name__}")
        left, right = self.spill([left, right])
        return f"({self.arg(left)} {sym} {self.arg(right)})"

    def x_BoolOp(self, n: ast.BoolOp) -> str:
        """"and" / "or" used for their value: lift into statements (ZIL AND/OR semantics)."""
        return self.lift_boolop(n, self.ex)

    def x_NamedExpr(self, n: ast.NamedExpr) -> str:
        return f"({self.locals[n.target.id]} = {self.ex(n.value)})"

    def arg(self, node: ast.expr) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in self.g.dir_names:
            return self.g.prop_ident(node.value)
        return self.ex(node)

    def x_Call(self, n: ast.Call) -> str:
        return self.call(n, as_stmt=False)

    # ------------------------------------------------------------------ calls
    def call(self, n: ast.Call, as_stmt: bool) -> str:
        f = n.func
        args = n.args
        if n.keywords:
            raise TranslateError("keyword arguments are not supported")
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "ZG":
            name = f.attr
            if name == "_set":                      # ZG._set('NAME', value)
                tgt = args[0].value
                s = f"{self.g.ref(tgt, store=True)} = {self.ex(args[1])}"
                return s if as_stmt else f"({s})"
            args = self.spill(args)
            return self.g.call_routine(name, [self.arg(a) for a in args], self)
        if isinstance(f, ast.Name):
            from .builtins import call_builtin
            if f.id not in ("TELL", "Flag", "WORD", "SYMBOL", "VERB_p"):
                args = self.spill(args)
            return call_builtin(self, f.id, args, as_stmt)
        raise TranslateError(f"unsupported call {ast.unparse(n)[:80]}")

    # ------------------------------------------------------------- statements
    def block(self, stmts: list[ast.stmt]) -> None:
        for s in stmts:
            self.stmt(s)
            if isinstance(s, (ast.Return, ast.Raise)):
                break  # anything after an unconditional return is dead code

    def stmt(self, node: ast.stmt) -> None:
        self.tmp_i = 0
        m = getattr(self, "s_" + type(node).__name__, None)
        if m is None:
            raise TranslateError(f"unsupported statement {type(node).__name__} at line {node.lineno}")
        m(node)

    def s_Pass(self, n: ast.Pass) -> None:
        self.emit(";")

    def s_Break(self, n: ast.Break) -> None:
        self.emit("break;")

    def s_Continue(self, n: ast.Continue) -> None:
        self.emit("continue;")

    def s_Expr(self, n: ast.Expr) -> None:
        v = n.value
        if isinstance(v, ast.Constant):
            return                       # stray string / comment
        if isinstance(v, ast.Call):
            s = self.call(v, as_stmt=True)
            self.flush_pre()
            for part in s.split("\n"):
                if part.strip():
                    self.emit(part if part.rstrip().endswith((";", "}", "{")) else part + ";")
            return
        if isinstance(v, ast.BoolOp):
            # `A and B(...)`  /  `A or B(...)`  as a statement
            if len(v.values) < 2:
                raise TranslateError("degenerate BoolOp statement")
            self.s_boolop_stmt(v)
            return
        if isinstance(v, ast.Tuple):                 # `(ZG._set('X', v),)`: a comma-wrapped statement list
            for e in v.elts:
                self.s_Expr(ast.Expr(e))
            return
        if isinstance(v, (ast.Attribute, ast.Name)) or not self.impure(v):
            return
        if isinstance(v, ast.NamedExpr):
            self.emit(f"{self.ex(v)};")
            return
        raise TranslateError(f"unsupported expression statement {ast.unparse(v)[:80]}")

    def s_boolop_stmt(self, v: ast.BoolOp) -> None:
        is_and = isinstance(v.op, ast.And)
        conds = v.values[:-1]
        last = v.values[-1]
        c = self.cond(conds[0] if len(conds) == 1 else ast.BoolOp(op=v.op, values=conds))
        if not is_and:
            c = "(~~" + self.paren(c) + ")"
        self.flush_pre()
        self.emit(f"if ({c}) {{")
        self.ind += 1
        if isinstance(last, ast.Call):
            s = self.call(last, as_stmt=True)
            self.flush_pre()
            for part in s.split("\n"):
                if part.strip():
                    self.emit(part if part.rstrip().endswith((";", "}", "{")) else part + ";")
        elif isinstance(last, ast.BoolOp):
            self.s_boolop_stmt(last)
        else:
            self.emit(f"{self.ex(last)};")
            self.flush_pre()
        self.ind -= 1
        self.emit("}")

    def s_Assign(self, n: ast.Assign) -> None:
        if len(n.targets) != 1:
            raise TranslateError("multiple assignment targets")
        t = n.targets[0]
        if isinstance(t, ast.Name):
            lhs = self.locals[t.id]
        elif isinstance(t, ast.Attribute) and ast.unparse(t.value) == "ZG":
            lhs = self.g.ref(t.attr, store=True)
        else:
            raise TranslateError(f"unsupported assignment target {ast.unparse(t)}")
        rhs = self.arg(n.value)
        self.flush_pre()
        self.emit(f"{lhs} = {rhs};")

    def s_Return(self, n: ast.Return) -> None:
        v = n.value
        if v is None:
            self.emit("rfalse;")
            return
        if isinstance(v, ast.Constant):
            if v.value is True or (isinstance(v.value, int) and v.value == 1 and not isinstance(v.value, bool)):
                self.emit("rtrue;")
                return
            if v.value in (False, None, 0):
                self.emit("rfalse;")
                return
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in STMT_BUILTINS:
            s = self.call(v, as_stmt=True)
            self.flush_pre()
            for part in s.split("\n"):
                if part.strip():
                    self.emit(part if part.rstrip().endswith((";", "}", "{")) else part + ";")
            self.emit("rtrue;")
            return
        e = self.ex(v)
        self.flush_pre()
        self.emit(f"return {e};")

    def s_If(self, n: ast.If, first: bool = True) -> None:
        c = self.cond(n.test)
        if first:
            self.flush_pre()
            self.emit(f"if ({c}) {{")
        self.ind += 1
        self.block(n.body)
        self.ind -= 1
        orelse = n.orelse
        if not orelse:
            self.emit("}")
            return
        if len(orelse) == 1 and isinstance(orelse[0], ast.If):
            # try `else if`; if the nested test needs lifted statements use a plain else block
            sub = orelse[0]
            saved_pre = self.pre
            self.pre = []
            c2 = self.cond(sub.test)
            if not self.pre:
                self.pre = saved_pre
                self.emit(f"}} else if ({c2}) {{")
                self.s_If_rest(sub)
                return
            self.pre = saved_pre
        self.emit("} else {")
        self.ind += 1
        self.block(orelse)
        self.ind -= 1
        self.emit("}")

    def s_If_rest(self, n: ast.If) -> None:
        """Body/else of an `else if` whose header has already been written."""
        self.ind += 1
        self.block(n.body)
        self.ind -= 1
        orelse = n.orelse
        if not orelse:
            self.emit("}")
            return
        if len(orelse) == 1 and isinstance(orelse[0], ast.If):
            sub = orelse[0]
            saved_pre = self.pre
            self.pre = []
            c2 = self.cond(sub.test)
            if not self.pre:
                self.pre = saved_pre
                self.emit(f"}} else if ({c2}) {{")
                self.s_If_rest(sub)
                return
            self.pre = saved_pre
        self.emit("} else {")
        self.ind += 1
        self.block(orelse)
        self.ind -= 1
        self.emit("}")

    def s_While(self, n: ast.While) -> None:
        if isinstance(n.test, ast.Constant) and n.test.value is True:
            self.emit("for (::) {")
        else:
            pre, c = self.capture(self.cond, n.test)
            if pre:
                self.emit("for (::) {")
                self.ind += 1
                for p in pre:
                    self.emit(p)
                self.emit(f"if ({self.paren('~~' + self.paren(c))}) break;")
                self.ind -= 1
            else:
                self.emit(f"while ({c}) {{")
        self.ind += 1
        self.block(n.body)
        self.ind -= 1
        self.emit("}")

    # ---------------------------------------------------------------- routine
    def compile(self) -> str:
        rd = self.rd
        body = list(rd.node.body)
        # drop the optional-argument prologue (handled by the call-site/wrapper scheme)
        n = len(rd.params)
        k = 0
        while k < len(body) and k < n and _is_default_prologue(body[k]):
            k += 1
        body = body[k:]
        # drop leading `X = 0` initialisations of non-parameter locals (Z-machine locals start at 0)
        while body and _is_zero_init(body[0], rd.params):
            body = body[1:]
        if self.g.trace:
            self.emit(f"zr_Tr({self.g.trace_id(rd.py_name)});")
        self.block(body)
        # Python falls off the end returning None (false); Inform would return true
        if not (self.lines and self.lines[-1].strip() in ("rtrue;", "rfalse;")) :
            self.emit("rfalse;")
        locs = list(self.locals.values()) + self.tmp_names
        MAX_LOCALS = 32 if self.g.glulx else 15
        if len(locs) > MAX_LOCALS:
            # move surplus non-parameter locals into globals (valid only for non-recursive routines)
            if self.g.is_recursive(rd.py_name):
                raise TranslateError(f"routine {rd.py_name} needs {len(locs)} locals (max {MAX_LOCALS}) and is recursive")
            spill = [l for l in locs[MAX_LOCALS:] if l not in {self.locals[p] for p in rd.params if p in self.locals}]
            if len(locs) - len(spill) > MAX_LOCALS:
                raise TranslateError(f"routine {rd.py_name} needs {len(locs)} locals (max {MAX_LOCALS})")
            inits = []
            for l in spill:
                gname = self.g.spill_global(rd.py_name, l)
                pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(l)}(?![A-Za-z0-9_])")
                self.lines = [pat.sub(gname, ln) for ln in self.lines]
                inits.append(f"    {gname} = 0;")
                locs.remove(l)
            self.lines = inits + self.lines
        ident = self.g.routine_ident(rd.py_name)
        head = f"[ {ident}" + "".join(" " + l for l in locs) + ";"
        zil = rd.zil_name
        return f"! ZIL: <ROUTINE {zil}>  ({rd.module}.py:{rd.node.lineno})\n{head}\n" + "\n".join(self.lines) + "\n];\n"


def _is_default_prologue(st: ast.stmt) -> bool:
    return (
        isinstance(st, ast.If)
        and isinstance(st.test, ast.Compare)
        and len(st.test.ops) == 1
        and isinstance(st.test.ops[0], ast.Is)
        and isinstance(st.test.left, ast.Name)
        and len(st.body) == 1
        and isinstance(st.body[0], ast.Assign)
        and not st.orelse
    )


def _is_zero_init(st: ast.stmt, params: list[str]) -> bool:
    if not (isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name)):
        return False
    if st.targets[0].id in params:
        return False
    v = st.value
    return isinstance(v, ast.Constant) and (v.value is False or v.value is None or (isinstance(v.value, int) and v.value == 0 and not isinstance(v.value, bool)))


def _balanced(s: str) -> bool:
    """True if the outermost parentheses of ``s`` enclose the whole string."""
    depth = 0
    in_str = False
    for i, c in enumerate(s):
        if c == '"':
            in_str = not in_str
        if in_str:
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0 and i != len(s) - 1:
                return False
    return depth == 0









