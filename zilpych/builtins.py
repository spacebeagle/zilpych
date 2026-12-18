"""Mapping of ZIL instructions / runtime builtins (as used in the generated Python) to Inform 6."""

from __future__ import annotations

import ast
import re

from .emit_code import STMT_BUILTINS, TELL_TOKENS, TranslateError, inform_string

_SIMPLE = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*|\d+|\(-\d+\))$")


def _p(s: str) -> str:
    """Parenthesize unless ``s`` is a simple operand."""
    if _SIMPLE.match(s):
        return s
    return s if (s.startswith("(") and s.endswith(")") and _outer(s)) else f"({s})"


def _outer(s: str) -> bool:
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


def _is_zero(node: ast.expr) -> bool:
    return isinstance(node, ast.Constant) and (node.value is False or node.value == 0)


def _str_arg(node: ast.expr, what: str) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise TranslateError(f"{what}: expected a string constant, got {ast.unparse(node)[:60]}")


def _stmt_only(rc, as_stmt: bool, name: str) -> None:
    if not as_stmt:
        raise TranslateError(f"{name}() used as a value")


def _ps(rc, e: str) -> str:
    """print a string value (Z-machine packed address / Glulx string handle)"""
    return f"zr_PrintS({e});" if rc.g.glulx else f"print (string) {_p(e)};"


def _pnum(e: str) -> str:
    return f"print 0 + {e};" if e.startswith("(") else f"print {e};"


# ---------------------------------------------------------------------- TELL
def tell(rc, args: list[ast.expr], as_stmt: bool) -> str:
    _stmt_only(rc, as_stmt, "TELL")
    ops: list[tuple[str, str]] = []
    i = 0
    while i < len(args):
        a = args[i]
        tok = None
        if isinstance(a, ast.Name) and a.id in TELL_TOKENS and a.id not in rc.locals:
            tok = a.id
        elif isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "TellToken":
            tok = a.args[0].value
            pr = a.args[1] if len(a.args) > 1 else None
            if (isinstance(pr, ast.Attribute) and isinstance(pr.value, ast.Name) and pr.value.id == "ZG"
                    and rc.g.kinds.get(pr.attr) == "routine"):
                # a game-defined token (<TELL-TOKENS THE <PRINTT>>): the next argument goes to that routine
                if i + 1 >= len(args):
                    raise TranslateError("TELL format token at end of arguments")
                ops.append(("call", rc.g.call_routine(pr.attr, [rc.ex(args[i + 1])], rc)))
                i += 2
                continue
        if tok is not None:
            kind = TELL_TOKENS[tok]
            if kind == "nl":
                ops.append(("nl", ""))
            else:
                if i + 1 >= len(args):
                    raise TranslateError("TELL format token at end of arguments")
                ops.append((kind, rc.ex(args[i + 1])))
                i += 1
        elif isinstance(a, ast.Name) and a.id == "S" and "S" not in rc.locals:
            pass
        elif isinstance(a, ast.Constant) and isinstance(a.value, str):
            ops.append(("str", a.value))
        elif (isinstance(a, ast.Attribute) and isinstance(a.value, ast.Name) and a.value.id == "ZG"
              and rc.g.kinds.get(a.attr) == "routine"):
            ops.append(("call", rc.g.call_routine(a.attr, [], rc)))      # a routine named in TELL prints itself
        elif (isinstance(a, ast.Call) and isinstance(a.func, ast.Name) and a.func.id == "NTH"):
            ops.append(("valz", rc.ex(a)))          # may be 0, which the Python runtime prints as "0"
        else:
            ops.append(("val", rc.ex(a)))
        i += 1
    # merge adjacent text / newlines
    out: list[str] = []
    buf = ""
    for kind, v in ops:
        if kind == "str":
            buf += v
        elif kind == "nl":
            buf += "\n"
        else:
            if buf:
                out.append(f"print {inform_string(buf)};")
                buf = ""
            if kind == "call":
                out.append(v + ";")
            elif kind == "val":
                out.append(_ps(rc, v))
            elif kind == "valz":
                out.append(f"zr_PrintZ({v});")
            elif kind == "obj":
                out.append(f"zr_PrintD({v});")
            elif kind == "num":
                out.append(_pnum(v))
            elif kind == "chr":
                out.append(f"print (char) {_p(v)};")
            elif kind == "art":
                out.append(f"zr_PrintA({v});")
    if buf:
        out.append(f"print {inform_string(buf)};")
    return "\n".join(out) if out else ";"


