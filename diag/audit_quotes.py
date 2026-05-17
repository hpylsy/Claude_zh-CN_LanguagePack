#!/usr/bin/env python3
"""Audit ``translated-zh-CN/ion-dist/zh-CN.json`` for translation values
that contain unescaped ASCII double quotes.

Why: those values get inlined into ``defaultMessage:"..."`` JS string
literals by the patcher. An embedded ASCII ``"`` closes the literal early,
which produces a SyntaxError at runtime — the renderer fails to mount and
Claude Desktop opens a blank window.

Fix: use Chinese curly quotes (U+201C ``"`` and U+201D ``"``) instead, or
run ``fix_quotes.py``.
"""
from __future__ import annotations
import json
from pathlib import Path

CATALOG = (
    Path(__file__).resolve().parent.parent
    / "translated-zh-CN" / "ion-dist" / "zh-CN.json"
)


def main() -> int:
    if not CATALOG.is_file():
        raise SystemExit(f"catalog not found: {CATALOG}")
    with CATALOG.open(encoding="utf-8") as f:
        data = json.load(f)

    bad = [
        (k, v) for k, v in data.items()
        if isinstance(v, str) and '"' in v
    ]

    print(f"Catalog: {CATALOG}")
    print(f"Entries with ASCII double-quote: {len(bad)} / {len(data)}\n")
    for k, v in bad:
        print(f"  [{k}] {v!r}")

    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
