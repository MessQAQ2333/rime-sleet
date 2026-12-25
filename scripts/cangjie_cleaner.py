#!/usr/bin/env python3
"""Unicode block blacklist cleaner and optional upstream updater for cangjie5.dict.yaml.

Design principle (CJKV Future-Proofing):
    Uses an EXPLICIT Unicode block BLACKLIST of known non-Han scripts, symbols,
    punctuation, Private Use Areas, and SMP/Tag planes — NEVER a CJK whitelist.
    All current and future CJKV Unified Ideograph extensions (including BMP URO,
    Ext A, Plane 2 Ext B–F/I and unassigned slots, Plane 3 Ext G/H/J U+323B0–3347F
    and future Ext K/L/..., plus unassigned Planes 4–13) are guaranteed preserved.

User-requested kept ranges (explicitly NOT blacklisted):
    - U+2E80–U+2EFF  CJK Radicals Supplement
    - U+2F00–U+2FDF  Kangxi Radicals
    - U+3005         Ideographic Iteration Mark (々)
    - U+3007         Ideographic Number Zero (〇)
    - U+31C0–U+31EF  CJK Strokes
    - U+3400–U+4DBF  CJK Unified Ideographs Extension A
    - U+4E00–U+9FFF  CJK Unified Ideographs (URO)
    - U+F900–U+FAFF  CJK Compatibility Ideographs
    - U+20000–U+2FFFF Plane 2 (SIP: Ext B–F, I, Compat Supp, future CJKV)
    - U+30000–U+3FFFF Plane 3 (TIP: Ext G, H, J U+323B0–3347F, future Ext K/L/...)
    - U+40000–U+DFFFF Unassigned future Unicode planes 4–13
"""

from __future__ import annotations

import datetime
import os
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import requests

DEFAULT_UPSTREAM_CANGJIE_URL = (
    "https://raw.githubusercontent.com/Fitzgerald-Porthmouth-Koenigsegg/"
    "Cangjie5_Integration/main/cangjiedict.txt"
)

