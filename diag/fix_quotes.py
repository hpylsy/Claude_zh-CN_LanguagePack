#!/usr/bin/env python3
"""One-shot rewrite of unescaped ASCII double quotes in
``translated-zh-CN/ion-dist/zh-CN.json`` to Chinese curly quotes
(U+201C / U+201D), alternating open/close per occurrence.

Run ``audit_quotes.py`` first to see what will change.
"""
from __future__ import annotations
import json
from pathlib import Path

CATALOG = (
    Path(__file__).resolve().parent.parent
    / "translated-zh-CN" / "ion-dist" / "zh-CN.json"
)

OPEN, CLOSE = "\u201C", "\u201D"  # " "


def alternate(value: str) -> str:
    out = []
    is_open = True
    for ch in value:
        if ch == '"':
            out.append(OPEN if is_open else CLOSE)
            is_open = not is_open
        else:
            out.append(ch)
    return "".join(out)


def main() -> int:
    if not CATALOG.is_file():
        raise SystemExit(f"catalog not found: {CATALOG}")
    with CATALOG.open(encoding="utf-8") as f:
        data = json.load(f)

    fixed = 0
    for key, value in list(data.items()):
        if not isinstance(value, str) or '"' not in value:
            continue
        new_value = alternate(value)
        if new_value != value:
            data[key] = new_value
            fixed += 1
            print(f"  [{key}]")
            print(f"    -> {new_value!r}")

    if fixed:
        with CATALOG.open("w", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        print(f"\nUpdated {fixed} entries in {CATALOG}")
    else:
        print("\nNothing to fix.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
