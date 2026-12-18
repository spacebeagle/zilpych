"""出力 (PRINT 系の命令・TELL と書式指定子) と、1 文字の入力 (INPUT)。

refactor-plan.md Phase 5 で ZilRuntime.py から分けた。
"""


from __future__ import annotations


# ruff: noqa: F401


import contextlib as _contextlib
import contextvars as _contextvars
import dataclasses as _dataclasses
import io as _io
import keyword as _keyword
import os as _os
import pickle as _pickle
import re as _re
import tempfile as _tempfile
import types as _types
from pathlib import Path as _Path
import random as _random
import sys as _sys
from collections.abc import Callable, Iterator, Sequence
from typing import Any


@_dataclasses.dataclass(frozen=True)
class OutputSegment:
    """構造付き出力フック (set_io の segment_hook) に渡す、出力の 1 断片。

    Attributes:
        text: 実際に出力された文字列 (通常の出力と同じもの)。
        kind: 断片の種類。
            "text"    文字列リテラルなど (TELL の文字列・PRINTI・PRINT)
            "newline" CR / CRLF による改行 (文字列リテラル中の改行は "text" のまま)
            "obj"     物体の名前 (TELL の D・PRINTD)
            "a_obj"   冠詞付きの物体の名前 (TELL の A・PRINTA)
            "num"     数 (TELL の N・PRINTN)
            "char"    1 文字 (TELL の C・PRINTC。入力語の復唱は 1 文字ずつ来る)
            "word"    辞書の単語 (PRINTB)
        value: 枠の中身。obj / a_obj は物体の名前 (ZObject.name)、num は数、
            char は文字、word は単語。text / newline では None。
        source: 出力元の生成コードの位置 (ファイル名, 行番号, 関数名)。関数名は
            zilmap.json の definitions のキー (例: V_SWING) で、ZIL のルーチンに引き直せる。
            書式指定子の枠では、その TELL を書いた位置。ランタイムの外に呼び出し元が
            なければ None。
    """

    text: str
    kind: str
    value: Any = None
    source: tuple[str, int, str] | None = None


# このパッケージ (zilrt) のディレクトリ。出力元を探すとき、ランタイム自身のフレームを飛ばすのに使う
_ZILRT_DIR = _os.path.dirname(_os.path.abspath(__file__))
_RUNTIME_FILES = frozenset({"ZilRuntime.py"})


def _output_source() -> tuple[str, int, str] | None:
    """出力を呼び出した生成コードの位置 (ランタイムの外で最も近いフレーム) を返す。"""
    frame = _sys._getframe(1)
    while frame is not None:
        filename = frame.f_code.co_filename
        base = _os.path.basename(filename)
        if base not in _RUNTIME_FILES and _os.path.dirname(_os.path.abspath(filename)) != _ZILRT_DIR:
            return base, frame.f_lineno, frame.f_code.co_name
        frame = frame.f_back
    return None


def _slot_value(kind: str, value: Any) -> Any:
    """枠の中身を、フックに渡す軽い値 (物体なら名前) にする。"""
    if kind in ("obj", "a_obj") and isinstance(value, ZObject):
        return value.name
    return value


def _write(text: str, kind: str = "text", value: Any = None) -> None:
    """標準出力へ文字列を書き出す (改行は付けない)。

    Args:
        text: 出力する文字列。
        kind: 構造付き出力フック向けの断片の種類 (OutputSegment.kind)。
        value: 構造付き出力フック向けの枠の中身。
    """
    io_state = get_context().io
    if io_state.capture is not None:
        io_state.capture[1].append(text)  # DIROUT でテーブルへためている
        return
    if io_state.upper_window:
        # 上のウィンドウへの出力は、通常の出力に流さず、上のウィンドウの画面に書く
        # (1 文字入力を待つときに表示する。screen.py の show_upper_screen)
        write_upper_screen(io_state, text)
        return
    if io_state.decision_hook is not None and text:
        io_state.recent_output = (io_state.recent_output + text)[-1500:]
    if io_state.segment_hook is not None and text:
        if io_state.segment_slots:
            # TELL の書式指定子の中 (ゲームが定義した PRINTA なども含む) の出力は、外側の枠にまとめる
            kind, value, source = io_state.segment_slots[0]
        else:
            value = _slot_value(kind, value)
            source = _output_source()
        io_state.segment_hook(OutputSegment(text, kind, value, source))
    if io_state.output_hook is not None:
        io_state.output_hook(text)
        return
    _sys.stdout.write(text)