# Explicit non-Han Unicode block blacklist: (start_cp, end_cp, label) — inclusive.
# NEVER blacklist:
#   U+2E80–U+2EFF (CJK Radicals Supplement)
#   U+2F00–U+2FDF (Kangxi Radicals)
#   U+3005 (々), U+3007 (〇)
#   U+31C0–U+31EF (CJK Strokes)
#   U+3400–U+4DBF (CJK Ext A)
#   U+4E00–U+9FFF (CJK URO)
#   U+F900–U+FAFF (CJK Compatibility Ideographs)
#   U+20000–U+2FFFF (Plane 2 SIP: Ext B–F, I, Compat Supp, future CJKV)
#   U+30000–U+3FFFF (Plane 3 TIP: Ext G, H, J, future Ext K/L/...)
#   U+40000–U+DFFFF (Unassigned future planes)
NON_HAN_BLACKLIST_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x0000, 0x007F, "Basic Latin / Controls"),
    (0x0080, 0x024F, "Latin-1 & Latin Extended"),
    (0x0250, 0x02FF, "IPA & Spacing Modifier Letters"),
    (0x0300, 0x036F, "Combining Diacritical Marks"),
    (0x0370, 0x052F, "Greek, Coptic & Cyrillic"),
    (0x0530, 0x10FF, "Armenian, Hebrew, Arabic, Indic, Southeast Asian, Georgian"),
    (0x1100, 0x11FF, "Hangul Jamo"),
    (0x1200, 0x1FFF, "Ethiopic, Cherokee, Runic, Khmer, Phonetic, Latin/Greek Ext"),
    (0x2000, 0x206F, "General Punctuation"),
    (0x2070, 0x20FF, "Superscripts, Currency & Combining Symbols"),
    (0x2100, 0x214F, "Letterlike Symbols"),
    (0x2150, 0x218F, "Number Forms"),
    (0x2190, 0x21FF, "Arrows"),
    (0x2200, 0x22FF, "Mathematical Operators"),
    (0x2300, 0x23FF, "Miscellaneous Technical"),
    (0x2400, 0x245F, "Control Pictures & OCR"),
    (0x2460, 0x24FF, "Enclosed Alphanumerics"),
    (0x2500, 0x257F, "Box Drawing"),
    (0x2580, 0x259F, "Block Elements"),
    (0x25A0, 0x25FF, "Geometric Shapes"),
    (0x2600, 0x26FF, "Miscellaneous Symbols (incl. Bagua/Yijing)"),
    (0x2700, 0x27BF, "Dingbats"),
    (0x27C0, 0x2BFF, "Misc Math, Arrows & Symbols"),
    (0x2C00, 0x2E7F, "Glagolitic, Coptic, Supplemental Punctuation"),
    # --- KEPT: 0x2E80..0x2EFF CJK Radicals Supplement ---
    # --- KEPT: 0x2F00..0x2FDF Kangxi Radicals ---
    (0x2FE0, 0x2FEF, "Unassigned Gap (2FE0-2FEF)"),
    (0x2FF0, 0x2FFF, "Ideographic Description Characters"),
    (0x3000, 0x3004, "CJK Symbols and Punctuation (pre-々)"),
    # --- KEPT: 0x3005 (々) ---
    (0x3006, 0x3006, "Ideographic Closing Mark (〆)"),
    # --- KEPT: 0x3007 (〇) ---
    (0x3008, 0x303F, "CJK Symbols and Punctuation (post-〇)"),
    (0x3040, 0x309F, "Hiragana"),
    (0x30A0, 0x30FF, "Katakana"),
    (0x3100, 0x312F, "Bopomofo"),
    (0x3130, 0x318F, "Hangul Compatibility Jamo"),
    (0x3190, 0x319F, "Kanbun"),
    (0x31A0, 0x31BF, "Bopomofo Extended"),
    # --- KEPT: 0x31C0..0x31EF CJK Strokes ---
    (0x31F0, 0x31FF, "Katakana Phonetic Extensions"),
    (0x3200, 0x32FF, "Enclosed CJK Letters and Months"),
    (0x3300, 0x33FF, "CJK Compatibility"),
    # --- KEPT: 0x3400..0x4DBF CJK Unified Ideographs Extension A ---
    (0x4DC0, 0x4DFF, "Yijing Hexagram Symbols"),
    # --- KEPT: 0x4E00..0x9FFF CJK Unified Ideographs (URO) ---
    (0xA000, 0xA95F, "Yi, Lisu, Vai, Cyrillic Ext, Bamum, Latin Ext, Rejang"),
    (0xA960, 0xA97F, "Hangul Jamo Extended-A"),
    (0xA980, 0xABFF, "Javanese, Myanmar Ext, Cherokee Supp, Meetei Mayek"),
    (0xAC00, 0xD7AF, "Hangul Syllables"),
    (0xD7B0, 0xD7FF, "Hangul Jamo Extended-B"),
    (0xD800, 0xDFFF, "UTF-16 Surrogates"),
    (0xE000, 0xF8FF, "Private Use Area (BMP)"),
    # --- KEPT: 0xF900..0xFAFF CJK Compatibility Ideographs ---
    (0xFB00, 0xFDFF, "Alphabetic & Arabic Presentation Forms"),
    (0xFE00, 0xFE0F, "Variation Selectors"),
    (0xFE10, 0xFE6F, "Vertical Forms, CJK Compat Forms & Small Forms"),
    (0xFE70, 0xFEFF, "Arabic Presentation Forms-B & BOM"),
    (0xFF00, 0xFFEF, "Halfwidth and Fullwidth Forms"),
    (0xFFF0, 0xFFFF, "Specials"),
    (0x10000, 0x1FFFF, "Plane 1 SMP (Historic, Kana Supp, Emoji, Symbols)"),
    # --- KEPT: 0x20000..0x2FFFF Plane 2 SIP (Ext B–F, I, Compat Supp, future CJKV) ---
    # --- KEPT: 0x30000..0x3FFFF Plane 3 TIP (Ext G, H, J, future Ext K/L/...) ---
    # --- KEPT: 0x40000..0xDFFFF Unassigned Future Planes 4–13 ---
    (0xE0000, 0xEFFFF, "Plane 14 SSP (Tags & Variation Selectors Supplement)"),
    (0xF0000, 0x10FFFF, "Planes 15–16 Supplementary Private Use Areas A & B"),
)

# Invisible format characters that break typing when stuck inside Cangjie codes
INVISIBLE_CODE_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")


def blacklist_reason(cp: int) -> Optional[str]:
    """Return the blacklisted Unicode block label if `cp` is blacklisted, else None."""
    for start, end, label in NON_HAN_BLACKLIST_RANGES:
        if start <= cp <= end:
            return label
        if cp < start:
            break
    return None


def is_blacklisted_codepoint(cp: int) -> bool:
    """Return True iff Unicode codepoint `cp` belongs to a blacklisted non-Han block."""
    return blacklist_reason(cp) is not None


def is_blacklisted_text(text: str) -> bool:
    """Return True if entry text is empty or contains any blacklisted non-Han codepoint."""
    if not text:
        return True
    return any(is_blacklisted_codepoint(ord(ch)) for ch in text)


