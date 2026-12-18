"""Translate Python routine bodies (from zilpy) into ZAP assembly routines."""

from __future__ import annotations

import ast
import re

from .emit_code import (
    PURE_BUILTINS,
    STMT_BUILTINS,
    TELL_TOKENS,
    TranslateError,
    _is_default_prologue,
    _is_zero_init,
)
from .game import RoutineDef

MAX_LOCALS = 15

VALUE_STMTS = {
    "FSET", "FCLEAR", "MOVE", "REMOVE", "PUT", "PUTB", "PUTP", "BSET", "BCLEAR",
    "TELL", "PRINT", "PRINTI", "PRINTB", "PRINTN", "PRINTC", "PRINTD", "PRINTA",
    "CRLF", "READ", "BUFOUT", "HLIGHT", "SCREEN", "SPLIT", "CLEAR", "CURSET",
    "ERASE", "USL", "DIROUT", "DIRIN", "PRINC",
}

_BIN_OP = {
    ast.Add: "ADD",
    ast.Sub: "SUB",
    ast.Mult: "MUL",
    ast.FloorDiv: "DIV",
    ast.Mod: "MOD",
    ast.BitAnd: "BAND",
    ast.BitOr: "BOR",
}


def zap_string(text: str) -> str:
    """Quote ``text`` as a ZAP string literal (double-quotes doubled, tabs expanded)."""
    out: list[str] = []
    for ch in text:
        o = ord(ch)
        if ch == '"':
            out.append('""')
        elif ch == "\n":
            out.append("\n")
        elif ch == "\t":
            out.append("    ")
        elif 32 <= o < 127:
            out.append(ch)
        else:
            raise TranslateError(f"cannot represent character {ch!r} in a ZAP string")
    return '"' + "".join(out) + '"'