# ------------------------------------------------------------------ handlers
def h_GET(rc, a, s):
    if _is_zero(a[0]):
        return f"zr_LoadW(0, {rc.ex(a[1])})"
    if rc.g.glulx:
        return f"zr_LoadW({rc.ex(a[0])}, {rc.ex(a[1])})"
    return f"({_p(rc.ex(a[0]))}-->{_p(rc.ex(a[1]))})"


def h_GETB(rc, a, s):
    if _is_zero(a[0]):
        return f"zr_LoadB(0, {rc.ex(a[1])})"
    if rc.g.glulx:
        return f"zr_LoadB({rc.ex(a[0])}, {rc.ex(a[1])})"
    return f"({_p(rc.ex(a[0]))}->{_p(rc.ex(a[1]))})"


def h_PUT(rc, a, s):
    if _is_zero(a[0]) or rc.g.glulx:
        e = f"zr_StoreW({rc.ex(a[0])}, {rc.ex(a[1])}, {rc.ex(a[2])})"
        return e + ";" if s else e
    e = f"{_p(rc.ex(a[0]))}-->{_p(rc.ex(a[1]))} = {rc.ex(a[2])}"
    return e + ";" if s else f"({e})"


def h_PUTB(rc, a, s):
    if _is_zero(a[0]) or rc.g.glulx:
        e = f"zr_StoreB({rc.ex(a[0])}, {rc.ex(a[1])}, {rc.ex(a[2])})"
        return e + ";" if s else e
    e = f"{_p(rc.ex(a[0]))}->{_p(rc.ex(a[1]))} = {rc.ex(a[2])}"
    return e + ";" if s else f"({e})"


def h_REST(rc, a, s):
    n = rc.ex(a[1]) if len(a) > 1 else "1"
    return f"({rc.ex(a[0])} + {n})"


def h_BACK(rc, a, s):
    n = rc.ex(a[1]) if len(a) > 1 else "1"
    return f"({rc.ex(a[0])} - {n})"


def _fn(name: str, stmt: bool = False):
    def h(rc, a, s):
        if stmt and not s:
            raise TranslateError(f"{name} used as a value")
        e = f"{name}(" + ", ".join(rc.ex(x) for x in a) + ")"
        return e + ";" if s else e
    return h