def classify_kept_codepoint(cp: int) -> str:
    """Classify a kept codepoint for reporting statistics."""
    if 0x4E00 <= cp <= 0x9FFF:
        return "CJK URO (U+4E00-9FFF)"
    if 0x3400 <= cp <= 0x4DBF:
        return "CJK Ext A (U+3400-4DBF)"
    if 0x20000 <= cp <= 0x2A6DF:
        return "CJK Ext B (U+20000-2A6DF)"
    if 0x2A700 <= cp <= 0x2B73F:
        return "CJK Ext C (U+2A700-2B73F)"
    if 0x2B740 <= cp <= 0x2B81F:
        return "CJK Ext D (U+2B740-2B81F)"
    if 0x2B820 <= cp <= 0x2CEAF:
        return "CJK Ext E (U+2B820-2CEAF)"
    if 0x2CEB0 <= cp <= 0x2EBEF:
        return "CJK Ext F (U+2CEB0-2EBEF)"
    if 0x2EBF0 <= cp <= 0x2EE5F:
        return "CJK Ext I (U+2EBF0-2EE5F)"
    if 0x30000 <= cp <= 0x3134F:
        return "CJK Ext G (U+30000-3134F)"
    if 0x31350 <= cp <= 0x323AF:
        return "CJK Ext H (U+31350-323AF)"
    if 0x323B0 <= cp <= 0x3347F:
        return "CJK Ext J (U+323B0-3347F)"
    if 0xF900 <= cp <= 0xFAFF:
        return "CJK Compat (U+F900-FAFF)"
    if 0x2F800 <= cp <= 0x2FA1F:
        return "CJK Compat Supp (U+2F800-2FA1F)"
    if 0x2E80 <= cp <= 0x2EFF:
        return "CJK Radicals Supp (U+2E80-2EFF)"
    if 0x2F00 <= cp <= 0x2FDF:
        return "Kangxi Radicals (U+2F00-2FDF)"
    if 0x31C0 <= cp <= 0x31EF:
        return "CJK Strokes (U+31C0-31EF)"
    if cp == 0x3005:
        return "U+3005 (々)"
    if cp == 0x3007:
        return "U+3007 (〇)"
    return f"Future/Other CJKV (U+{cp:04X})"


@dataclass
class CangjieCleanStats:
    total_before: int = 0
    total_after: int = 0
    removed: int = 0
    invisible_stripped: int = 0
    deduped: int = 0
    kept_by_block: Counter = field(default_factory=Counter)
    removed_by_block: Counter = field(default_factory=Counter)


def _atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def clean_cangjie_lines(
    lines: Iterable[str],
    *,
    has_yaml_header: bool = True,
    deduplicate: bool = False,
) -> tuple[list[str], CangjieCleanStats]:
    """Filter non-Han entries via Unicode block blacklist and sanitize lines."""
    stats = CangjieCleanStats()
    out_lines: list[str] = []
    in_body = not has_yaml_header
    seen_pairs: set[tuple[str, str]] = set()

    for idx, raw_line in enumerate(lines):
        if idx == 0 and raw_line.startswith("\ufeff"):
            raw_line = raw_line[1:]
        line = raw_line.rstrip("\r\n")

        if not in_body:
            out_lines.append(line)
            if line.strip() == "...":
                in_body = True
            continue

        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out_lines.append(line)
            continue

        parts = line.split("\t")
        if len(parts) < 2:
            out_lines.append(line)
            continue

        stats.total_before += 1
        text = parts[0]
        raw_code = parts[1]
        clean_code = INVISIBLE_CODE_CHARS_RE.sub("", raw_code).strip()
        if clean_code != raw_code:
            stats.invisible_stripped += 1

        # Blacklist check on text
        reason: Optional[str] = None
        if not text:
            reason = "Empty text"
        else:
            for ch in text:
                r = blacklist_reason(ord(ch))
                if r is not None:
                    reason = r
                    break

        if reason is not None:
            stats.removed += 1
            stats.removed_by_block[reason] += 1
            continue

        if deduplicate:
            pair = (text, clean_code)
            if pair in seen_pairs:
                stats.deduped += 1
                continue
            seen_pairs.add(pair)

        parts[1] = clean_code
        out_lines.append("\t".join(parts))
        stats.total_after += 1

        if len(text) == 1:
            stats.kept_by_block[classify_kept_codepoint(ord(text))] += 1
        else:
            stats.kept_by_block["Multi-char"] += 1

    return out_lines, stats


