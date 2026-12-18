"""画面・出力先の命令 (テキストの入出力では何もしないものが多い)。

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


def DIROUT(stream: int = 0, table: Any = None) -> bool:
    """出力先を切り替える。

    テーブルを指定すると、それ以降の出力をそのテーブルへためる
    (Z-machine の出力ストリーム 3)。0 番目のワードに文字数、2 バイト目から
    文字が入る。出力先 0 または -3 で、ためるのをやめる。
    それ以外 (スクリプトの記録など) は何もしない。

    Args:
        stream: 出力先の番号。
        table: 出力をためるテーブル。

    Returns:
        常に True。
    """
    io_state = get_context().io
    if table is not None and not isinstance(table, bool):
        io_state.capture = (table, [])
    elif stream in (0, -3) and io_state.capture is not None:
        target, chars = io_state.capture
        io_state.capture = None
        text = "".join(chars)
        PUT(target, 0, len(text))
        for pos, ch in enumerate(text):
            PUTB(target, 2 + pos, ord(ch))
    return True


def SCREEN(window: int) -> bool:
    """出力するウィンドウを選ぶ。

    上のウィンドウ (1) への出力は、通常の出力には流さず、上のウィンドウの画面
    (IOState.upper_screen) に書く。上のウィンドウを選ぶと、カーソルは左上に戻る
    (Z-machine の V4・V5 と同じ)。0 で通常の出力に戻る。

    上のウィンドウの画面は、1 文字入力 (INPUT) を待つときにだけ表示する
    (show_upper_screen)。毎ターンのステータス表示は、これまでどおり表示しない。

    Args:
        window: ウィンドウの番号。

    Returns:
        常に True。
    """
    io_state = get_context().io
    io_state.upper_window = window == 1
    if io_state.upper_window:
        io_state.upper_cursor = (1, 1)
    return True


def reset_upper_screen(io_state: Any) -> None:
    """上のウィンドウの画面と、打ち込み済みのキーを消す。"""
    io_state.upper_screen = {}
    io_state.upper_cursor = (1, 1)
    io_state.upper_dirty = False
    io_state.pending_keys = []


def CLEAR(window: int = -1) -> bool:
    """ウィンドウを消す。

    -1 (分割をやめてすべて消す)・-2 (すべて消す)・1 (上のウィンドウ) で、上のウィンドウの
    画面を消す。0 (下のウィンドウ) では何もしない。どれでも、打ち込み済みのキー
    (INPUT で 1 行に打った残り) は捨てる (「何かキーを押す」に打った行の残りが、次の画面の
    入力にならないようにする)。

    Args:
        window: ウィンドウの番号。

    Returns:
        常に True。
    """
    io_state = get_context().io
    io_state.pending_keys = []
    if window in (-1, -2, 1):
        io_state.upper_screen = {}
        io_state.upper_cursor = (1, 1)
    return True


def CURSET(row: int = 1, col: int = 1, *_args: Any) -> bool:
    """上のウィンドウのカーソルを動かす (行・桁は 1 始まり)。

    Args:
        row: 行。負の数 (カーソルを隠すなど) は無視する。
        col: 桁。

    Returns:
        常に True。
    """
    if isinstance(row, int) and isinstance(col, int) and row > 0:
        get_context().io.upper_cursor = (row, max(col, 1))
    return True


def ERASE(value: int = 1) -> bool:
    """上のウィンドウで、カーソルから行の終わりまでを消す (下のウィンドウでは何もしない)。

    Args:
        value: 1 なら行の終わりまで消す (Z-machine の erase_line)。

    Returns:
        常に True。
    """
    io_state = get_context().io
    if io_state.upper_window and value == 1:
        row, col = io_state.upper_cursor
        line = io_state.upper_screen.get(row)
        if line is not None:
            del line[col - 1 :]
            io_state.upper_dirty = True
    return True


def write_upper_screen(io_state: Any, text: str) -> None:
    """上のウィンドウの画面に、カーソルの位置から文字列を書く。"""
    row, col = io_state.upper_cursor
    for ch in text:
        if ch == "\n":
            row, col = row + 1, 1
            continue
        line = io_state.upper_screen.setdefault(row, [])
        if len(line) < col:
            line.extend(" " * (col - len(line)))
        line[col - 1] = ch
        col += 1
    io_state.upper_cursor = (row, col)
    io_state.upper_dirty = True


def show_upper_screen(io_state: Any) -> None:
    """上のウィンドウに前の行入力のあとで書かれた内容があれば、通常の出力に表示する。

    空でない行だけを、共通の左の余白を除いて出す。Bureaucracy の申込書や、ヒントの
    メニューなど、1 文字入力で操作する画面を見えるようにする。
    """
    if not io_state.upper_dirty:
        return
    io_state.upper_dirty = False
    screen = {row: list(chars) for row, chars in io_state.upper_screen.items() if "".join(chars).strip()}
    # カーソルの位置を _ で示す (Bureaucracy の申込書は、欄を決まった順に聞かないので、
    # どの欄に打つのかが分かるようにする)。空の行 (空の画面) には付けない
    row, col = io_state.upper_cursor
    if row in screen:
        line = screen[row]
        if len(line) < col:
            line.extend(" " * (col - len(line)))
        if line[col - 1] == " ":
            line[col - 1] = "_"
        else:
            line.insert(col - 1, "_")
    rows = [("".join(screen[r])).rstrip() for r in sorted(screen)]
    rows = [r for r in rows if r.strip()]
    if not rows:
        return
    margin = min(len(r) - len(r.lstrip()) for r in rows)
    text = "\n".join(r[margin:] for r in rows)
    saved = io_state.upper_window
    io_state.upper_window = False
    try:
        _write("\n" + text + "\n")
    finally:
        io_state.upper_window = saved


def _screen_noop(*_args: Any) -> bool:
    """画面の制御 (Python では何もしない)。

    Args:
        _args: 命令の引数。

    Returns:
        常に True。
    """
    return True


# 画面を分割し、文字の装飾を変える命令。テキストの入出力では使わない
SPLIT = HLIGHT = BUFOUT = _screen_noop


def DIRIN(*_args: Any) -> bool:
    """入力元を切り替える (未対応のため何もしない)。

    Args:
        _args: 入力元の指定。

    Returns:
        常に True。
    """
    return True


# ほかのモジュールの名前 (関数の中からだけ使う)。循環 import を避けるため末尾で読む
from .context import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    get_context,
)
from .io import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    _write,
)
from .tables import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    PUT,
    PUTB,
)