class ZapRoutineCompiler:
    def __init__(self, gen, rd: RoutineDef):
        self.g = gen
        self.rd = rd
        self.lines: list[str] = []
        self.locals: dict[str, str] = {}
        self.tmp_names: list[str] = []
        self.tmp_i = 0
        self.lbl_i = 0
        self.loop_stack: list[tuple[str, str]] = []  # (continue_lbl, break_lbl)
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
            ident = "L-" + base.replace("_", "-").replace("?", "-P").upper()
            ident = "".join(c if (c.isalnum() or c == "-") else "-" for c in ident)
            cand = ident
            n = 1
            while cand in used or cand in self.g.taken:
                n += 1
                cand = f"{ident}_{n}"
            used.add(cand)
            self.locals[py] = cand

    def new_tmp(self) -> str:
        self.tmp_i += 1
        name = f"L--T{self.tmp_i}"
        if name not in self.tmp_names:
            self.tmp_names.append(name)
        return name

    def new_lbl(self, prefix: str = "?L") -> str:
        self.lbl_i += 1
        return f"{prefix}{self.lbl_i}"

    def emit(self, inst: str) -> None:
        self.lines.append("\t" + inst)

    def emit_lbl(self, lbl: str) -> None:
        self.lines.append(f"{lbl}:")

    # -------------------------------------------------------------- operands
    def _is_const_operand(self, node: ast.expr) -> str | None:
        """Return a ZAP immediate/constant operand string if ``node`` needs no evaluation."""
        if isinstance(node, ast.Constant):
            v = node.value
            if v is None or v is False:
                return "0"
            if v is True:
                return "1"
            if isinstance(v, int):
                return str(v)
            if isinstance(v, str):
                return self.g.str_label(v)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, int):
                return str(-node.operand.value)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
            k = self.g.kinds.get(node.attr)
            if k in ("const", "object", "routine", "array"):
                return self.g.ref(node.attr)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            if fn == "Flag" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant):
                return self.g.attr_ident(node.args[0].value)
            if fn == "WORD" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant):
                return self.g.word_label(node.args[0].value)
            if fn == "SYMBOL" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant):
                return self.g.symbol(node.args[0].value)
            if fn == "ASCII" and len(node.args) == 1 and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                return str(ord(node.args[0].value[0]))
        return None

    def _is_var_operand(self, node: ast.expr) -> str | None:
        """Return a ZAP variable operand (local or global) if ``node`` is a plain variable read."""
        if isinstance(node, ast.Name):
            if node.id in self.locals:
                return self.locals[node.id]
            return self.g.builtin_name(node.id)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "ZG":
            return self.g.ref(node.attr)
        return None

    def _impure(self, node: ast.expr) -> bool:
        for n in ast.walk(node):
            if isinstance(n, ast.NamedExpr):
                return True
            if isinstance(n, ast.Call):
                f = n.func
                if isinstance(f, ast.Name) and f.id in PURE_BUILTINS:
                    continue
                return True
        return False

    def _arg_const(self, node: ast.expr) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in self.g.dir_names:
            return self.g.prop_ident(node.value)
        return self._is_const_operand(node)

    def eval_args(self, nodes: list[ast.expr], dir_as_prop: bool = False) -> list[str]:
        """Evaluate ``nodes`` left-to-right into ZAP operands without ever stacking two values.

        At most one operand (the last non-trivial one) uses ``STACK``; any earlier non-trivial
        operand (or variable read before an impure later operand) is saved in a temporary local.
        """
        n = len(nodes)
        if n == 0:
            return []
        # Check if any later node is impure for each position
        later_impure = [False] * n
        seen_impure = False
        for i in range(n - 1, -1, -1):
            later_impure[i] = seen_impure
            if self._impure(nodes[i]):
                seen_impure = True

        # Classify each node: const | var | expr
        ops: list[str | None] = []
        needs_eval: list[bool] = []
        for i, nd in enumerate(nodes):
            c = self._arg_const(nd) if dir_as_prop else self._is_const_operand(nd)
            if c is not None:
                ops.append(c)
                needs_eval.append(False)
                continue
            v = self._is_var_operand(nd)
            if v is not None and not later_impure[i]:
                ops.append(v)
                needs_eval.append(False)
                continue
            ops.append(None)
            needs_eval.append(True)

        # The last index that needs evaluation can safely use STACK
        last_eval = max((i for i, f in enumerate(needs_eval) if f), default=-1)
        saved_tmp = self.tmp_i
        out: list[str] = []
        for i, nd in enumerate(nodes):
            if not needs_eval[i]:
                out.append(ops[i])  # type: ignore[arg-type]
            elif i == last_eval:
                out.append(self.eval_op(nd, allow_stack=True, dir_as_prop=dir_as_prop))
            else:
                t = self.new_tmp()
                self.eval_to(nd, t, dir_as_prop=dir_as_prop)
                out.append(t)
        # Note: temps remain valid until the caller emits the instruction consuming ``out``.
        # Caller resets tmp_i at statement boundary.
        _ = saved_tmp
        return out

    def eval_op(self, node: ast.expr, allow_stack: bool = True, dir_as_prop: bool = False) -> str:
        """Evaluate ``node`` and return the operand holding its value (const, var, STACK, or temp)."""
        c = self._arg_const(node) if dir_as_prop else self._is_const_operand(node)
        if c is not None:
            return c
        v = self._is_var_operand(node)
        if v is not None:
            return v
        dst = "STACK" if allow_stack else self.new_tmp()
        self.eval_to(node, dst, dir_as_prop=dir_as_prop)
        return dst

    # ------------------------------------------------------------ expressions
    def eval_to(self, node: ast.expr, target: str, dir_as_prop: bool = False) -> None:
        """Emit ZAP instructions that evaluate ``node`` and store the result in ``target``."""
        c = self._arg_const(node) if dir_as_prop else self._is_const_operand(node)
        if c is not None:
            self._store(target, c)
            return
        v = self._is_var_operand(node)
        if v is not None:
            self._store(target, v)
            return

        if isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.USub):
                op = self.eval_op(node.operand)
                self.emit(f"SUB 0,{op} >{target}")
                return
            if isinstance(node.op, ast.Invert):
                op = self.eval_op(node.operand)
                self.emit(f"BCOM {op} >{target}")
                return
            if isinstance(node.op, ast.Not):
                self._bool_to(node, target)
                return
            raise TranslateError(f"unsupported unary {type(node.op).__name__}")

        if isinstance(node, ast.BinOp):
            zop = _BIN_OP.get(type(node.op))
            if zop is None:
                raise TranslateError(f"unsupported operator {type(node.op).__name__}")
            a, b = self.eval_args([node.left, node.right])
            self.emit(f"{zop} {a},{b} >{target}")
            return

        if isinstance(node, ast.Compare):
            self._bool_to(node, target)
            return

        if isinstance(node, ast.BoolOp):
            # Python/ZIL value-preserving short-circuit:
            # `A and B`: if A is 0 -> result is 0; else B
            # `A or B`:  if A != 0 -> result is A; else B
            is_and = isinstance(node.op, ast.And)
            t = target if target != "STACK" else self.new_tmp()
            end_lbl = self.new_lbl()
            for i, val in enumerate(node.values):
                self.eval_to(val, t)
                if i < len(node.values) - 1:
                    self.emit(f"ZERO? {t} {'/' if is_and else chr(92)}{end_lbl}")
            self.emit_lbl(end_lbl)
            if target == "STACK":
                self._store("STACK", t)
            return

        if isinstance(node, ast.NamedExpr):
            lhs = self.locals[node.target.id]
            self.eval_to(node.value, lhs)
            if target != lhs:
                self._store(target, lhs)
            return

        if isinstance(node, ast.Call):
            self.emit_call(node, target=target)
            return

        raise TranslateError(f"unsupported expression {type(node).__name__}: {ast.unparse(node)[:80]}")

    def _store(self, target: str, val: str) -> None:
        if target == "STACK":
            self.emit(f"PUSH {val}")
        elif target != val:
            self.emit(f"SET '{target},{val}")

    def _bool_to(self, node: ast.expr, target: str) -> None:
        """Materialize a boolean condition as 1 or 0 into ``target``."""
        t_lbl = self.new_lbl()
        end_lbl = self.new_lbl()
        self.emit_branch(node, t_lbl, sense=True)
        self._store(target, "0")
        self.emit(f"JUMP {end_lbl}")
        self.emit_lbl(t_lbl)
        self._store(target, "1")
        self.emit_lbl(end_lbl)

    def _is_const_obj(self, node: ast.expr) -> bool:
        """True if ``node`` is a statically known non-zero object constant."""
        return (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "ZG"
            and self.g.kinds.get(node.attr) == "object"
        )

    def _jump(self, label: str) -> None:
        if label == "TRUE":
            self.emit("RTRUE")
        elif label == "FALSE":
            self.emit("RFALSE")
        else:
            self.emit(f"JUMP {label}")

    # --------------------------------------------------------------- branches
    def emit_branch(self, node: ast.expr, label: str, sense: bool) -> None:
        """Jump to ``label`` if ``node`` evaluates to ``sense`` (True/False)."""
        br = "/" if sense else "\\"
        inv = "\\" if sense else "/"

        if isinstance(node, ast.Constant):
            truth = bool(node.value)
            if truth == sense:
                self._jump(label)
            return

        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            self.emit_branch(node.operand, label, not sense)
            return

        if isinstance(node, ast.BoolOp):
            is_and = isinstance(node.op, ast.And)
            if is_and and sense:
                # jump to label iff ALL are true
                skip = self.new_lbl()
                for v in node.values[:-1]:
                    self.emit_branch(v, skip, False)
                self.emit_branch(node.values[-1], label, True)
                self.emit_lbl(skip)
                return
            if is_and and not sense:
                # jump to label if ANY is false
                for v in node.values:
                    self.emit_branch(v, label, False)
                return
            if (not is_and) and sense:
                # jump to label if ANY is true
                for v in node.values:
                    self.emit_branch(v, label, True)
                return
            # (not is_and) and not sense: jump to label iff ALL are false
            skip = self.new_lbl()
            for v in node.values[:-1]:
                self.emit_branch(v, skip, True)
            self.emit_branch(node.values[-1], label, False)
            self.emit_lbl(skip)
            return

        if isinstance(node, ast.Compare):
            if len(node.ops) != 1:
                raise TranslateError("chained comparison")
            op, right = node.ops[0], node.comparators[0]
            left = node.left
            if isinstance(op, (ast.Is, ast.IsNot)):
                if not (isinstance(right, ast.Constant) and right.value is None):
                    raise TranslateError("`is` with a non-None operand")
                x = self.eval_op(left)
                is_zero = isinstance(op, ast.Is)
                self.emit(f"ZERO? {x} {br if is_zero else inv}{label}")
                return
            if isinstance(op, (ast.In, ast.NotIn)):
                if not isinstance(right, ast.Tuple):
                    raise TranslateError("`in` with a non-tuple operand")
                want_in = isinstance(op, ast.In)
                self._emit_equal_any(left, list(right.elts), label, sense if want_in else (not sense), dir_as_prop=True)
                return
            a, b = self.eval_args([left, right], dir_as_prop=True)
            if isinstance(op, ast.Eq):
                if b == "0":
                    self.emit(f"ZERO? {a} {br}{label}")
                elif a == "0":
                    self.emit(f"ZERO? {b} {br}{label}")
                else:
                    self.emit(f"EQUAL? {a},{b} {br}{label}")
                return
            if isinstance(op, ast.NotEq):
                if b == "0":
                    self.emit(f"ZERO? {a} {inv}{label}")
                elif a == "0":
                    self.emit(f"ZERO? {b} {inv}{label}")
                else:
                    self.emit(f"EQUAL? {a},{b} {inv}{label}")
                return
            if isinstance(op, ast.Lt):
                self.emit(f"LESS? {a},{b} {br}{label}")
                return
            if isinstance(op, ast.Gt):
                self.emit(f"GRTR? {a},{b} {br}{label}")
                return
            if isinstance(op, ast.LtE):
                self.emit(f"GRTR? {a},{b} {inv}{label}")
                return
            if isinstance(op, ast.GtE):
                self.emit(f"LESS? {a},{b} {inv}{label}")
                return
            raise TranslateError(f"unsupported comparison {type(op).__name__}")

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (isinstance(node.func.value, ast.Name) and node.func.value.id == "ZG"
                    and re.fullmatch(r"HERE__\d+", node.func.attr)):
                self._emit_equal_any(
                    ast.Attribute(value=ast.Name(id="ZG", ctx=ast.Load()), attr="HERE", ctx=ast.Load()),
                    list(node.args), label, sense, dir_as_prop=True,
                )
                return

        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = node.func.id
            args = node.args
            if fn == "VERB_p":
                items = []
                for x in args:
                    if isinstance(x, ast.Constant) and isinstance(x.value, str):
                        items.append(ast.Constant(int(self.g.symbol("V?" + x.value))))
                    else:
                        items.append(x)
                self._emit_equal_any(ast.Attribute(value=ast.Name(id="ZG", ctx=ast.Load()), attr="PRSA", ctx=ast.Load()),
                                     items, label, sense, dir_as_prop=False)
                return
            if fn in ("PRSO_p", "PRSI_p", "ROOM_p"):
                gname = {"PRSO_p": "PRSO", "PRSI_p": "PRSI", "ROOM_p": "HERE"}[fn]
                self._emit_equal_any(ast.Attribute(value=ast.Name(id="ZG", ctx=ast.Load()), attr=gname, ctx=ast.Load()),
                                     list(args), label, sense, dir_as_prop=True)
                return
            if fn == "NOT":
                if len(args) == 1:
                    self.emit_branch(args[0], label, not sense)
                else:
                    self.emit_branch(ast.BoolOp(op=ast.Or(), values=list(args)), label, not sense)
                return
            if fn == "FSET_p" and len(args) == 2:
                o_op, f_op = self.eval_args(list(args))
                self.emit(f"FSET? {o_op},{f_op} {br}{label}")
                return
            if fn == "IN_p" and len(args) == 2:
                a_op, b_op = self.eval_args(list(args))
                self.emit(f"IN? {a_op},{b_op} {br}{label}")
                return
            if fn == "BTST" and len(args) == 2:
                a_op, b_op = self.eval_args(list(args))
                self.emit(f"BTST {a_op},{b_op} {br}{label}")
                return

        # Generic expression: branch on nonzero / zero
        x = self.eval_op(node)
        self.emit(f"ZERO? {x} {inv}{label}")

    def _emit_equal_any(self, lhs_node: ast.expr, rhs_nodes: list[ast.expr], label: str, sense: bool, dir_as_prop: bool) -> None:
        """Emit EQUAL? lhs, r1, r2, ... (chunked into at most 3 RHS operands per instruction)."""
        if not rhs_nodes:
            if not sense:
                self._jump(label)
            return
        # Evaluate lhs + all rhs safely left-to-right
        all_ops = self.eval_args([lhs_node] + rhs_nodes, dir_as_prop=dir_as_prop)
        lhs = all_ops[0]
        rhs = all_ops[1:]
        if len(rhs) <= 3:
            br = "/" if sense else "\\"
            self.emit(f"EQUAL? {lhs},{','.join(rhs)} {br}{label}")
            return
        # Multiple chunks: lhs must not be STACK if reused
        if lhs == "STACK":
            t = self.new_tmp()
            self.emit(f"POP >{t}")
            lhs = t
        if sense:
            for i in range(0, len(rhs), 3):
                chunk = rhs[i : i + 3]
                self.emit(f"EQUAL? {lhs},{','.join(chunk)} /{label}")
        else:
            skip = self.new_lbl()
            for i in range(0, len(rhs), 3):
                chunk = rhs[i : i + 3]
                self.emit(f"EQUAL? {lhs},{','.join(chunk)} /{skip}")
            self._jump(label)
            self.emit_lbl(skip)

    # ------------------------------------------------------------------ calls
    def emit_call(self, node: ast.Call, target: str | None) -> None:
        """Emit a call; ``target`` is None when used purely as a statement."""
        f = node.func
        args = list(node.args)
        if node.keywords:
            raise TranslateError("keyword arguments are not supported")

        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "ZG":
            name = f.attr
            if name == "_set":
                tgt = self.g.ref(args[0].value, store=True)
                self.eval_to(args[1], tgt)
                if target is not None and target != tgt:
                    self._store(target, tgt)
                return
            self._emit_routine_call(name, args, target)
            return

        if isinstance(f, ast.Name):
            self._emit_builtin(f.id, args, target)
            return

        raise TranslateError(f"unsupported call {ast.unparse(node)[:80]}")

    def _emit_routine_call(self, name: str, args: list[ast.expr], target: str | None) -> None:
        if re.fullmatch(r"HERE__\d+", name):
            if target is not None:
                call_node = ast.Call(
                    func=ast.Attribute(value=ast.Name(id="ZG", ctx=ast.Load()), attr=name, ctx=ast.Load()),
                    args=args, keywords=[],
                )
                self._bool_to(call_node, target)
            return
        kind = self.g.kinds.get(name)
        if kind != "routine":
            if name not in self.g.idents:
                raise TranslateError(f"call of unknown ZG.{name}")
            # Indirect call through global variable
            ops = self.eval_args(args, dir_as_prop=True)
            fn_var = self.g.idents[name]
            self._emit_indirect_call(fn_var, ops, target)
            return
        rd = self.g.game.routines[name]
        if len(args) > len(rd.params):
            args = args[: len(rd.params)]
        max_args = 7 if self.g.zver >= 4 else 3
        if rd.defaults:
            last = max(i for i, p in enumerate(rd.params) if p in rd.defaults)
            padded = list(args)
            for i in range(len(padded), last + 1):
                p = rd.params[i]
                padded.append(rd.defaults[p] if p in rd.defaults else ast.Constant(0))
            if len(padded) > max_args:
                raise TranslateError(f"V{self.g.zver} call of {name} with {len(padded)} arguments")
            ops = self.eval_args(padded, dir_as_prop=True)
            fn = self.g.full[name]
        else:
            if len(args) > max_args:
                raise TranslateError(f"V{self.g.zver} call of {name} with {len(args)} arguments")
            ops = self.eval_args(args, dir_as_prop=True)
            fn = self.g.idents[name]
        call_op = "XCALL" if len(ops) > 3 else "CALL"
        tail = f" >{target}" if target is not None else ""
        if ops:
            self.emit(f"{call_op} {fn},{','.join(ops)}{tail}")
        else:
            self.emit(f"CALL {fn}{tail}")

    def _emit_indirect_call(self, fn_op: str, arg_ops: list[str], target: str | None) -> None:
        max_args = 7 if self.g.zver >= 4 else 3
        if len(arg_ops) > max_args:
            raise TranslateError(f"V{self.g.zver} indirect call with {len(arg_ops)} arguments")
        if fn_op == "STACK":
            t = self.new_tmp()
            self.emit(f"SET '{t},STACK")
            fn_op = t
        skip = self.new_lbl()
        end = self.new_lbl()
        self.emit(f"ZERO? {fn_op} /{skip}")
        call_op = "XCALL" if len(arg_ops) > 3 else "CALL"
        tail = f" >{target}" if target is not None else ""
        if arg_ops:
            self.emit(f"{call_op} {fn_op},{','.join(arg_ops)}{tail}")
        else:
            self.emit(f"CALL {fn_op}{tail}")
        if target is not None:
            self.emit(f"JUMP {end}")
            self.emit_lbl(skip)
            self._store(target, "0")
            self.emit_lbl(end)
        else:
            self.emit_lbl(skip)

    # --------------------------------------------------------------- builtins
    def _prop_op(self, node: ast.expr) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return self.g.prop_ident(node.value)
        return self.eval_op(node)

    def _emit_builtin(self, name: str, args: list[ast.expr], target: str | None) -> None:
        # Statement-like builtins used as a value yield 1 after executing
        if target is not None and name in VALUE_STMTS:
            self._emit_builtin(name, args, None)
            self._store(target, "1")
            return

        if name == "TELL":
            self._emit_tell(args)
            return
        if name in ("PRINT", "PRINTI"):
            x = args[0]
            if isinstance(x, ast.Constant) and isinstance(x.value, str):
                self._emit_print_text(x.value)
            else:
                op = self.eval_op(x)
                self.emit(f"PRINT {op}")
            return
        if name == "PRINTB":
            op = self.eval_op(args[0])
            self.emit(f"PRINTB {op}")
            return
        if name == "PRINTN":
            op = self.eval_op(args[0])
            self.emit(f"PRINTN {op}")
            return
        if name == "PRINTC":
            op = self.eval_op(args[0])
            self.emit(f"PRINTC {op}")
            return
        if name == "PRINTD":
            op = self.eval_op(args[0])
            self.emit(f"PRINTD {op}")
            return
        if name == "PRINTA":
            op = self.eval_op(args[0])
            self.emit(f"CALL ZR-PRINTA,{op}")
            return
        if name == "CRLF":
            self.emit("CRLF")
            return
        if name == "PRINC":
            op = self.eval_op(args[0])
            self.emit(f"PRINT {op}")
            return

        if (name == "GET" and isinstance(args[0], ast.Call) and isinstance(args[0].func, ast.Name)
                and args[0].func.id == "GETP"):
            # an object without the property gives table 0, and the Python runtime reads 0 from it (not the header),
            # e.g. suspended's NDESC on an object with no OBJDESCS
            a, b = self.eval_args(args[:2])
            ta, tb, r = self.new_tmp(), self.new_tmp(), self.new_tmp()
            zero, end = self.new_lbl(), self.new_lbl()
            self._store(ta, a)
            self._store(tb, b)
            self.emit(f"ZERO? {ta} /{zero}")
            self.emit(f"GET {ta},{tb} >{r}")
            self.emit(f"JUMP {end}")
            self.emit_lbl(zero)
            self._store(r, "0")
            self.emit_lbl(end)
            if target is not None:
                self._store(target, r)
            return
        if name == "GET":
            a, b = self.eval_args(args[:2])
            self.emit(f"GET {a},{b} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "GETB":
            a, b = self.eval_args(args[:2])
            self.emit(f"GETB {a},{b} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "PUT":
            a, b, c = self.eval_args(args[:3])
            self.emit(f"PUT {a},{b},{c}")
            return
        if name == "PUTB":
            a, b, c = self.eval_args(args[:3])
            self.emit(f"PUTB {a},{b},{c}")
            return
        if name == "REST":
            if len(args) > 1:
                a, b = self.eval_args(args[:2])
            else:
                a, b = self.eval_op(args[0]), "1"
            self.emit(f"ADD {a},{b} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "BACK":
            if len(args) > 1:
                a, b = self.eval_args(args[:2])
            else:
                a, b = self.eval_op(args[0]), "1"
            self.emit(f"SUB {a},{b} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "NTH":
            # NTH reads the word at *byte* position b-1; odd or negative positions give 0 (as in the Python runtime)
            a, b = self.eval_args(args[:2])
            ta, t, r = self.new_tmp(), self.new_tmp(), self.new_tmp()
            zero, end = self.new_lbl(), self.new_lbl()
            self._store(ta, a)
            self.emit(f"SUB {b},1 >{t}")
            self.emit(f"LESS? {t},0 /{zero}")
            self.emit(f"BTST {t},1 /{zero}")
            self.emit(f"DIV {t},2 >{t}")
            self.emit(f"GET {ta},{t} >{r}")
            self.emit(f"JUMP {end}")
            self.emit_lbl(zero)
            self._store(r, "0")
            self.emit_lbl(end)
            # a value wanted on the stack is pushed (SET STACK,x overwrites the top instead)
            if target is not None:
                self._store(target, r)
            return

        # Native Z-machine opcodes (matching ZILCH output; avoids CALL overhead)
        if name == "LOC":
            op = self.eval_op(args[0])
            self.emit(f"LOC {op} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "FIRST_p":
            op = self.eval_op(args[0])
            lbl = self.new_lbl()
            self.emit(f"FIRST? {op} >{target or 'STACK'} /{lbl}")
            self.emit_lbl(lbl)
            if target is None:
                self.emit("POP")
            return
        if name == "NEXT_p":
            op = self.eval_op(args[0])
            lbl = self.new_lbl()
            self.emit(f"NEXT? {op} >{target or 'STACK'} /{lbl}")
            self.emit_lbl(lbl)
            if target is None:
                self.emit("POP")
            return
        if name == "PTSIZE":
            op = self.eval_op(args[0])
            self.emit(f"PTSIZE {op} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "FSET":
            a, b = self.eval_args(args[:2])
            self.emit(f"FSET {a},{b}")
            return
        if name == "FCLEAR":
            a, b = self.eval_args(args[:2])
            self.emit(f"FCLEAR {a},{b}")
            return
        if name == "MOVE":
            a, b = self.eval_args(args[:2])
            self.emit(f"MOVE {a},{b}")
            return
        if name == "REMOVE":
            op = self.eval_op(args[0])
            self.emit(f"REMOVE {op}")
            return
        if name in ("FSET_p", "IN_p", "BTST"):
            if target is not None:
                self._bool_to(ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=args, keywords=[]), target)
            return

        # Remaining small helpers
        helper_map = {
            "ABS": "ZR-ABS",
            "ENABLE": "ZR-ENABLE",
            "SAVE": "ZR-SAVE",
            "RESTORE": "ZR-RESTORE",
            "VERIFY": "ZR-VERIFY",
        }
        if name in helper_map:
            ops = self.eval_args(args)
            tail = f" >{target}" if target is not None else ""
            if ops:
                self.emit(f"CALL {helper_map[name]},{','.join(ops)}{tail}")
            else:
                self.emit(f"CALL {helper_map[name]}{tail}")
            return

        if name in ("GETP", "GETPT", "NEXTP"):
            o_op = self.eval_op(args[0], allow_stack=False)
            p_op = self._prop_op(args[1])
            self.emit(f"{name} {o_op},{p_op} >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "PUTP":
            o_op = self.eval_op(args[0], allow_stack=False)
            p_op = self._prop_op(args[1])
            v_op = self.eval_op(args[2])
            self.emit(f"PUTP {o_op},{p_op},{v_op}")
            return

        if name == "RANDOM":
            op = self.eval_op(args[0])
            if self.g.det_random:
                tail = f" >{target}" if target is not None else ""
                self.emit(f"CALL ZR-RANDOM,{op}{tail}")
            else:
                self.emit(f"RANDOM {op} >{target or 'STACK'}")
                if target is None:
                    self.emit("POP")
            return

        if name == "APPLY":
            ops = self.eval_args(args, dir_as_prop=True)
            self._emit_indirect_call(ops[0], ops[1:], target)
            return

        if name == "VALUE":
            x = args[0]
            if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "ZG":
                if target is not None:
                    self._store(target, self.g.ref(x.attr))
                return
            op = self.eval_op(x)
            tail = f" >{target}" if target is not None else ""
            self.emit(f"CALL ZR-VALUE,{op}{tail}")
            return

        if name == "READ":
            a, b = self.eval_args(args[:2])
            self.emit(f"READ {a},{b}")
            return
        if name == "QUIT":
            self.emit("QUIT")
            return
        if name == "RESTART":
            self.emit("RESTART")
            if target is not None:
                self._store(target, "0")
            return
        if name == "INTBL_p":
            ops = self.eval_args(args)
            lbl = self.new_lbl()
            self.emit(f"INTBL? {','.join(ops)} >{target or 'STACK'} /{lbl}")
            self.emit_lbl(lbl)
            if target is None:
                self.emit("POP")
            return
        if name == "INPUT":
            self.emit(f"INPUT 1 >{target or 'STACK'}")
            if target is None:
                self.emit("POP")
            return
        if name == "USL":
            self.emit("USL")
            return
        if name == "DIROUT":
            # as in the Python runtime: a table starts stream 3 whatever number is given (suspended has D-TABLE = 1),
            # and stream 0 ends it (suspended has D-NORMAL = 0)
            ops = self.eval_args(args)
            if len(args) > 1:
                ops[0] = "3"
            else:
                try:
                    node = args[0]
                    if isinstance(node, ast.Attribute) and node.attr in self.g.game.globals:
                        node = self.g.game.globals[node.attr].expr
                    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
                        number = -self.g.const_int(node.operand)     # amfv: D-SCREEN-OFF = -1
                    else:
                        number = self.g.const_int(args[0])
                    if number in (1, -1):
                        return      # screen on/off: ignored by the Python runtime, and would undo the SCREEN 1 muting (amfv)
                    if number == 0:
                        ops[0] = "-3"
                except TranslateError:
                    pass
            self.emit(f"DIROUT {','.join(ops)}")
            return
        if name == "DIRIN":
            op = self.eval_op(args[0])
            self.emit(f"DIRIN {op}")
            return

        if name in ("VERB_p", "PRSO_p", "PRSI_p", "ROOM_p", "NOT"):
            if target is not None:
                self._bool_to(ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=args, keywords=[]), target)
            return

        if name == "FLAMING_p":
            o = self.eval_op(args[0], allow_stack=False)
            t = target or self.new_tmp()
            f_lbl = self.new_lbl()
            end = self.new_lbl()
            self.emit(f"FSET? {o},{self.g.attr_ident('FLAMEBIT')} \\{f_lbl}")
            self.emit(f"FSET? {o},{self.g.attr_ident('ONBIT')} \\{f_lbl}")
            self._store(t, "1")
            self.emit(f"JUMP {end}")
            self.emit_lbl(f_lbl)
            self._store(t, "0")
            self.emit_lbl(end)
            return
        if name == "OPENABLE_p":
            o = self.eval_op(args[0], allow_stack=False)
            t = target or self.new_tmp()
            t_lbl = self.new_lbl()
            end = self.new_lbl()
            self.emit(f"FSET? {o},{self.g.attr_ident('DOORBIT')} /{t_lbl}")
            self.emit(f"FSET? {o},{self.g.attr_ident('CONTBIT')} /{t_lbl}")
            self._store(t, "0")
            self.emit(f"JUMP {end}")
            self.emit_lbl(t_lbl)
            self._store(t, "1")
            self.emit_lbl(end)
            return
        if name == "BSET_p":
            o = self.eval_op(args[0], allow_stack=False)
            t = target or self.new_tmp()
            t_lbl = self.new_lbl()
            end = self.new_lbl()
            for fl in args[1:]:
                fop = self.eval_op(fl)
                self.emit(f"FSET? {o},{fop} /{t_lbl}")
            self._store(t, "0")
            self.emit(f"JUMP {end}")
            self.emit_lbl(t_lbl)
            self._store(t, "1")
            self.emit_lbl(end)
            return
        if name in ("BSET", "BCLEAR"):
            o = self.eval_op(args[0], allow_stack=False)
            op = "FSET" if name == "BSET" else "FCLEAR"
            for fl in args[1:]:
                fop = self.eval_op(fl)
                self.emit(f"{op} {o},{fop}")
            return

        if name in ("Flag", "WORD", "SYMBOL", "ASCII"):
            c = self._is_const_operand(ast.Call(func=ast.Name(id=name, ctx=ast.Load()), args=args, keywords=[]))
            if c is not None:
                if target is not None:
                    self._store(target, c)
                return
            if name == "ASCII":
                if target is not None:
                    self.eval_to(args[0], target)
                return

        if self.g.zver >= 4 and name in ("SCREEN", "SPLIT", "CLEAR", "CURSET", "ERASE", "HLIGHT", "BUFOUT"):
            # V4 has a real upper window: use the Z-machine instructions as the ZIL original does (amfv). The interpreter
            # draws the window; there is no room in the story file for a copy of the screen like the Glulx runtime's
            ops = self.eval_args(args) or [{"CLEAR": "-1", "ERASE": "1"}.get(name, "0")]
            self.emit(f"{name} {','.join(ops)}")
            return
        if name == "SCREEN":
            # V3 has no cursor addressing, so the upper (status) window cannot be drawn.  The Python runtime keeps it out of
            # the main text, so switch the screen stream off while window 1 is selected.
            op = self.eval_op(args[0])
            upper, end = self.new_lbl(), self.new_lbl()
            self.emit(f"ZERO? {op} \\{upper}")
            self.emit("DIROUT 1")
            self.emit(f"JUMP {end}")
            self.emit_lbl(upper)
            self.emit("DIROUT -1")
            self.emit_lbl(end)
            return
        if name in ("BUFOUT", "HLIGHT", "SPLIT", "CLEAR", "CURSET", "ERASE", "SOUND"):
            return  # no-op in V3

        raise TranslateError(f"unknown builtin {name}()")

    def _emit_print_text(self, text: str) -> None:
        if not text:
            return
        # Split trailing newlines into CRLF to keep ZAP lines tidy
        while text.endswith("\n"):
            body = text[:-1]
            if body:
                self._emit_print_text(body)
            self.emit("CRLF")
            return
        self.emit(f"PRINTI {zap_string(text)}")

    def _emit_tell(self, args: list[ast.expr]) -> None:
        buf = ""
        i = 0
        while i < len(args):
            a = args[i]
            tok = None
            if isinstance(a, ast.Name) and a.id in TELL_TOKENS and a.id not in self.locals:
                tok = a.id
            elif isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "TellToken":
                tok = a.args[0].value
                pr = a.args[1] if len(a.args) > 1 else None
                if (isinstance(pr, ast.Attribute) and isinstance(pr.value, ast.Name) and pr.value.id == "ZG"
                        and self.g.kinds.get(pr.attr) == "routine"):
                    if buf:
                        self._emit_print_text(buf)
                        buf = ""
                    self._emit_routine_call(pr.attr, [args[i + 1]], None)
                    i += 2
                    continue
            if tok is not None:
                kind = TELL_TOKENS[tok]
                if kind == "nl":
                    buf += "\n"
                else:
                    if buf:
                        self._emit_print_text(buf)
                        buf = ""
                    op = self.eval_op(args[i + 1])
                    if kind == "obj":
                        self.emit(f"PRINTD {op}")
                    elif kind == "num":
                        self.emit(f"PRINTN {op}")
                    elif kind == "chr":
                        self.emit(f"PRINTC {op}")
                    elif kind == "art":
                        self.emit(f"CALL ZR-PRINTA,{op}")
                    i += 1
            elif isinstance(a, ast.Name) and a.id == "S" and "S" not in self.locals:
                pass
            elif isinstance(a, ast.Constant) and isinstance(a.value, str):
                buf += a.value
            elif (isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name) and a.value.id == "ZG"
                  and self.g.kinds.get(a.attr) == "routine"):
                if buf:
                    self._emit_print_text(buf)
                    buf = ""
                self._emit_routine_call(a.attr, [], None)
            else:
                if buf:
                    self._emit_print_text(buf)
                    buf = ""
                op = self.eval_op(a)
                if isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "NTH":
                    # may be 0, which the Python runtime prints as "0"
                    tv, zero, end = self.new_tmp(), self.new_lbl(), self.new_lbl()
                    self._store(tv, op)
                    self.emit(f"ZERO? {tv} /{zero}")
                    self.emit(f"PRINT {tv}")
                    self.emit(f"JUMP {end}")
                    self.emit_lbl(zero)
                    self.emit('PRINTI "0"')
                    self.emit_lbl(end)
                else:
                    self.emit(f"PRINT {op}")
            i += 1
        if buf:
            self._emit_print_text(buf)

    # ------------------------------------------------------------- statements
    def block(self, stmts: list[ast.stmt]) -> None:
        for s in stmts:
            self.stmt(s)
            if isinstance(s, (ast.Return, ast.Raise)):
                break

    def stmt(self, node: ast.stmt) -> None:
        self.tmp_i = 0
        m = getattr(self, "s_" + type(node).__name__, None)
        if m is None:
            raise TranslateError(f"unsupported statement {type(node).__name__} at line {node.lineno}")
        m(node)

    def s_Pass(self, n: ast.Pass) -> None:
        pass

    def s_Break(self, n: ast.Break) -> None:
        self.emit(f"JUMP {self.loop_stack[-1][1]}")

    def s_Continue(self, n: ast.Continue) -> None:
        self.emit(f"JUMP {self.loop_stack[-1][0]}")

    def s_Expr(self, n: ast.Expr) -> None:
        v = n.value
        if isinstance(v, ast.Constant):
            return
        if isinstance(v, ast.Call):
            self.emit_call(v, target=None)
            return
        if isinstance(v, ast.BoolOp):
            is_and = isinstance(v.op, ast.And)
            skip = self.new_lbl()
            for c in v.values[:-1]:
                self.emit_branch(c, skip, False if is_and else True)
            last = v.values[-1]
            if isinstance(last, ast.Call):
                self.emit_call(last, target=None)
            else:
                self.s_Expr(ast.Expr(value=last))
            self.emit_lbl(skip)
            return
        if isinstance(v, ast.NamedExpr):
            self.eval_to(v.value, self.locals[v.target.id])
            return
        if isinstance(v, (ast.Attribute, ast.Name)) or not self._impure(v):
            return
        raise TranslateError(f"unsupported expression statement {ast.unparse(v)[:80]}")

    def s_Assign(self, n: ast.Assign) -> None:
        if len(n.targets) != 1:
            raise TranslateError("multiple assignment targets")
        t = n.targets[0]
        if isinstance(t, ast.Name):
            lhs = self.locals[t.id]
        elif isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "ZG":
            lhs = self.g.ref(t.attr, store=True)
        else:
            raise TranslateError(f"unsupported assignment target {ast.unparse(t)}")
        # Peephole: x = x + 1 -> INC 'x, x = x - 1 -> DEC 'x
        if (isinstance(n.value, ast.BinOp) and isinstance(n.value.op, (ast.Add, ast.Sub))
                and self._is_var_operand(n.value.left) == lhs
                and isinstance(n.value.right, ast.Constant) and n.value.right.value == 1
                and not isinstance(n.value.right.value, bool)):
            self.emit(f"{'INC' if isinstance(n.value.op, ast.Add) else 'DEC'} '{lhs}")
            return
        self.eval_to(n.value, lhs, dir_as_prop=True)

    def s_Return(self, n: ast.Return) -> None:
        v = n.value
        if v is None:
            self.emit("RFALSE")
            return
        if isinstance(v, ast.Constant):
            if v.value is True or (isinstance(v.value, int) and v.value == 1 and not isinstance(v.value, bool)):
                self.emit("RTRUE")
                return
            if v.value in (False, None, 0):
                self.emit("RFALSE")
                return
        if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in STMT_BUILTINS:
            self.emit_call(v, target=None)
            self.emit("RTRUE")
            return
        op = self.eval_op(v, allow_stack=True)
        if op == "STACK":
            self.emit("RSTACK")
        else:
            self.emit(f"RETURN {op}")

    @staticmethod
    def _simple_bool_return(stmts: list[ast.stmt]) -> str | None:
        if len(stmts) == 1 and isinstance(stmts[0], ast.Return):
            v = stmts[0].value
            if v is None:
                return "FALSE"
            if isinstance(v, ast.Constant):
                if v.value is True or (isinstance(v.value, int) and v.value == 1 and not isinstance(v.value, bool)):
                    return "TRUE"
                if v.value in (False, None, 0):
                    return "FALSE"
        return None

    def s_If(self, n: ast.If) -> None:
        if not n.orelse:
            ret = self._simple_bool_return(n.body)
            if ret is not None:
                self.emit_branch(n.test, ret, True)
                return
            end = self.new_lbl()
            self.emit_branch(n.test, end, False)
            self.block(n.body)
            self.emit_lbl(end)
            return
        ret_else = self._simple_bool_return(n.orelse)
        if ret_else is not None:
            self.emit_branch(n.test, ret_else, False)
            self.block(n.body)
            return
        else_lbl = self.new_lbl()
        end = self.new_lbl()
        self.emit_branch(n.test, else_lbl, False)
        self.block(n.body)
        if not (self.lines and self.lines[-1].strip() in ("RTRUE", "RFALSE", "RSTACK") or
                (self.lines and self.lines[-1].strip().startswith(("RETURN ", "JUMP ")))):
            self.emit(f"JUMP {end}")
        self.emit_lbl(else_lbl)
        self.block(n.orelse)
        self.emit_lbl(end)

    def s_While(self, n: ast.While) -> None:
        top = self.new_lbl()
        end = self.new_lbl()
        self.emit_lbl(top)
        if not (isinstance(n.test, ast.Constant) and n.test.value is True):
            self.emit_branch(n.test, end, False)
        self.loop_stack.append((top, end))
        self.block(n.body)
        self.loop_stack.pop()
        self.emit(f"JUMP {top}")
        self.emit_lbl(end)

    # ---------------------------------------------------------------- routine
    def compile(self) -> str:
        rd = self.rd
        body = list(rd.node.body)
        n = len(rd.params)
        k = 0
        while k < len(body) and k < n and _is_default_prologue(body[k]):
            k += 1
        body = body[k:]
        while body and _is_zero_init(body[0], rd.params):
            body = body[1:]
        if self.g.trace:
            self.emit(f"CALL ZR-TR,{self.g.trace_id(rd.py_name)}")
        self.block(body)
        if not (self.lines and (self.lines[-1].strip() in ("RTRUE", "RFALSE", "RSTACK")
                                or self.lines[-1].strip().startswith("RETURN "))):
            self.emit("RFALSE")
        # Peephole: PRINTI "..." + CRLF + RTRUE -> PRINTR "..."
        opt: list[str] = []
        i = 0
        while i < len(self.lines):
            if (i + 2 < len(self.lines)
                    and self.lines[i].startswith("\tPRINTI ")
                    and self.lines[i + 1] == "\tCRLF"
                    and self.lines[i + 2] == "\tRTRUE"):
                opt.append("\tPRINTR " + self.lines[i][len("\tPRINTI "):])
                i += 3
            else:
                opt.append(self.lines[i])
                i += 1
        self.lines = opt
        locs = list(self.locals.values()) + self.tmp_names
        if len(locs) > MAX_LOCALS:
            if self.g.is_recursive(rd.py_name):
                raise TranslateError(f"routine {rd.py_name} needs {len(locs)} locals (max {MAX_LOCALS}) and is recursive")
            param_set = {self.locals[p] for p in rd.params if p in self.locals}
            spill = [l for l in locs[MAX_LOCALS:] if l not in param_set]
            if len(locs) - len(spill) > MAX_LOCALS:
                raise TranslateError(f"routine {rd.py_name} needs {len(locs)} locals (max {MAX_LOCALS})")
            inits = []
            for l in spill:
                gname = self.g.spill_global(rd.py_name, l)
                pat = re.compile(rf"(?<![A-Za-z0-9?-]){re.escape(l)}(?![A-Za-z0-9?-])")
                self.lines = [pat.sub(gname, ln) for ln in self.lines]
                inits.append(f"\tSET '{gname},0")
                locs.remove(l)
            self.lines = inits + self.lines
        ident = self.g.routine_ident(rd.py_name)
        head = f"\t.FUNCT {ident}" + ("," + ",".join(locs) if locs else "")
        return f"\t; ZIL: <ROUTINE {rd.zil_name}> ({rd.module}.py:{rd.node.lineno})\n{head}\n" + "\n".join(self.lines) + "\n"