def PRINTI(text: str) -> bool:
    """文字列をそのまま出力する。

    Args:
        text: 出力する文字列。

    Returns:
        常に True。
    """
    _write(text)
    return True


def PRINT(value: Any) -> bool:
    """値を文字列として出力する (ZIL では文字列アドレスの出力)。

    Args:
        value: 出力する値。

    Returns:
        常に True。
    """
    _write(value if isinstance(value, str) else str(value))
    return True


def PRINTB(word: Any) -> bool:
    """辞書の単語を出力する。

    Args:
        word: 単語 (READ が LEXV に格納した値)。

    Returns:
        常に True。
    """
    text = str(word).lower()
    _write(text, "word", text)
    return True


def PRINTN(number: int) -> bool:
    """数値を 10 進数で出力する。

    Args:
        number: 出力する数値。

    Returns:
        常に True。
    """
    _write(str(number), "num", number)
    return True


def PRINTC(char: int | str) -> bool:
    """1 文字を出力する。

    Args:
        char: 文字コード、または文字。

    Returns:
        常に True。
    """
    text = chr(char) if isinstance(char, int) else str(char)
    _write(text, "char", text)
    return True


def PRINTD(obj: "ZObject") -> bool:
    """オブジェクトの短い名前 (DESC) を出力する。

    Args:
        obj: 対象のオブジェクト。

    Returns:
        常に True。
    """
    _write(_describe(obj), "obj", obj)
    return True


def PRINTA(obj: "ZObject") -> bool:
    """不定冠詞付きでオブジェクトの名前を出力する。

    Args:
        obj: 対象のオブジェクト。

    Returns:
        常に True。
    """
    desc = _describe(obj)
    article = "an" if desc[:1] in VOWELS else "a"
    _write(f"{article} {desc}", "a_obj", obj)
    return True


def CRLF() -> bool:
    """改行を出力する。

    Returns:
        常に True。
    """
    _write("\n", "newline")
    return True


def PRINC(value: Any) -> bool:
    """値を出力する (MDL の PRINC)。

    Args:
        value: 出力する値。

    Returns:
        常に True。
    """
    return PRINT(value)


def _describe(obj: Any) -> str:
    """オブジェクトの表示名を求める。

    Args:
        obj: 対象のオブジェクト。

    Returns:
        DESC プロパティ、なければオブジェクト名。
    """
    if isinstance(obj, ZObject):
        return str(obj.get("DESC", obj.name))
    return str(obj)


class TellToken:
    """TELL の書式指定子 (D, A, N, C など)。直後の引数の出力方法を表す。"""

    def __init__(self, name: str, printer: Callable[[Any], bool]) -> None:
        """TellToken を初期化する。

        Args:
            name: 指定子の名前。
            printer: 直後の引数を出力する関数。
        """
        self.name = name
        self.printer = printer

    def __repr__(self) -> str:
        """指定子の名前を返す。

        Returns:
            指定子の名前。
        """
        return self.name


def _routine_or(name: str, builtin: Callable[..., bool]) -> Callable[..., bool]:
    """ゲームが name のルーチンを定義していればそれを、なければ builtin を返す。

    名前の解決の規則 (zilpy/compiletime/names.py、refactor-plan.md §4 の 6): ゲームの
    定義がランタイムの関数と同じ名前なら、ランタイムの内部からの呼び出しにもゲームの
    定義を使う。TELL の書式指定子 (CR・D・A・N・C) が呼ぶ CRLF・PRINTD・PRINTA・
    PRINTN・PRINTC がこれに当たる (Lua 版のランタイムは ZG.PRINTA などを呼ぶので同じになる)。
    """
    ctx = get_context()
    if name in ctx.actions.routine_names:
        return ctx.__dict__.get(name, builtin)
    return builtin


