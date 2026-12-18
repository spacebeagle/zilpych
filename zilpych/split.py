"""Per-module output files: one generated file for each Python module of the game.

The generators emit every routine inside a module section::

    @@zilpych-module gverbs
    ...routines of gverbs.py...
    @@zilpych-end

`split` moves each section into ``<stem>/<module><ext>`` next to the main output and leaves an ``Include`` (Inform 6) or
``.INSERT`` (ZAP) in its place; `merge` only removes the marker lines.  Both directives are plain textual inclusion, so
the compiled story is the same either way.  A V4+ ZAP module file starts with the main file's ``.NEW`` line: zapf reads
an inserted file with the V3 opcodes otherwise.
"""

from __future__ import annotations

import re
from pathlib import Path

BEGIN = "@@zilpych-module "
END = "@@zilpych-end"


def module_sections(items: list[tuple[str, str]]) -> list[str]:
    """Wrap ``(module, text)`` items, in order, in module markers (consecutive items of a module share a section)."""
    out: list[str] = []
    cur = None
    for mod, text in items:
        if mod != cur:
            if cur is not None:
                out.append(END)
            out.append(BEGIN + mod)
            cur = mod
        out.append(text)
    if cur is not None:
        out.append(END)
    return out


def merge(text: str) -> str:
    """The single-file output: the text without the marker lines."""
    return "\n".join(ln for ln in text.split("\n") if not ln.startswith(BEGIN) and ln != END)


def split(text: str, main: Path, zap: bool) -> tuple[str, dict[Path, str]]:
    """Return the main file's text and ``{path: text}`` of the module files.

    Module files go to the folder ``<main stem>/`` beside the main file; the directive names them relative to the main
    file's folder (Inform finds them through ``+include_path``, zapf relative to its working directory).
    """
    ext = ".zap" if zap else ".inf"
    folder = main.parent / main.stem
    # zapf parses an inserted file with the V3 opcode table unless the file repeats the main file's .NEW directive
    m = re.search(r"^\t\.NEW \d+$", text, re.M) if zap else None
    prefix = [m.group(0)] if m else []
    files: dict[Path, str] = {}
    out: list[str] = []
    body: list[str] | None = None
    name = ""
    for ln in text.split("\n"):
        if ln.startswith(BEGIN):
            mod = ln[len(BEGIN):]
            name, n = mod, 1
            while folder / (name + ext) in files:     # a module whose routines are not contiguous
                n += 1
                name = f"{mod}_{n}"
            body = list(prefix)
            continue
        if ln == END and body is not None:
            files[folder / (name + ext)] = "\n".join(body) + "\n"
            rel = f"{main.stem}/{name}{ext}"
            out.append(f'\t.INSERT "{rel}"' if zap else f'Include "{rel}";')
            body = None
            continue
        (out if body is None else body).append(ln)
    return "\n".join(out), files


def write(text: str, main: Path, zap: bool, merged: bool) -> list[Path]:
    """Write the output (the main file last); return the module files written."""
    main.parent.mkdir(parents=True, exist_ok=True)
    if merged:
        main.write_text(merge(text), encoding="ascii", newline="\n")
        return []
    head, files = split(text, main, zap)
    folder = main.parent / main.stem
    folder.mkdir(exist_ok=True)
    ext = ".zap" if zap else ".inf"
    for old in folder.glob("*" + ext):                # module files of an earlier run that no longer exist
        if old not in files:
            old.unlink()
    for path, body in files.items():
        path.write_text(body, encoding="ascii", newline="\n")
    main.write_text(head, encoding="ascii", newline="\n")
    return list(files)
