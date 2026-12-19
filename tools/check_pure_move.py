"""Prove a module split is a pure move (not shipped).

Compares the normalised syntax tree (`ast.dump`, no line numbers) of every
definition in the old module(s) at a git revision with the same definition
in the new module(s) of the working tree. Methods are keyed by their name
inside the target class; mixin classes count as that class.

usage: python3 tools/check_pure_move.py REV OLD.py[,OLD2.py] NEW.py[,...] \
           --class JobEngine=EngineRecords,EngineRun [--rename _old=new]

A `--rename` (a private helper made public because two modules use it) is
applied to the old definitions before the comparison and printed.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys


def defs(tree: ast.Module, merged: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name in merged:
            owner = merged[node.name]
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    out[f"{owner}.{item.name}"] = ast.dump(item)
                elif isinstance(item, (ast.Assign, ast.AnnAssign)):
                    out[f"{owner}.{ast.unparse(item).split('=')[0].strip()}"] = ast.dump(item)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out[node.name] = ast.dump(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            out[ast.unparse(node).split("=")[0].strip()] = ast.dump(node)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("rev")
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--class", dest="classes", action="append", default=[])
    ap.add_argument("--rename", action="append", default=[])
    args = ap.parse_args()
    merged: dict[str, str] = {}
    for spec in args.classes:
        owner, _, mixins = spec.partition("=")
        merged[owner] = owner
        for m in filter(None, mixins.split(",")):
            merged[m] = owner
    before: dict[str, str] = {}
    for path in args.old.split(","):
        text = subprocess.run(["git", "show", f"{args.rev}:{path}"], check=True,
                              capture_output=True, text=True).stdout
        before.update(defs(ast.parse(text), merged))
    for spec in args.rename:
        old, _, new = spec.partition("=")
        print(f"rename: {old} -> {new}")
        before = {(new if k == old else k): v.replace(f"'{old}'", f"'{new}'")
                  for k, v in before.items()}
    after: dict[str, str] = {}
    for path in args.new.split(","):
        with open(path, encoding="utf-8") as f:
            after.update(defs(ast.parse(f.read()), merged))
    same = sorted(k for k in before if after.get(k) == before[k])
    changed = sorted(k for k in before if k in after and after[k] != before[k])
    missing = sorted(k for k in before if k not in after)
    added = sorted(k for k in after if k not in before)
    print(f"definitions before: {len(before)}, identical after: {len(same)}")
    print(f"changed: {changed or 'none'}")
    print(f"missing: {missing or 'none'}")
    print(f"new: {added or 'none'}")
    return 0 if not changed and not missing else 1


if __name__ == "__main__":
    sys.exit(main())
