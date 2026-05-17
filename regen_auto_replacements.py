"""Regenerate ``auto_replacements.py`` from a live .deb install + the
LanguagePack ion-dist translation.

Run this once after each .deb upgrade (or after editing the LanguagePack
ion-dist translation) to keep the auto-pair table fresh::

    python3 regen_auto_replacements.py [--app-dir /usr/lib/.../dist]

The generated file is committed to the repo so end users don't need to
re-run this script themselves.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LP_EN = ROOT / "extracted-en-US" / "ion-dist" / "en-US.json"
LP_ZH = ROOT / "translated-zh-CN" / "ion-dist" / "zh-CN.json"
OUT = ROOT / "auto_replacements.py"

DEFAULT_APP_DIR = Path("/usr/lib/claude-desktop/node_modules/electron/dist")

# Common backup root used by LanguagePack.linux.py. When the live install
# has already been patched (no English defaultMessage left to scan), we
# fall back to the most recent backup so the regenerator stays useful.
DEFAULT_BACKUP_ROOT = (
    Path.home() / ".local" / "share" / "claude-zh-cn-backup"
)

# Match `defaultMessage:"..."` (react-intl) and `formatMessage({defaultMessage:"..."})`.
DM_RE = re.compile(r'defaultMessage:"((?:[^"\\]|\\.)*)"')

# Skip values we don't want to substitute on (URLs, file paths, things that
# already contain Chinese).
HAS_CJK = re.compile(r"[\u4e00-\u9fff]")
URL_RE = re.compile(r"^(https?://|file://|claude://|/[A-Za-z]|\.{0,2}/)")


def collect_bundles(app_dir: Path) -> list[Path]:
    assets = app_dir / "resources" / "ion-dist" / "assets" / "v1"
    if not assets.is_dir():
        raise SystemExit(f"assets/v1 not found under {app_dir}")
    # Cast a wide net — every JS file under v1, dedup by content hash later.
    return sorted(assets.glob("*.js"))


def _find_pristine_backup() -> Path | None:
    """Return the resources dir of the OLDEST backup under
    ``DEFAULT_BACKUP_ROOT``, if any.

    LanguagePack.linux.py snapshots ``resources/`` BEFORE patching, so
    on first install the snapshot is pristine. Subsequent installs (over
    an already-patched tree) snapshot a patched state. The oldest backup
    is therefore the most likely to be pristine — pick it.

    The corresponding ``electron/dist`` is reconstructed by treating that
    backup as a virtual app_dir; the regenerator only needs the
    ``resources/ion-dist/assets/v1/`` subtree.
    """
    if not DEFAULT_BACKUP_ROOT.is_dir():
        return None
    candidates: list[tuple[str, Path]] = []
    for child in DEFAULT_BACKUP_ROOT.iterdir():
        # backup name format: claude-zh-cn-backup-YYYYMMDD-HHMMSS[-N]
        if not child.name.startswith("claude-zh-cn-backup-"):
            continue
        if not (child / "resources").is_dir():
            continue
        candidates.append((child.name, child))
    if not candidates:
        return None
    # Sort ascending → oldest backup first; fall back to newest only if
    # nothing usable.
    candidates.sort(key=lambda t: t[0])
    return candidates[0][1]


def load_catalog() -> dict[str, str]:
    """Return english_value -> chinese_value mapping from the LanguagePack.

    Also rejects translations containing unescaped ASCII double quotes,
    because those values get inlined into ``defaultMessage:"..."`` JS
    string literals — an embedded ``"`` closes the literal early and
    produces a SyntaxError that prevents the renderer from mounting
    (white window on launch). Use Chinese curly quotes (U+201C / U+201D)
    instead.
    """
    en = json.loads(LP_EN.read_text(encoding="utf-8"))
    zh = json.loads(LP_ZH.read_text(encoding="utf-8"))
    out: dict[str, str] = {}
    bad: list[str] = []
    for k, v_en in en.items():
        if not isinstance(v_en, str):
            continue
        v_zh = zh.get(k)
        if not isinstance(v_zh, str) or v_zh == v_en:
            continue
        if '"' in v_zh:
            bad.append(k)
            continue
        out.setdefault(v_en, v_zh)
    if bad:
        print(
            f"[regen] WARNING: {len(bad)} translated values contain unescaped "
            f'ASCII double quote(s). They will be DROPPED. '
            f"Use curly quotes (\u201C / \u201D) instead. Keys: "
            + ", ".join(sorted(bad)[:8])
            + (" ..." if len(bad) > 8 else "")
        )
    return out


def collect_default_messages(bundles: list[Path]) -> set[str]:
    seen: set[str] = set()
    for path in bundles:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for m in DM_RE.finditer(text):
            value = m.group(1)
            if not value or HAS_CJK.search(value):
                continue
            if URL_RE.match(value):
                continue
            seen.add(value)
    return seen


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--app-dir", type=Path, default=DEFAULT_APP_DIR,
                   help="Path to the Claude Desktop install (electron/dist). "
                        "When the install is already patched, the script will "
                        "fall back to the most recent claude-zh-cn-backup.")
    args = p.parse_args()

    catalog = load_catalog()
    try:
        bundles = collect_bundles(args.app_dir)
    except SystemExit:
        backup = _find_pristine_backup()
        if backup is None:
            raise
        print(f"[regen] live install missing assets/v1, using backup: {backup}")
        bundles = collect_bundles(backup)
    print(f"[regen] {len(bundles)} bundle(s) to scan")
    print(f"[regen] catalog: {len(catalog)} unique en→zh values")

    all_msgs = collect_default_messages(bundles)
    print(f"[regen] {len(all_msgs)} unique English defaultMessage literal(s) found")

    pairs: dict[str, str] = {}
    untranslated: list[str] = []
    for en_value in sorted(all_msgs):
        zh_value = catalog.get(en_value)
        if zh_value is None:
            untranslated.append(en_value)
            continue
        src = f'defaultMessage:"{en_value}"'
        dst = f'defaultMessage:"{zh_value}"'
        if src == dst:
            continue
        pairs[src] = dst

    print(f"[regen] translatable: {len(pairs)}; untranslated: {len(untranslated)}")

    # If translatable count is suspiciously low, try the most recent
    # backup before giving up — the live install may already be patched
    # (every defaultMessage rewritten to Chinese, leaving only the
    # Chinese-passes-through literals as raw "English").
    if len(pairs) < 1000:
        backup = _find_pristine_backup()
        if backup is not None and backup != args.app_dir:
            print(
                f"[regen] only {len(pairs)} translatable pairs from "
                f"{args.app_dir}; retrying against backup {backup}"
            )
            bundles = collect_bundles(backup)
            all_msgs = collect_default_messages(bundles)
            print(f"[regen] backup yielded {len(all_msgs)} English literals")
            pairs = {}
            untranslated = []
            for en_value in sorted(all_msgs):
                zh_value = catalog.get(en_value)
                if zh_value is None:
                    untranslated.append(en_value)
                    continue
                src = f'defaultMessage:"{en_value}"'
                dst = f'defaultMessage:"{zh_value}"'
                if src == dst:
                    continue
                pairs[src] = dst
            print(
                f"[regen] (after backup retry) translatable: {len(pairs)}; "
                f"untranslated: {len(untranslated)}"
            )

    # Final safety: refuse to overwrite if the new table is dramatically
    # smaller than the existing one. This guards against accidentally
    # running the regenerator against an already-patched install when the
    # backup fallback also fails (e.g., backup deleted).
    existing = _existing_pair_count()
    if existing > 100 and len(pairs) < existing // 2:
        raise SystemExit(
            f"[regen] refusing to overwrite: existing file has {existing} pairs, "
            f"new build has only {len(pairs)}. The install is likely already "
            f"patched and no backup is available. Run --uninstall first, or "
            f"point --app-dir at a pristine install."
        )

    # Emit the file.
    lines = [
        '"""Auto-generated `defaultMessage:` -> Chinese substitutions.',
        "",
        "This file is regenerated by ``regen_auto_replacements.py``: it cross-references",
        "every English ``defaultMessage:\"...\"`` literal in the live .deb's frontend",
        "JS bundles against the LanguagePack ion-dist en-US ↔ zh-CN catalog and emits",
        "a flat ``AUTO_PAIRS`` mapping suitable for splatting into the patcher's",
        "``HARDCODED_FRONTEND_REPLACEMENTS``.",
        "",
        "Editing this file by hand is fine for one-off tweaks, but the bulk of the",
        "table will be overwritten the next time you run the regenerator after a",
        ".deb upgrade.",
        '"""',
        "from __future__ import annotations",
        "",
        f"# Generated from {len(bundles)} bundles + {len(catalog)} catalog entries.",
        f"# {len(pairs)} translatable; {len(untranslated)} untranslated (kept as English).",
        "AUTO_PAIRS: dict[str, str] = {",
    ]
    for src, dst in pairs.items():
        lines.append(f"    {src!r}: {dst!r},")
    lines.append("}")
    lines.append("")

    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"[regen] wrote {OUT} ({OUT.stat().st_size} bytes)")
    return 0


def _existing_pair_count() -> int:
    """Best-effort: count AUTO_PAIRS in the existing output file by
    counting lines starting with `    'defaultMessage:`."""
    if not OUT.is_file():
        return 0
    try:
        text = OUT.read_text(encoding="utf-8")
    except OSError:
        return 0
    return text.count("    'defaultMessage:")


if __name__ == "__main__":
    raise SystemExit(main())
