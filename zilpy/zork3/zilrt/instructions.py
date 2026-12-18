"""演算と、ほかに分類しない ZIL の命令 (RANDOM・BTST・INTBL?・SOUND・APPLY など)。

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


def _build_dem_context(ctx: Any, routine_name: str) -> str:
    """DecisionModel 向けに現在の部屋・主体・直近出力をまとめる。"""
    here = getattr(ctx, "HERE", None)
    winner = getattr(ctx, "WINNER", None)
    prsa = getattr(ctx, "PRSA", None)
    prso = getattr(ctx, "PRSO", None)
    parts = [f"Routine: {routine_name}"]
    if here:
        parts.append(f"Room: {getattr(here, 'desc', '') or getattr(here, 'name', here)}")
    if winner:
        parts.append(f"Actor: {getattr(winner, 'desc', '') or getattr(winner, 'name', winner)}")
    if prsa:
        parts.append(f"Action: {prsa} {getattr(prso, 'name', prso) if prso else ''}".strip())
    recent = ctx.io.recent_output.strip()
    if recent:
        parts.append(f"Recent output:\n{recent}")
    return "\n".join(parts)


def _dem_random(limit: int, ctx: Any, hook: Any) -> int | None:
    """decision_hook 有効時のみ PICK_ONE / ZPROB の乱数判定を DecisionModel に委ねる。"""
    try:
        frame = _sys._getframe(2)
        caller = frame.f_code.co_name

        # 1) PICK_ONE / RANDOM_ELEMENT: 文字列候補テーブルから文脈に合う1つを選ぶ
        if caller in ("PICK_ONE", "RANDOM_ELEMENT"):
            table = frame.f_locals.get("RFROB") if caller == "PICK_ONE" else frame.f_locals.get("FROB")
            if table is not None:
                from .tables import GET
                candidates = [GET(table, i) for i in range(1, limit + 1)]
                if len(candidates) >= 2 and all(isinstance(c, str) and c for c in candidates):
                    unique = list(dict.fromkeys(candidates[:64]))
                    if len(unique) >= 2:
                        outer = frame.f_back.f_code.co_name if frame.f_back else caller
                        dem_ctx = _build_dem_context(ctx, outer)
                        picked = hook.decide_choice(dem_ctx, {c: 1.0 for c in unique})
                        return candidates.index(picked) + 1

        # 2) ZPROB(BASE): デーモン / キャラアクション内の確率判定を eval_fuzzy で補正する
        if caller == "ZPROB" and frame.f_back is not None:
            outer = frame.f_back.f_code.co_name
            base = frame.f_locals.get("BASE")
            if isinstance(base, (int, float)) and (
                outer.startswith("I_") or outer.endswith("_F") or getattr(ctx, "WINNER", None) != getattr(ctx, "PLAYER", None)
            ):
                prior = max(0.0, min(1.0, float(base) / float(limit)))
                dem_ctx = _build_dem_context(ctx, outer)
                pred = f"event_or_npc_action_triggers_in_{outer}"
                prob = hook.eval_fuzzy(dem_ctx, {pred: prior}).get(pred, prior)
                return 1 if ctx.random.random() < prob else limit
    except Exception:
        return None
    return None


def RANDOM(limit: int) -> int:
    """1 から limit までの乱数を返す。limit が負なら乱数の種を設定する。

    Args:
        limit: 上限 (負の場合は乱数の種)。

    Returns:
        乱数。種を設定した場合は 0。
    """
    ctx = get_context()
    rng = ctx.random
    if limit <= 0:
        rng.seed(-limit or None)
        return 0
    hook = ctx.io.decision_hook
    if hook is not None and limit > 1:
        chosen = _dem_random(limit, ctx, hook)
        if chosen is not None:
            return chosen
    return rng.randint(1, limit)


def ASCII(value: int | str) -> int | str:
    """文字と ASCII コードを相互に変換する。

    Args:
        value: 文字列なら先頭文字のコード、整数ならそのコードの文字へ変換する。

    Returns:
        整数 (文字列を渡した場合) または 1 文字の文字列 (整数を渡した場合)。
    """
    if isinstance(value, str):
        return ord(value[0]) if value else 0
    return chr(value)


def BTST(value: int, mask: int) -> bool:
    """mask のビットがすべて value に立っているかを判定する。

    Args:
        value: 調べる値。
        mask: ビットマスク。

    Returns:
        すべて立っていれば True。
    """
    return (value & mask) == mask




def INTBL_p(value: Any, table: Any, count: int, form: int | None = None) -> Any:
    """テーブルの先頭 count 個の要素に value があるかを調べる。

    Args:
        value: 探す値。
        table: 探すテーブル。
        count: 調べる要素の数。
        form: 要素の形 (省略時はワード)。最上位ビットが立てばワード、下位 7 ビットが要素のバイト数。

    Returns:
        見つけた要素を指すテーブルの参照 (真)。なければ False。
    """
    # Z-machine の scan_table と同じく、見つけた要素の位置 (テーブルの途中を指す参照) を返す。
    # Bureaucracy の SETUP-SIGNS-AND-DESK は、その位置から <ZBACK .TT 4> で戻って読む
    # (runtime/lua の ZG.INTBL_p と同じ。form は第 4 引数: 最上位ビットが立てばワード、下位 7 ビットが要素の大きさ)
    if not isinstance(table, Table):
        return any(GET(table, i) == value for i in range(count))
    is_byte = form is not None and (form & 0x80) == 0
    step = (form & 0x7F) if form is not None else 2
    for i in range(count or 0):
        cur = REST(table, i * step)
        item = GETB(cur, 0) if is_byte else GET(cur, 0)
        if item == value:
            return cur
    return False


def SOUND(*_args: Any) -> bool:
    """効果音を鳴らす (Python では何もしない)。

    Args:
        _args: 効果音の番号など (使わない)。

    Returns:
        常に True。
    """
    return True


def APPLY(func: Any, *args: Any) -> Any:
    """ルーチンを呼び出す。

    Z-machine と同じく、ルーチンが受け取れる数を超えた引数は捨てる
    (例: 引数を取らない ACTION ルーチンを、引数付きで呼ぶ PERFORM)。
    足りない必須引数は 0 で補う (Z-machine では渡されなかった引数は 0 になる。
    例: AMFV の NEWSPAPER-DISPENSER-F (RARG) を引数なしで呼ぶ物体の ACTION)。

    Args:
        func: ルーチン (呼び出せない値の場合は何もしない)。
        args: ルーチンへの引数。

    Returns:
        ルーチンの戻り値。呼び出せない場合は False。
    """
    if not callable(func):
        return False
    code = getattr(func, "__code__", None)
    if code is not None:
        if not code.co_flags & _CO_VARARGS and len(args) > code.co_argcount:
            args = args[: code.co_argcount]
        required = code.co_argcount - len(getattr(func, "__defaults__", None) or ())
        if len(args) < required:
            args = args + (0,) * (required - len(args))
    return func(*args)


# ほかのモジュールの名前 (関数の中からだけ使う)。循環 import を避けるため末尾で読む
from .context import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    _CO_VARARGS,
    get_context,
)
from .tables import (  # noqa: E402  (呼ぶときにだけ要る名前。循環 import を避けるため末尾で読む)
    GET,
    GETB,
    REST,
    Table,
)