def clean_cangjie_file(
    path: Path,
    *,
    dry_run: bool = False,
) -> CangjieCleanStats:
    """Clean local cangjie5.dict.yaml in-place using Unicode block blacklist."""
    raw = path.read_text(encoding="utf-8-sig")
    raw_lines = raw.splitlines()
    out_lines, stats = clean_cangjie_lines(raw_lines, has_yaml_header=True, deduplicate=False)

    new_content = "\n".join(out_lines) + "\n"
    if not dry_run:
        # Rewrite if anything changed (entries removed, U+200B stripped, CRLF/BOM fixed)
        orig_bytes = path.read_bytes()
        new_bytes = new_content.encode("utf-8")
        if orig_bytes != new_bytes:
            _atomic_write_text(path, new_content)
    return stats


def clean_and_write_cangjie_raw(
    raw_text: str,
    dest_path: Path,
    *,
    source_url: str = DEFAULT_UPSTREAM_CANGJIE_URL,
    blob_sha: Optional[str] = None,
    dry_run: bool = False,
) -> CangjieCleanStats:
    """Wrap raw upstream Cangjie5_Integration text in a YAML header, blacklist-clean, and write."""
    raw_lines = raw_text.lstrip("\ufeff").splitlines()

    # Check if upstream already has a Rime YAML header or is raw cangjiedict.txt
    has_header = any(l.strip() == "..." for l in raw_lines[:40])
    body_lines, stats = clean_cangjie_lines(
        raw_lines,
        has_yaml_header=has_header,
        deduplicate=True,
    )

    if not has_header:
        today = datetime.date.today().isoformat()
        sha_note = f" (sha: {blob_sha[:12]})" if blob_sha else ""
        header = [
            "#------------------------------",
            "# 漢字\t倉頡碼",
            "#------------------------------",
            "#",
            f"# Upstream: {source_url}{sha_note}",
            "# Cleaned with Unicode block blacklist (preserves CJKV Ext A–J+, Radicals, Strokes, 々, 〇)",
            "#",
            "",
            "---",
            "name: cangjie5",
            f'version: "{today}"',
            "sort: by_weight",
            "...",
            "",
        ]
        # Strip leading raw comment banner if we already added one
        trimmed = body_lines
        while trimmed and (not trimmed[0].strip() or trimmed[0].lstrip().startswith("#")):
            trimmed = trimmed[1:]
        out_lines = header + trimmed
    else:
        out_lines = body_lines

    if not dry_run:
        _atomic_write_text(dest_path, "\n".join(out_lines) + "\n")
    return stats


def update_cangjie_from_upstream(
    dest_path: Path,
    *,
    url: str = DEFAULT_UPSTREAM_CANGJIE_URL,
    session: Optional[requests.Session] = None,
    blob_sha: Optional[str] = None,
    dry_run: bool = False,
    timeout: int = 60,
) -> CangjieCleanStats:
    """Download upstream Cangjie5_Integration table, wrap YAML header, and blacklist-clean."""
    sess = session or requests.Session()
    resp = sess.get(url, timeout=timeout)
    resp.raise_for_status()
    raw_text = resp.content.decode("utf-8-sig")
    return clean_and_write_cangjie_raw(
        raw_text,
        dest_path,
        source_url=url,
        blob_sha=blob_sha,
        dry_run=dry_run,
    )


def _self_test() -> None:
    """Quick built-in sanity assertions for blacklist & kept ranges."""
    # User explicitly requested to keep:
    for cp in (0x2E80, 0x2EFF, 0x2F00, 0x2FDF, 0x3005, 0x3007, 0x31C0, 0x31EF):
        assert not is_blacklisted_codepoint(cp), f"Should KEEP U+{cp:04X}"
    # CJK Unified/Compat & Unicode 17.0 Ext J & synthetic future Unicode 18+ CJKV:
    for cp in (0x3400, 0x4E00, 0x9FFF, 0xF900, 0x20000, 0x2EE5F, 0x2EE60, 0x323B0, 0x3347F, 0x33480, 0x38000):
        assert not is_blacklisted_codepoint(cp), f"Should KEEP U+{cp:04X}"
    # Known non-Han blacklisted ranges:
    for cp in (0x00A7, 0x02C7, 0x1110, 0x2018, 0x2103, 0x221A, 0x2460, 0x2573, 0x2630, 0x3002, 0x3042, 0x3105, 0xE796, 0xFF08, 0x1F600):
        assert is_blacklisted_codepoint(cp), f"Should BLACKLIST U+{cp:04X}"


if __name__ == "__main__":
    _self_test()
    print("cangjie_cleaner self-test PASSED")
