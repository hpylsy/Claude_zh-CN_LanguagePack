#!/usr/bin/env python3
"""Simulate ``LanguagePack.linux.py`` JS bundle patches against a pristine
backup and write the result to a sandbox dir, so syntax-checking with acorn
can be done without touching the live install.

Usage:
    python3 simulate_patch.py [--no-auto] [--no-hardcoded] [--no-whitelist]
                              [--src DIR] [--out DIR]

Defaults:
    --src   the OLDEST claude-zh-cn-backup-* under
            ``$XDG_DATA_HOME/claude-zh-cn-backup`` (which is the most likely
            to be pristine — first-install snapshots are taken pre-patch).
    --out   /tmp/zhcn-sim/ion-dist
    Both auto-generated and hardcoded replacement tables are applied.

Then run:
    node check.js <out>

A clean run prints "Total: N checked, 0 failed".
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PARENT = HERE.parent  # the LanguagePack project root


def load_patcher_module():
    """Load LanguagePack.linux.py as a fresh module so we can reuse the
    HARDCODED / whitelist tables verbatim. Registering it under
    ``sys.modules`` is required because the file uses @dataclass.
    """
    spec = importlib.util.spec_from_file_location(
        "lp_linux", PARENT / "LanguagePack.linux.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["lp_linux"] = module
    spec.loader.exec_module(module)
    return module


def find_default_src() -> Path:
    """Return the OLDEST backup's ion-dist subtree, raising if none found."""
    xdg = os.environ.get("XDG_DATA_HOME") or ""
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    root = base / "claude-zh-cn-backup"
    if not root.is_dir():
        raise SystemExit(
            f"backup dir not found: {root}\n"
            f"pass --src <path-to-pristine-ion-dist> or run the installer "
            f"once to create a snapshot."
        )
    candidates = sorted(
        c for c in root.iterdir()
        if c.name.startswith("claude-zh-cn-backup-")
        and (c / "resources" / "ion-dist").is_dir()
    )
    if not candidates:
        raise SystemExit(f"no usable backups under {root}")
    # Oldest first → likely pristine (later snapshots may already be patched).
    return candidates[0] / "resources" / "ion-dist"


def apply_patches(src_root: Path, out_dir: Path, *, do_auto: bool, do_hard: bool, do_whitelist: bool) -> dict:
    lp = load_patcher_module()
    # auto_replacements lives in the parent dir as a sibling module.
    sys.path.insert(0, str(PARENT))
    try:
        from auto_replacements import AUTO_PAIRS  # type: ignore
    except ImportError:
        AUTO_PAIRS = {}  # type: ignore

    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(src_root, out_dir)

    merged: dict[str, str] = {}
    if do_auto:
        merged.update(AUTO_PAIRS)
    if do_hard:
        merged.update(lp.HARDCODED_FRONTEND_REPLACEMENTS)

    stats = {"replacements": 0, "files_touched": 0, "whitelist_patched": 0}

    for js_file in sorted(out_dir.rglob("*.js")):
        if "/audio/" in js_file.as_posix():
            continue
        try:
            text = js_file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        new_text = text

        # Whitelist patch — only on assets/v1/index-*.js bundles
        if (do_whitelist and js_file.parent.name == "v1"
                and js_file.name.startswith("index-")):
            if lp.LANG_WHITELIST_NEW not in new_text:
                if lp.LANG_WHITELIST_OLD in new_text:
                    new_text = new_text.replace(
                        lp.LANG_WHITELIST_OLD, lp.LANG_WHITELIST_NEW, 1
                    )
                    stats["whitelist_patched"] += 1
                else:
                    m = lp.LANG_WHITELIST_REGEX.search(new_text)
                    if m and '"zh-CN"' not in m.group(0):
                        new_text = lp.LANG_WHITELIST_REGEX.sub(
                            r'\1,"zh-CN"]', new_text, count=1
                        )
                        stats["whitelist_patched"] += 1

        replacements = 0
        for src, dst in merged.items():
            if src == dst:
                continue
            count = new_text.count(src)
            if count:
                new_text = new_text.replace(src, dst)
                replacements += count

        if new_text != text:
            js_file.write_text(new_text, encoding="utf-8")
            stats["files_touched"] += 1
            stats["replacements"] += replacements

    return stats


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--no-auto", action="store_true", help="skip auto_replacements.AUTO_PAIRS")
    p.add_argument("--no-hardcoded", action="store_true", help="skip HARDCODED_FRONTEND_REPLACEMENTS")
    p.add_argument("--no-whitelist", action="store_true", help="skip language whitelist patch")
    p.add_argument("--src", default=None,
                   help="path to a pristine ion-dist tree (default: oldest backup)")
    p.add_argument("--out", default="/tmp/zhcn-sim/ion-dist",
                   help="sandbox output dir (will be wiped)")
    a = p.parse_args()

    src = Path(a.src) if a.src else find_default_src()
    out = Path(a.out)

    print(f"Source:    {src}")
    print(f"Out:       {out}")
    print(f"Auto:      {not a.no_auto}")
    print(f"Hardcoded: {not a.no_hardcoded}")
    print(f"Whitelist: {not a.no_whitelist}")
    stats = apply_patches(
        src, out,
        do_auto=not a.no_auto,
        do_hard=not a.no_hardcoded,
        do_whitelist=not a.no_whitelist,
    )
    print(f"\nReplacements:      {stats['replacements']}")
    print(f"Files touched:     {stats['files_touched']}")
    print(f"Whitelist patched: {stats['whitelist_patched']}")
    print(f"\nNext: node {HERE / 'check.js'} {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