def _tell_printer(name: str, builtin: Callable[[Any], bool], kind: str) -> Callable[[Any], bool]:
    """TELL の書式指定子が直後の引数に使う関数 (呼ぶたびに _routine_or で選ぶ)。

    構造付き出力フックがあるときは、ゲームが定義したルーチン (例: PRINTA) が中で
    複数回出力しても 1 つの枠 (kind) として報告されるよう、枠のスタックに積む。
    """

    def printer(value: Any) -> bool:
        routine = _routine_or(name, builtin)
        io_state = get_context().io
        if io_state.segment_hook is None or routine is builtin:
            return routine(value)  # 組み込みの PRINTD などは自分で kind を付ける
        io_state.segment_slots.append((kind, _slot_value(kind, value), _output_source()))
        try:
            return routine(value)
        finally:
            io_state.segment_slots.pop()

    printer.__name__ = f"_tell_{name}"
    return printer


CR = TellToken("CR", lambda _value: _routine_or("CRLF", CRLF)())
S = ""
D = DESC = OBJ = O = TellToken("D", _tell_printer("PRINTD", PRINTD, "obj"))
A = AN = TellToken("A", _tell_printer("PRINTA", PRINTA, "a_obj"))
N = NUM = TellToken("N", _tell_printer("PRINTN", PRINTN, "num"))
C = CHR = CHAR = TellToken("C", _tell_printer("PRINTC", PRINTC, "char"))


def TELL(*args: Any) -> bool:
    """文字列や値を続けて出力する (例: TELL('You see ', D, OBJ, '.', CR))。

    Args:
        args: 出力する文字列・値、および書式指定子 (CR, D, A, N, C)。
            書式指定子は直後の引数の出力方法を指定する。ルーチン (関数) は
            その位置で呼び出す (Deadline の TELL マクロの PRSO / PRSI)。

    Returns:
        常に True。
    """
    items = iter(args)
    for item in items:
        if item is CR or item is CRLF:
            _routine_or("CRLF", CRLF)()
        elif isinstance(item, TellToken):
            item.printer(next(items, ""))
        elif isinstance(item, _types.FunctionType):
            item()  # 出力の順序を保つため、引数としてではなくここで呼ぶ
        else:
            PRINT(item)
    return True


def INPUT(_device: int = 1) -> int:
    """1 文字 (1 キー) の入力を待つ。入力は行で読む。

    - 空行: 改行 (13)
    - 1 文字の行: その文字 (メニューの N・Q などを 1 行で 1 キー打つ)
    - 2 文字以上の行: 1 文字ずつ返し、最後に改行 (13) を返す。Bureaucracy の申込書の欄に、
      値を 1 行で打てるようにする。残りのキーは次の INPUT が返す (CLEAR と行入力で捨てる)

    新しい行を読む前に、上のウィンドウに書かれた内容 (申込書・メニュー) を表示する。

    Args:
        _device: 入力装置の番号 (使わない)。

    Returns:
        キーの文字コード。
    """
    io_state = get_context().io
    if io_state.pending_keys:
        return io_state.pending_keys.pop(0)
    show_upper_screen(io_state)
    _sys.stdout.flush()
    input_hook = io_state.input_hook
    try:
        line = input_hook() if input_hook is not None else input()
    except EOFError:
        QUIT()
    if not line:
        return 13
    if len(line) == 1:
        return ord(line)
    io_state.pending_keys = [ord(ch) for ch in line[1:]] + [13]
    return ord(line[0])


# ほかのモジュールの名前 (関数の中からだけ使う)。循環 import を避けるため末尾で読む
from .context import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    VOWELS,
    get_context,
)
from .objects import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    ZObject,
)
from .saves import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    QUIT,
)
from .screen import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    show_upper_screen,
    write_upper_screen,
)
