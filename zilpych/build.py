"""Build pipeline: zilpych -> Inform 6 (with computed abbreviations) -> V3 story -> dictionary patch."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from .patch import patch

ROOT = Path(__file__).resolve().parent.parent
INFORM = ROOT / "inform6" / "bin" / "inform6.exe"
ZAPF = ROOT / "zilf" / "bin" / "zapf.exe"
ABBREVS = "$MAX_ABBREVS=96"  # V3 allows 96 abbreviations; Inform defaults to 64
OMIT = "$OMIT_UNUSED_ROUTINES=1"  # routines nothing refers to (the helper library has many)
HERE = Path(__file__).resolve().parent


def inc(src: Path) -> str:
    """Inform's include path: the source's folder (module files ``<stem>/<module>.inf``) and this one (ZilInform.h)."""
    return f"+include_path={src.resolve().parent},{HERE}"


_INSERT_RE = re.compile(r'^\s*\.INSERT\s+"([^"]+)"\s*$', re.M)


def _expand_inserts(text: str, base: Path) -> str:
    """The ZAP text with ``.INSERT`` lines replaced by the files they name (relative to ``base``)."""
    def sub(m: re.Match) -> str:
        p = base / m.group(1)
        if not p.suffix:
            p = p.with_suffix(".zap")
        return _expand_inserts(p.read_text(encoding="ascii"), base)
    return _INSERT_RE.sub(sub, text)


_WARN_RE = re.compile(r"^(.+?)\((\d+)\):\s*Warning:\s*(.+)$")


def run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([str(INFORM), *args], capture_output=True, text=True)


def _report_inform_lint(stdout: str, stderr: str) -> None:
    """Summarize Inform 6 warnings (printing non-boilerplate warnings verbatim) and show stats."""
    text = "\n".join(p for p in (stdout, stderr) if p)
    lines = text.splitlines()
    counts: Counter[str] = Counter()
    other: list[str] = []
    stats: list[str] = []
    in_stats = False
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith(("In:", "Allocated:", "Out:", "Compiled with", "Completed in")):
            in_stats = True
        if in_stats:
            stats.append(ln)
            i += 1
            continue
        m = _WARN_RE.match(ln)
        if m:
            msg = m.group(3)
            if "declared but not used" in msg:
                counts["unused"] += 1
            elif "This statement can never be reached" in msg:
                counts["unreachable"] += 1
            elif "'=' used as condition" in msg:
                counts["assign-in-cond"] += 1
            elif "Property name in expression is not qualified by object" in msg:
                counts["unqualified-prop"] += 1
            else:
                counts["other"] += 1
                other.append(ln)
                if i + 1 < len(lines) and lines[i + 1].startswith(">"):
                    other.append(lines[i + 1])
                    i += 1
            if i + 1 < len(lines) and lines[i + 1].startswith(">") and (not other or other[-1] != lines[i + 1]):
                i += 1
        i += 1
    total = sum(counts.values())
    if total:
        order = ("unused", "unreachable", "assign-in-cond", "unqualified-prop", "other")
        parts = ", ".join(f"{k}={counts[k]}" for k in order if counts[k])
        print(f"[lint] Inform 6 warnings: {total} total ({parts})", file=sys.stderr)
        for ln in other:
            print(f"[lint]   {ln}", file=sys.stderr)
    else:
        print("[lint] Inform 6 warnings: 0", file=sys.stderr)
    if stats:
        print("--- Inform 6 stats ---", file=sys.stderr)
        for ln in stats:
            print(ln, file=sys.stderr)


def build(inf: Path, story: Path, lint: bool = False) -> int:
    meta = Path(str(inf) + ".json")
    work = story.parent
    t_all = time.perf_counter()
    # 1. let Inform choose abbreviations (text is encoded identically in V8)
    tmp = work / "abbrev.z8"
    if lint:
        print(f"[lint] [1/3] computing V3 abbreviations from {inf}...", file=sys.stderr)
    t0 = time.perf_counter()
    r = run([inc(inf), ABBREVS, OMIT, "-w", "-v8", "-u", "-~S", str(inf), str(tmp)])
    abbr = [ln for ln in r.stdout.splitlines() if ln.startswith('Abbreviate "')]
    if not abbr:
        print(r.stdout, r.stderr, file=sys.stderr)
        return 1
    if lint:
        print(f"[lint] [1/3] computed {len(abbr)} abbreviations in {time.perf_counter() - t0:.2f}s", file=sys.stderr)
    final = work / (inf.stem + "_final.inf")
    final.write_text("\n".join(abbr) + "\n" + inf.read_text(encoding="ascii"), encoding="ascii", newline="\n")
    # 2. compile for V3
    flags = [inc(inf), ABBREVS, OMIT, "-v3", "-e", "-~S"]
    if lint:
        flags.append("-s")
        print(f"[lint] [2/3] compiling V3 story {final} -> {story}...", file=sys.stderr)
    else:
        flags.append("-w")
    t0 = time.perf_counter()
    r = run([*flags, str(final), str(story)])
    if r.returncode != 0 or not story.exists():
        print(r.stdout, r.stderr, file=sys.stderr)
        return 1
    if lint:
        print(f"[lint] [2/3] compiled V3 story in {time.perf_counter() - t0:.2f}s", file=sys.stderr)
        _report_inform_lint(r.stdout, r.stderr)
    # 3. patch the dictionary
    if lint:
        print(f"[lint] [3/3] patching V3 dictionary using {meta}...", file=sys.stderr)
    info = patch(str(story), str(meta))
    size = story.stat().st_size
    if lint:
        pct = size * 100.0 / 131072
        rem = 131072 - size
        print(f"[lint] V3 story size: {size} / 131072 bytes ({pct:.1f}%, {rem} bytes free)", file=sys.stderr)
        if info["missing"]:
            print(f"[lint] LINT: {len(info['missing'])} dictionary entry(ies) missing during patch: {info['missing']}",
                  file=sys.stderr)
        print(f"[lint] total build time: {time.perf_counter() - t_all:.2f}s", file=sys.stderr)
    print(f"built {story} ({size} bytes); dictionary entries={info['entries']} "
          f"separators={info['separators']!r} missing={info['missing']}")
    return 0


def build_glulx(inf: Path, ulx: Path, lint: bool = False) -> int:
    t0 = time.perf_counter()
    flags = [inc(inf), OMIT, "-G", "-~S"]
    if lint:
        flags.append("-s")
        print(f"[lint] [1/1] compiling Glulx story {inf} -> {ulx}...", file=sys.stderr)
    else:
        flags.append("-w")
    r = run([*flags, str(inf), str(ulx)])
    if r.returncode != 0 or not ulx.exists():
        print(r.stdout, r.stderr, file=sys.stderr)
        return 1
    if lint:
        print(f"[lint] [1/1] compiled Glulx story in {time.perf_counter() - t0:.2f}s", file=sys.stderr)
        _report_inform_lint(r.stdout, r.stderr)
    size = ulx.stat().st_size
    print(f"built {ulx} ({size} bytes)")
    return 0


def _extract_zap_abbrevs(stdout: str) -> str:
    """Extract .FSTR / WORDS:: block from `zapf -A` output (without .ENDI)."""
    lines = stdout.splitlines()
    out: list[str] = []
    started = False
    for ln in lines:
        s = ln.strip()
        if s.startswith(".FSTR ") or s.startswith("WORDS::"):
            started = True
        if not started:
            continue
        if s == ".ENDI":
            break
        out.append(ln)
    return "\n".join(out)


def _make_abbr_dummy_zap(src_text: str) -> str:
    """Build a minimal .NEW 8 ZAP file containing all strings from ``src_text`` for `zapf -A`."""
    gstrs: list[str] = []
    # Match .GSTR / .STRL / PRINTI / PRINTR string literals (handling "" escapes and multi-line strings)
    pat = re.compile(r'(?:\.GSTR\s+[^\s,]+,|\.STRL\s+|PRINT[IR]\s+)("(?:[^"]|"")*")')
    for idx, m in enumerate(pat.finditer(src_text), 1):
        gstrs.append(f"\t.GSTR S?{idx},{m.group(1)}")
    return (
        "\t.NEW 8\n"
        "\tFLAGS2=0\n\tEXTAB=0\n\tTCHARS=0\n"
        "WORDS:: .TABLE\n\t.ENDT\n"
        "GLOBAL:: .TABLE\n\t.ENDT\n"
        "OBJECT:: .TABLE\n" + "\t.WORD 0\n" * 63 + "\t.ENDT\n"
        "IMPURE::\n"
        "VOCAB:: .TABLE\n\t.BYTE 0,9\n\t.WORD 0\n\t.ENDT\n"
        "ENDLOD::\n"
        "\t.FUNCT M\nSTART::\n\tQUIT\n"
        + "\n".join(gstrs)
        + "\n\t.END\n"
    )


def build_zap(zap_file: Path, story: Path, lint: bool = False) -> int:
    t_all = time.perf_counter()
    story.parent.mkdir(parents=True, exist_ok=True)
    zap_file, story = zap_file.resolve(), story.resolve()
    work = story.parent
    src_text = zap_file.read_text(encoding="ascii")
    # zapf looks up .INSERT files relative to its working directory: run it in the main file's folder
    base = zap_file.parent

    def zapf(args: list[str]) -> subprocess.CompletedProcess:
        return subprocess.run([str(ZAPF), *args], capture_output=True, text=True, cwd=base)

    is_v4 = "\t.NEW 4" in src_text or "\t.NEW 5" in src_text
    limit = 262144 if is_v4 else 131072
    ver_label = "V4+" if is_v4 else "V3"
    # 1. Compute optimal abbreviations (96) with zapf -A
    tmp_out = work / (zap_file.stem + ("_abbr_tmp.z4" if is_v4 else "_abbr_tmp.z3"))
    if lint:
        print(f"[lint] [1/2] computing ZAP abbreviations (-A) from {zap_file}...", file=sys.stderr)
    t0 = time.perf_counter()
    r = zapf(["-A", "-q", str(zap_file), str(tmp_out)])
    abbr_block = _extract_zap_abbrevs(r.stdout)
    if not abbr_block:
        # Story exceeds uncompressed limit (e.g. >128K in V3 or >256K in V4): extract all strings into a .NEW 8 dummy
        d_zap = work / (zap_file.stem + "_abbr_dummy.zap")
        d_out = work / (zap_file.stem + "_abbr_dummy.z8")
        d_zap.write_text(_make_abbr_dummy_zap(_expand_inserts(src_text, base)), encoding="ascii", newline="\n")
        r = zapf(["-A", "-q", str(d_zap), str(d_out)])
        abbr_block = _extract_zap_abbrevs(r.stdout)
        d_zap.unlink(missing_ok=True)
        d_out.unlink(missing_ok=True)
    tmp_out.unlink(missing_ok=True)

    target_zap = zap_file
    if abbr_block and "WORDS:: .TABLE\n\t.ENDT" in src_text:
        nfstr = sum(1 for ln in abbr_block.splitlines() if ln.strip().startswith(".FSTR "))
        if lint:
            print(f"[lint] [1/2] computed {nfstr} abbreviations in {time.perf_counter() - t0:.2f}s", file=sys.stderr)
        final_zap = work / (zap_file.stem + "_final.zap")
        final_zap.write_text(src_text.replace("WORDS:: .TABLE\n\t.ENDT", abbr_block, 1), encoding="ascii", newline="\n")
        target_zap = final_zap
    elif lint:
        print(f"[lint] [1/2] skipped abbreviations (none extracted) in {time.perf_counter() - t0:.2f}s", file=sys.stderr)

    # 2. Final assembly
    cmd = ["-r", "88", "-s", "840726"]
    if not lint:
        cmd.append("-q")
    cmd += [str(target_zap), str(story)]
    if lint:
        print(f"[lint] [2/2] assembling ZAP {target_zap} -> {story}...", file=sys.stderr)
    t0 = time.perf_counter()
    r = zapf(cmd)
    if r.returncode != 0 or not story.exists():
        print(r.stdout, r.stderr, file=sys.stderr)
        return 1
    size = story.stat().st_size
    if lint:
        if r.stdout.strip():
            print(r.stdout.strip(), file=sys.stderr)
        if r.stderr.strip():
            print(r.stderr.strip(), file=sys.stderr)
        pct = size * 100.0 / limit
        rem = limit - size
        print(f"[lint] {ver_label} story size: {size} / {limit} bytes ({pct:.1f}%, {rem} bytes free) "
              f"(asm {time.perf_counter() - t0:.2f}s, total {time.perf_counter() - t_all:.2f}s)", file=sys.stderr)
    print(f"built {story} ({size} bytes)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="zilpych.build")
    ap.add_argument("--glulx", action="store_true", help="compile a Glulx story instead of Z-machine V3")
    ap.add_argument("--zap", action="store_true", help="assemble a ZAP file with zapf.exe")
    ap.add_argument("--lint", action="store_true", help="show detailed build progress, compiler warnings and stats")
    ap.add_argument("inf", type=Path)
    ap.add_argument("out", type=Path)
    args = ap.parse_args(argv)
    if args.zap:
        return build_zap(args.inf, args.out, lint=args.lint)
    if args.glulx:
        return build_glulx(args.inf, args.out, lint=args.lint)
    return build(args.inf, args.out, lint=args.lint)


if __name__ == "__main__":
    raise SystemExit(main())



