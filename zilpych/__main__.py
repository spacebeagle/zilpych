"""zilpych: translate a zilpy-generated Python game into an Inform 6 story.

Usage:  python -m zilpych <game_dir> -o out.inf [--meta out.json] [--merge]

By default each Python module's routines go to their own file, out/<module>.inf (or .zap), included by out.inf;
--merge writes a single file.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .game import Game
from .gen import Generator
from .gen_zap import ZapGenerator
from .genx import GlulxGenerator
from .split import write


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="zilpych")
    ap.add_argument("game_dir")
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--meta", help="dictionary patch data (default: <output>.json)")
    ap.add_argument("--trace", action="store_true", help="print routine names on entry")
    ap.add_argument("--det-random", action="store_true", help="deterministic LCG instead of random (for testing)")
    ap.add_argument("--glulx", action="store_true", help="generate a Glulx story (default: Z-machine V3)")
    ap.add_argument("--zap", action="store_true", help="generate ZAP assembly for zapf (native Z-machine V3)")
    ap.add_argument("--lint", action="store_true", help="print detailed build diagnostics and lint warnings")
    ap.add_argument("--merge", action="store_true",
                    help="write everything to one file (default: one file per Python module in <output stem>/)")
    args = ap.parse_args(argv)
    if args.glulx and args.zap:
        ap.error("--glulx and --zap are mutually exclusive")

    t0 = time.perf_counter()
    if args.lint:
        print(f"[lint] loading AST from {args.game_dir}...", file=sys.stderr)
    game = Game(args.game_dir)
    if args.lint:
        print(f"[lint] loading zilrt runtime ({len(game.objects)} objects, {len(game.routines)} routines, "
              f"{len(game.globals)} globals)...", file=sys.stderr)
    game.load_runtime()
    gen_cls = ZapGenerator if args.zap else (GlulxGenerator if args.glulx else Generator)
    gen = gen_cls(game, trace=args.trace, det_random=args.det_random, lint=args.lint)
    text, meta = gen.generate()
    out = Path(args.output)
    modules = write(text, out, zap=args.zap, merged=args.merge)
    Path(args.meta or str(out) + ".json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    if args.lint:
        for line in gen.lint_report():
            print(line, file=sys.stderr)
    for w in game.warnings:
        print("warning:", w, file=sys.stderr)
    notes = [e for e in gen.errors if e.startswith(("note:", "warning:"))]
    gen.errors = [e for e in gen.errors if e not in notes]
    for e in notes:
        print(e, file=sys.stderr)
    for e in gen.errors:
        print("error:", e, file=sys.stderr)
    elapsed = f" in {time.perf_counter() - t0:.2f}s" if args.lint else ""
    extra = f" + {len(modules)} module files in {out.parent / out.stem}" if modules else ""
    print(f"wrote {out}{extra} ({len(text)} bytes, {len(gen.errors)} errors){elapsed}")
    return 1 if gen.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())