def _prop(rc, node: ast.expr):
    """(kind, identifier-or-expression) for a property argument."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return rc.g.prop_kind(node.value), node.value
    return "dynamic", rc.ex(node)


def h_GETP(rc, a, s):
    kind, p = _prop(rc, a[1])
    o = rc.ex(a[0])
    if kind == "dynamic":
        return f"zr_GetP({o}, {p})"
    if kind == "common":
        return f"zr_GetP({o}, {rc.g.prop_ident(p)})"
    if kind == "individual":
        return f"zr_GetI_{p}({o})"
    raise TranslateError(f"GETP on table-valued property {p}")


def h_PUTP(rc, a, s):
    kind, p = _prop(rc, a[1])
    o = rc.ex(a[0])
    v = rc.ex(a[2])
    if kind == "dynamic":
        e = f"zr_PutP({o}, {p}, {v})"
    elif kind == "common":
        e = f"zr_PutP({o}, {rc.g.prop_ident(p)}, {v})"
    elif kind == "individual":
        e = f"zr_PutI_{p}({o}, {v})"
    else:
        raise TranslateError(f"PUTP on table-valued property {p}")
    return e + ";" if s else e


def h_GETPT(rc, a, s):
    kind, p = _prop(rc, a[1])
    o = rc.ex(a[0])
    if kind == "dynamic":
        return f"zr_GetPT({o}, {p})"
    if kind == "individual":
        raise TranslateError(f"GETPT on individual property {p}")
    return f"zr_GetPT({o}, {rc.g.prop_ident(p)})"


def h_NEXTP(rc, a, s):
    kind, p = _prop(rc, a[1])
    o = rc.ex(a[0])
    return f"zr_NextP({o}, {p if kind == 'dynamic' else rc.g.prop_ident(p)})"


def h_Flag(rc, a, s):
    return rc.g.attr_ident(_str_arg(a[0], "Flag"))


def h_WORD(rc, a, s):
    return rc.g.word(_str_arg(a[0], "WORD"))


def h_SYMBOL(rc, a, s):
    return rc.g.symbol(_str_arg(a[0], "SYMBOL"))


def h_VERB_p(rc, a, s):
    items = []
    for x in a:
        if isinstance(x, ast.Constant) and isinstance(x.value, str):
            items.append(rc.g.symbol("V?" + x.value))
        else:
            items.append(rc.ex(x))
    return f"(PRSA == {' or '.join(items)})".replace("PRSA", rc.g.ref("PRSA"))


def _cmp_global(gname: str):
    def h(rc, a, s):
        items = " or ".join(rc.arg(x) for x in a)          # arg(): a direction name stands for its property number
        return f"({rc.g.ref(gname)} == {items})"
    return h


def h_APPLY(rc, a, s):
    e = ("zr_Ap(" if rc.g.glulx else "indirect(") + ", ".join(rc.ex(x) for x in a) + ")"
    return e + ";" if s else e


def h_VALUE(rc, a, s):
    x = a[0]
    if isinstance(x, ast.Attribute) and isinstance(x.value, ast.Name) and x.value.id == "ZG":
        return rc.ex(x)                      # <VALUE ATOM>: the variable's value
    return f"zr_Value({rc.ex(x)})"


def h_PRINT(rc, a, s):
    _stmt_only(rc, s, "PRINT")
    x = a[0]
    if isinstance(x, ast.Constant) and isinstance(x.value, str):
        return f"print {inform_string(x.value)};"
    return _ps(rc, rc.ex(x))


def h_PRINTB(rc, a, s):
    _stmt_only(rc, s, "PRINTB")
    if rc.g.glulx:
        return f"zr_PrintB({rc.ex(a[0])});"
    return f"print (address) {_p(rc.ex(a[0]))};"


def h_PRINTN(rc, a, s):
    _stmt_only(rc, s, "PRINTN")
    return _pnum(rc.ex(a[0]))


def h_PRINTC(rc, a, s):
    _stmt_only(rc, s, "PRINTC")
    return f"print (char) {_p(rc.ex(a[0]))};"


def h_PRINTD(rc, a, s):
    _stmt_only(rc, s, "PRINTD")
    return f"zr_PrintD({rc.ex(a[0])});"


def h_PRINTA(rc, a, s):
    _stmt_only(rc, s, "PRINTA")
    return f"zr_PrintA({rc.ex(a[0])});"


def h_CRLF(rc, a, s):
    _stmt_only(rc, s, "CRLF")
    return "new_line;"


def h_READ(rc, a, s):
    _stmt_only(rc, s, "READ")
    if rc.g.glulx:
        return f"zr_Read({rc.ex(a[0])}, {rc.ex(a[1])});"
    return f"read {_p(rc.ex(a[0]))} {_p(rc.ex(a[1]))};"


def h_QUIT(rc, a, s):
    _stmt_only(rc, s, "QUIT")
    return "quit;"


def h_RESTART(rc, a, s):
    if not s and rc.g.glulx:
        return "zr_Restart()"                      # RESTART() used as a value (it only returns if the restart fails)
    _stmt_only(rc, s, "RESTART")
    return "@restart;"


def h_ENABLE(rc, a, s):
    e = f"zr_Enable({rc.ex(a[0])})"
    return e + ";" if s else e


def h_PRINC(rc, a, s):
    _stmt_only(rc, s, "PRINC")
    return f"zr_Princ({rc.ex(a[0])});"


def h_NTH(rc, a, s):
    # the Python NTH reads a table at *byte* position index-1 (<NTH .GT <+ 1 <* ,GOAL-FUNCTION 2>>> = <GET .GT ,GOAL-FUNCTION>);
    # odd / negative positions give 0
    return f"zr_Nth({rc.ex(a[0])}, {rc.ex(a[1])})"


def h_RANDOM(rc, a, s):
    return f"zr_Random({rc.ex(a[0])})"


def _tmp_obj(rc, node: ast.expr) -> str:
    e = rc.ex(node)
    if _SIMPLE.match(e):
        return e
    t = rc.new_tmp()
    rc.pre.append(f"{t} = {e};")
    return t


def h_FLAMING_p(rc, a, s):
    o = _tmp_obj(rc, a[0])
    return f"(zr_Fsetp({o}, {rc.g.attr_ident('FLAMEBIT')}) && zr_Fsetp({o}, {rc.g.attr_ident('ONBIT')}))"


def h_OPENABLE_p(rc, a, s):
    o = _tmp_obj(rc, a[0])
    return f"(zr_Fsetp({o}, {rc.g.attr_ident('DOORBIT')}) || zr_Fsetp({o}, {rc.g.attr_ident('CONTBIT')}))"


def h_BSET_p(rc, a, s):
    o = _tmp_obj(rc, a[0])
    return "(" + " || ".join(f"zr_Fsetp({o}, {rc.ex(f)})" for f in a[1:]) + ")"


def _bset(fn):
    def h(rc, a, s):
        _stmt_only(rc, s, fn)
        o = _tmp_obj(rc, a[0])
        return "\n".join(f"{fn}({o}, {rc.ex(f)});" for f in a[1:])
    return h


def h_DIROUT(rc, a, s):
    _stmt_only(rc, s, "DIROUT")
    return f"zr_Dirout({', '.join(rc.ex(x) for x in a)});"


def h_DIRIN(rc, a, s):
    _stmt_only(rc, s, "DIRIN")
    return ";" if rc.g.glulx else f"@input_stream {rc.ex(a[0])};"


def h_USL(rc, a, s):
    _stmt_only(rc, s, "USL")
    return ";" if rc.g.glulx else "@show_status;"


def h_NOT(rc, a, s):
    return "(~~(" + " || ".join(rc.cond(x) for x in a) + "))" if len(a) > 1 else "(~~" + _p(rc.cond(a[0])) + ")"


def h_LENGTH(rc, a, s):
    x = a[0]
    if isinstance(x, ast.Constant) and isinstance(x.value, str):
        return str(len(x.value))                    # LENGTH of a literal string (MDL: its character count)
    raise TranslateError("LENGTH() of a non-literal")


def h_ASCII(rc, a, s):
    x = a[0]
    if isinstance(x, ast.Constant) and isinstance(x.value, str):
        return str(ord(x.value[0]))
    return rc.ex(x)


def h_SCREEN(rc, a, s):
    _stmt_only(rc, s, "SCREEN")
    if rc.g.glulx:
        return f"zr_Screen({rc.ex(a[0])});"       # output to the upper window (1) is discarded, like the Python runtime
    return ";"


def h_CLEAR(rc, a, s):
    _stmt_only(rc, s, "CLEAR")
    return f"zr_Clear({rc.ex(a[0]) if a else '-1'});" if rc.g.glulx else ";"


def h_CURSET(rc, a, s):
    _stmt_only(rc, s, "CURSET")
    if not rc.g.glulx:
        return ";"
    row = rc.ex(a[0]) if a else "1"
    col = rc.ex(a[1]) if len(a) > 1 else "1"
    return f"zr_Curset({row}, {col});"


def h_ERASE(rc, a, s):
    _stmt_only(rc, s, "ERASE")
    return f"zr_Erase({rc.ex(a[0]) if a else '1'});" if rc.g.glulx else ";"


def h_noop(rc, a, s):
    _stmt_only(rc, s, "instruction")
    return ";"


HANDLERS = {
    "GET": h_GET, "GETB": h_GETB, "PUT": h_PUT, "PUTB": h_PUTB, "REST": h_REST, "BACK": h_BACK,
    "LOC": _fn("zr_Loc"), "FIRST_p": _fn("zr_First"), "NEXT_p": _fn("zr_Next"), "IN_p": _fn("zr_In"),
    "MOVE": _fn("zr_Move", True), "REMOVE": _fn("zr_Remove", True),
    "FSET": _fn("zr_Fset", True), "FCLEAR": _fn("zr_Fclear", True), "FSET_p": _fn("zr_Fsetp"),
    "GETP": h_GETP, "PUTP": h_PUTP, "GETPT": h_GETPT, "PTSIZE": _fn("zr_PtSize"), "NEXTP": h_NEXTP,
    "BTST": _fn("zr_Btst"), "ABS": _fn("zr_Abs"), "RANDOM": h_RANDOM,
    "Flag": h_Flag, "WORD": h_WORD, "SYMBOL": h_SYMBOL,
    "VERB_p": h_VERB_p, "PRSO_p": _cmp_global("PRSO"), "PRSI_p": _cmp_global("PRSI"),
    "ROOM_p": _cmp_global("HERE"),
    "APPLY": h_APPLY, "VALUE": h_VALUE,
    "PRINT": h_PRINT, "PRINTI": h_PRINT, "PRINTB": h_PRINTB, "PRINTN": h_PRINTN, "PRINTC": h_PRINTC,
    "PRINTD": h_PRINTD, "PRINTA": h_PRINTA, "CRLF": h_CRLF, "PRINC": h_PRINC, "NTH": h_NTH,
    "READ": h_READ, "QUIT": h_QUIT, "RESTART": h_RESTART, "ENABLE": h_ENABLE,
    "INTBL_p": _fn("zr_Intbl"), "INPUT": lambda rc, a, s: "zr_Input()",
    "SAVE": _fn("zr_Save"), "RESTORE": _fn("zr_Restore"), "VERIFY": _fn("zr_Verify"),
    "FLAMING_p": h_FLAMING_p, "OPENABLE_p": h_OPENABLE_p, "BSET_p": h_BSET_p,
    "BSET": _bset("zr_Fset"), "BCLEAR": _bset("zr_Fclear"),
    "DIROUT": h_DIROUT, "USL": h_USL, "DIRIN": h_DIRIN,
    "BUFOUT": h_noop, "HLIGHT": h_noop, "SCREEN": h_SCREEN, "SPLIT": h_noop, "CLEAR": h_CLEAR,
    "CURSET": h_CURSET, "ERASE": h_ERASE, "SOUND": h_noop,
    "TELL": tell, "NOT": h_NOT, "ASCII": h_ASCII, "LENGTH": h_LENGTH,
}


VALUE_STMTS = {"FSET", "FCLEAR", "MOVE", "REMOVE", "PUT", "PUTB", "PUTP", "BSET", "BCLEAR", "TELL", "PRINT", "PRINTI", "PRINTB", "PRINTN", "PRINTC", "PRINTD", "PRINTA", "CRLF", "READ", "BUFOUT", "HLIGHT", "SCREEN", "SPLIT", "CLEAR", "CURSET", "ERASE", "USL", "DIROUT", "DIRIN", "PRINC"}


def call_builtin(rc, name: str, args: list[ast.expr], as_stmt: bool) -> str:
    h = HANDLERS.get(name)
    if h is None:
        raise TranslateError(f"unknown builtin {name}()")
    if not as_stmt and name in VALUE_STMTS:
        # statement-like instruction used for its (true) value: run it first, then yield 1
        text = h(rc, args, True)
        rc.pre.extend(ln for ln in text.split("\n") if ln.strip())
        return "1"
    return h(rc, args, as_stmt)






