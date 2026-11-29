"""Fail if any function in the assistant scripts is missing type hints.

This repo's standard is Python 3.11+ with *every* function fully annotated
(arguments and return). The CI runs this script on each push.

Usage:
    python scripts/check_annotations.py [path ...]

Each argument may be a file or a directory; directories are searched
recursively for ``*.py`` files. With no arguments the whole ``src/`` package is checked,
plus the bounded novamind subset declared in pyproject.toml (P1-1); the rest of
``src/novamind`` and ``src/legacy_root`` are skipped.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = ROOT / "pyproject.toml"
DEFAULT_FILES: tuple[str, ...] = ("src",)
SKIP_ARGS: frozenset[str] = frozenset({"self", "cls"})
# Scope: the whole gated surface (framework + workbench layers under src/).
# The broad novamind layer keeps its own typing legacy; P1-1 promotes only the
# explicit subset from pyproject.toml. legacy_root stays frozen.
SKIP_DIR_NAMES: frozenset[str] = frozenset({"novamind", "legacy_root"})


def missing_hints(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Return the parameter names (and 'return') that lack an annotation."""
    args = func.args
    missing: list[str] = [
        arg.arg
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs)
        if arg.arg not in SKIP_ARGS and arg.annotation is None
    ]
    if args.vararg is not None and args.vararg.annotation is None:
        missing.append("*" + args.vararg.arg)
    if args.kwarg is not None and args.kwarg.annotation is None:
        missing.append("**" + args.kwarg.arg)
    if func.returns is None:
        missing.append("return")
    return missing


def check_file(path: Path) -> list[str]:
    """Return a list of ``path:line name: missing ...`` problem lines."""
    tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            missing = missing_hints(node)
            if missing:
                problems.append(
                    f"{path}:{node.lineno} {node.name}: missing {', '.join(missing)}"
                )
    return problems


def novamind_subset() -> tuple[Path, ...]:
    """Return the bounded P1-1 novamind files promoted from pyproject.toml."""
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    names: list[str] = (
        data.get("tool", {})
        .get("nexus", {})
        .get("novamind_quality_gate", {})
        .get("files", [])
    )
    return tuple(ROOT / name for name in names)


def expand(paths: list[Path]) -> list[Path]:
    """Expand directories into their ``*.py`` files (recursively)."""
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            files.extend(
                sorted(
                    p
                    for p in path.rglob("*.py")
                    if p.is_file() and not any(part in SKIP_DIR_NAMES for part in p.parts)
                )
            )
        else:
            files.append(path)
    if Path("src") in paths:
        for promoted in novamind_subset():
            if promoted not in files:
                files.append(promoted)
    return files


def main(argv: list[str]) -> int:
    """Entry point: check every file and report."""
    files = expand([Path(p) for p in (argv[1:] or DEFAULT_FILES)])
    all_problems: list[str] = []
    for path in files:
        all_problems.extend(check_file(path))

    if all_problems:
        print("\n".join(all_problems))
        print(f"\nFAIL: {len(all_problems)} function(s) not fully type-annotated.")
        return 1

    print(f"OK: all functions fully type-annotated in {len(files)} file(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
