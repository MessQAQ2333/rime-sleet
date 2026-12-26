#!/usr/bin/env python3
"""Layered zero-pip-dependency Unicode tone annotator for Rime Pinyin dictionaries.

Annotates toneless ASCII pinyin dictionaries (e.g. gaboolic/rime-frost, zhwiki,
moe, touhou, minecraft, custom, GB18030-2022) with standard Unicode tone marks
(āáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜü) matching the convention of Wanxiang dicts
(dicts/{duoyin,cuoyin,shici}.dict.yaml) and rime_sleet.common.yaml's
`tone_strip_algebra`.

Architecture (zero pip dependencies beyond stdlib + pre-installed requests):
    1. Exact constrained phrase lookup (Tier 1: local duoyin + Wanxiang
       pinyin_data/词组 + Wanxiang jichu + Wanxiang domain dicts + local
       shici/cuoyin; Tier 2: mozillazg/phrase-pinyin-data pinyin.txt &
       large_pinyin.txt), keyed by (word, normalized_toneless_pinyin) so
       polyphones with distinct base syllables are strictly preserved.
    2. Maximum-coverage DP sub-phrase segmentation (length 2..8) constrained
       by the input's exact toneless syllables, resolving tone-only polyphones
       inside longer compounds (e.g. 个人爱好, 小学数学老师, 重阳节快乐).
    3. Constrained single-character lookup (Wanxiang zi.dict.yaml ordered by
       corpus frequency -> mozillazg/pinyin-data pinyin.txt -> zdic.txt ->
       kMandarin.txt -> kHanyuPinyin.txt; optional pypinyin fallback if present).
    4. Single-character dictionary expansion mode (for 8105, 41448, GB18030-2022):
       emits all valid modern distinct toned readings for (char, base_syllable)
       so toned schemas (e.g. Dvorak 龍碼) can type every tone of tone-only
       polyphones (好 hǎo/hào, 为 wéi/wèi, 数 shù/shǔ, 分 fēn/fèn, 看 kàn/kān),
       preserving exact original weight on the primary tone and gently decaying
       secondary tones.
    5. Strict round-trip invariant: EVERY emitted reading is verified against
       rime_sleet.common.yaml's `tone_strip_algebra` so stripping tones always
       reproduces the exact normalized original toneless pinyin, with zero
       numeric tones, zero malformed diacritics, and zero j/q/x/y + ü.
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

import requests

LOG = logging.getLogger("tone_annotator")

# ---------------------------------------------------------------------------
# Exact replica of rime_sleet.common.yaml `tone_strip_algebra`
# ---------------------------------------------------------------------------
_XLIT_SRC = "āáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜü"
_XLIT_DST = "aaaaooooeeeeiiiiuuuuvvvvv"
_XLIT_TABLE = str.maketrans(_XLIT_SRC, _XLIT_DST)

_JQXY_U_FIX = str.maketrans("üǖǘǚǜ", "uūúǔù")

# Regex matching ANY Unicode tone diacritic (note: m̀ = m + U+0300 is 2 codepoints!)
TONE_MARK_RE = re.compile(r"(?:[āáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜńňǹḿ]|m\u0300)")
STRICT_TONE_VOWEL_RE = re.compile(r"[āáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜ]")
VALID_TONED_SYLLABLE_RE = re.compile(r"^(?:[a-zāáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜüńňǹḿ]|m\u0300)+$")
JQXY_UMLAUT_RE = re.compile(r"[jqxy][üǖǘǚǜ]")
ASCII_SYLLABLE_RE = re.compile(r"^[a-z]+$")
INPUT_SYLLABLE_RE = re.compile(r"^[a-zü]+$")
ASCII_TOKEN_RE = re.compile(r"^[a-z0-9]+$")
DIGIT_TO_HAN = str.maketrans("0123456789", "〇一二三四五六七八九")

# Legitimate Mandarin neutral-tone-only syllables (for filtering dirty untoned
# multi-char entries in reference tables)
NEUTRAL_OK_SYLLABLES = frozenset({
    "a", "ba", "bo", "de", "er", "ge", "ha", "la", "le", "lo",
    "ma", "me", "men", "na", "ne", "o", "ou", "wa", "ya", "yo",
    "zhe", "zi",
})

# Standard Mandarin base syllables (including rime-frost / Wanxiang / dv_toned forms)
# Used only to distinguish pinyin syllables from verbatim English words like "project"
# or "demarcation" when aligning mixed-script entries.
_NON_PINYIN_HINT_RE = re.compile(r"[^a-z]")

# Authoritative reference files cached under scripts/.cache/tone_refs/
TONE_REF_SOURCES: list[dict[str, str]] = [
    # Wanxiang single-char frequency table (highest authority for char tone priority)
    {
        "name": "wanxiang_zi.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/zi.dict.yaml",
        "kind": "wanxiang_zi",
    },
    # Wanxiang curated disambiguation phrases
    {
        "name": "wanxiang_cizu.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/pinyin_data/%E8%AF%8D%E7%BB%84.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    # Wanxiang core toned base dictionary (~52 MB raw, ~15 MB gzip over wire)
    {
        "name": "wanxiang_jichu.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/jichu.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    # Wanxiang domain toned dicts (boost accuracy on zhwiki/ext/tencent/moe)
    {
        "name": "wanxiang_diming.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/diming.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    {
        "name": "wanxiang_wuzhong.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/wuzhong.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    {
        "name": "wanxiang_huaxue.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/huaxue.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    {
        "name": "wanxiang_yixue.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/yixue.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    {
        "name": "wanxiang_yaopin.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/yaopin.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    {
        "name": "wanxiang_mingren.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/mingren.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    {
        "name": "wanxiang_yiren.dict.yaml",
        "url": "https://raw.githubusercontent.com/amzxyz/rime-wanxiang-data/wanxiang/dicts/yiren.dict.yaml",
        "kind": "wanxiang_phrase_t1",
    },
    # mozillazg phrase-pinyin-data (Tier 2 phrases)
    {
        "name": "mozillazg_phrase_pinyin.txt",
        "url": "https://raw.githubusercontent.com/mozillazg/phrase-pinyin-data/master/pinyin.txt",
        "kind": "mozilla_phrase_t2",
    },
    {
        "name": "mozillazg_large_pinyin.txt",
        "url": "https://raw.githubusercontent.com/mozillazg/phrase-pinyin-data/master/large_pinyin.txt",
        "kind": "mozilla_phrase_t2",
    },
    # mozillazg pinyin-data (single-char coverage: modern standard + rare Ext A–J)
    {
        "name": "mozillazg_char_pinyin.txt",
        "url": "https://raw.githubusercontent.com/mozillazg/pinyin-data/master/pinyin.txt",
        "kind": "mozilla_char_primary",
    },
    {
        "name": "mozillazg_zdic.txt",
        "url": "https://raw.githubusercontent.com/mozillazg/pinyin-data/master/zdic.txt",
        "kind": "mozilla_char_fallback",
    },
    {
        "name": "mozillazg_kMandarin.txt",
        "url": "https://raw.githubusercontent.com/mozillazg/pinyin-data/master/kMandarin.txt",
        "kind": "mozilla_char_fallback",
    },
    {
        "name": "mozillazg_kHanyuPinyin.txt",
        "url": "https://raw.githubusercontent.com/mozillazg/pinyin-data/master/kHanyuPinyin.txt",
        "kind": "mozilla_char_fallback",
    },
]

# Optional pypinyin fallback (not required)
try:
    import pypinyin as _pypinyin  # type: ignore
except ImportError:
    _pypinyin = None

# Optional OpenCC Traditional->Simplified helper for phrase key lookup only
# (NEVER modifies dictionary text; only improves tone lookup for Trad/JP entries
# in custom.dict.yaml and touhou.dict.yaml).
try:
    import opencc as _opencc  # type: ignore
except ImportError:
    _opencc = None


def strip_tones(pinyin: str) -> str:
    """Strip Unicode tones identically to rime_sleet.common.yaml `tone_strip_algebra`."""
    s = pinyin.translate(_XLIT_TABLE)
    if "ń" in s or "ň" in s or "ǹ" in s:
        s = s.replace("ń", "en").replace("ň", "en").replace("ǹ", "en")
    if "ḿ" in s or "m\u0300" in s:
        s = s.replace("m\u0300", "m").replace("ḿ", "m")
    return s


def normalize_base_syllable(syl: str) -> str:
    """Canonicalize a toneless pinyin syllable for matching & round-trip comparison."""
    s = strip_tones(syl.strip().lower())
    if s == "lue":
        return "lve"
    if s == "nue":
        return "nve"
    if len(s) >= 2 and s[0] in "jqxy" and s[1] == "v":
        return s[0] + "u" + s[2:]
    return s


def has_tone_mark(text: str) -> bool:
    """Return True if text contains at least one Unicode tone diacritic."""
    return bool(TONE_MARK_RE.search(text))


def sanitize_toned_syllable(raw: str) -> Optional[str]:
    """Normalize and validate a single toned pinyin syllable from a reference table.

    Returns a clean toned syllable compatible with `tone_strip_algebra` and
    toned Dvorak schemas (never j/q/x/y + ü, never ê/numeric tones, lve/nve
    written as lüē..lüè / nüē..nüè), or None if invalid.
    """
    s = unicodedata.normalize("NFC", raw.strip().lower())
    if not s:
        return None
    # Fix IPA lookalikes occasionally found in Unihan / zdic
    if "\u0261" in s:
        s = s.replace("\u0261", "g")
    if "\u0251" in s:
        s = s.replace("\u0251", "a")

    # Normalize syllabic ń/ň/ǹ (+ g) -> én/ěn/èn (+ g) so both tone_strip_algebra
    # and dv_toned (which uses en1..5 / eng1..5) handle 嗯 cleanly.
    if s in ("ń", "ň", "ǹ"):
        s = {"ń": "én", "ň": "ěn", "ǹ": "èn"}[s]
    elif s in ("ńg", "ňg", "ǹg"):
        s = {"ńg": "éng", "ňg": "ěng", "ǹg": "èng"}[s]

    # Never allow ü/ǖ/ǘ/ǚ/ǜ after j/q/x/y
    if s[0] in "jqxy" and any(c in s for c in "üǖǘǚǜ"):
        s = s[0] + s[1:].translate(_JQXY_U_FIX)

    # Fix luē/lué/luě/luè/lvē.. and nuē/nué/nuě/nuè/nvē.. -> lüē.. / nüē..
    if len(s) == 3 and s[0] in "nl" and s[1] in "uv" and s[2] in "eēéěè":
        s = s[0] + "ü" + s[2]
    elif s in ("lv", "nv"):
        s = s[0] + "ü"

    # Reject non-standard characters (e.g. ê/ế/ề, digits, punctuation)
    if not VALID_TONED_SYLLABLE_RE.match(s):
        return None
    if JQXY_UMLAUT_RE.search(s):
        return None

    # Must have at most 1 tone diacritic (ü itself is not a tone diacritic)
    if len(STRICT_TONE_VOWEL_RE.findall(s)) > 1:
        return None

    # Verify strip_tones yields pure ASCII [a-z]+
    stripped = strip_tones(s)
    if not ASCII_SYLLABLE_RE.match(stripped):
        return None

    return s


def verify_roundtrip(orig_code: str, toned_code: str) -> bool:
    """Strictly verify that stripping tones reproduces original normalized pinyin."""
    if JQXY_UMLAUT_RE.search(toned_code):
        return False

    orig_toks = orig_code.split()
    toned_toks = toned_code.split()
    if len(orig_toks) != len(toned_toks):
        return False

    for orig_t, toned_t in zip(orig_toks, toned_toks):
        if orig_t == toned_t:
            # Unchanged token (e.g. neutral tone, virtual ziang, or verbatim English)
            # Still forbid bare ü after j/q/x/y or uppercase surprises
            continue
        if not VALID_TONED_SYLLABLE_RE.match(toned_t):
            return False
        if len(STRICT_TONE_VOWEL_RE.findall(toned_t)) > 1:
            return False
        stripped = strip_tones(toned_t)
        if not ASCII_SYLLABLE_RE.match(stripped):
            return False
        if normalize_base_syllable(stripped) != normalize_base_syllable(orig_t):
            return False
    return True


def is_han_char(ch: str) -> bool:
    """Return True if ch is a CJK ideograph (including Ext A–J+, Compat, 〇, 々)."""
    cp = ord(ch)
    return (
        0x4E00 <= cp <= 0x9FFF
        or 0x3400 <= cp <= 0x4DBF
        or 0xF900 <= cp <= 0xFAFF
        or 0x20000 <= cp <= 0x3FFFF
        or cp in (0x3005, 0x3007)
    )


def _tokenize_mixed_text(word: str) -> list[tuple[str, str]]:
    """Split text into ('han', ch) and ('ascii', lower_word) tokens, ignoring punct."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(word)
    while i < n:
        ch = word[i]
        if is_han_char(ch):
            tokens.append(("han", ch))
            i += 1
        elif ch.isascii() and ch.isalnum():
            j = i + 1
            while j < n and word[j].isascii() and word[j].isalnum():
                j += 1
            tokens.append(("ascii", word[i:j].lower()))
            i = j
        else:
            i += 1
    return tokens


def _tokenize_han_and_digits(word: str) -> list[tuple[str, str]]:
    """Like _tokenize_mixed_text, but splits ASCII digits into individual Han numerals."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(word)
    while i < n:
        ch = word[i]
        if is_han_char(ch):
            tokens.append(("han", ch))
            i += 1
        elif ch.isascii() and ch.isdigit():
            tokens.append(("han", ch.translate(DIGIT_TO_HAN)))
            i += 1
        elif ch.isascii() and ch.isalpha():
            j = i + 1
            while j < n and word[j].isascii() and word[j].isalpha():
                j += 1
            tokens.append(("ascii", word[i:j].lower()))
            i = j
        else:
            i += 1
    return tokens


def _tokenize_han_and_single_ascii(word: str) -> list[tuple[str, str]]:
    """Split text into ('han', ch) and individual ('ascii', ch.lower()) tokens.

    Handles zhwiki/zhwiktionary entries where ASCII acronyms are spelled out letter by
    letter (e.g. `A-LINE广播电台 -> A L I N E guang bo dian tai`).
    """
    tokens: list[tuple[str, str]] = []
    for ch in word:
        if is_han_char(ch):
            tokens.append(("han", ch))
        elif ch.isascii() and ch.isalnum():
            tokens.append(("ascii", ch.lower()))
    return tokens


@dataclass
class AnnotationStats:
    total_entries: int = 0
    already_toned: int = 0
    exact_phrase_hits: int = 0
    dp_phrase_hits: int = 0
    char_hits: int = 0
    single_char_expanded_from: int = 0
    single_char_emitted: int = 0
    preserved_untoned: int = 0
    no_code_lines: int = 0
    roundtrip_fallbacks: int = 0
    unmatched_samples: list[tuple[str, str]] = field(default_factory=list)


class ToneAnnotator:
    """High-accuracy, constrained Unicode tone annotator backed by cached tables."""

    MAX_PHRASE_LEN = 8

    def __init__(
        self,
        cache_dir: Path,
        local_dicts_dir: Optional[Path] = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.local_dicts_dir = Path(local_dicts_dir) if local_dicts_dir else None

        # Phrase tables: (word, norm_toneless_space_str) -> toned_space_str
        self.tier1_phrases: dict[tuple[str, str], str] = {}
        self.tier2_phrases: dict[tuple[str, str], str] = {}
        # Fast word membership filter for DP sub-phrase search (lengths 2..MAX_PHRASE_LEN)
        self.known_words: set[str] = set()

        # Single-char tables:
        # Wanxiang zi.dict.yaml: (char, norm_base_syl) -> list[(toned_syl, weight)] desc by weight
        self.wx_char: dict[tuple[str, str], list[tuple[str, int]]] = {}
        # mozillazg/pinyin-data pinyin.txt (modern standard): (char, norm_base_syl) -> list[toned_syl]
        self.std_char: dict[tuple[str, str], list[str]] = {}
        # Rare char fallbacks (zdic, kMandarin, kHanyuPinyin): (char, norm_base_syl) -> list[toned_syl]
        self.fallback_char: dict[tuple[str, str], list[str]] = {}

        # Optional Traditional/JP -> Simplified converters for phrase-key lookup only
        self._t2s = None
        self._jp2t = None
        if _opencc is not None:
            try:
                self._t2s = _opencc.OpenCC("t2s")
            except Exception:
                self._t2s = None
            try:
                self._jp2t = _opencc.OpenCC("jp2t")
            except Exception:
                self._jp2t = None

        self._loaded = False

    def ensure_cache(
        self,
        *,
        session: Optional[requests.Session] = None,
        force_refresh: bool = False,
        offline: bool = False,
        timeout: int = 120,
    ) -> list[Path]:
        """Download any missing reference tables into `self.cache_dir`."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        sess = session or requests.Session()
        if "User-Agent" not in sess.headers:
            sess.headers["User-Agent"] = "rime-sleet-updater/1.0"

        paths: list[Path] = []
        for src in TONE_REF_SOURCES:
            dest = self.cache_dir / src["name"]
            paths.append(dest)
            if dest.exists() and dest.stat().st_size > 0 and not force_refresh:
                continue
            if offline:
                LOG.warning("Offline mode: missing reference cache %s", dest.name)
                continue
            LOG.info("Downloading tone reference %s ...", src["name"])
            tmp = dest.with_name(dest.name + ".tmp")
            try:
                with sess.get(src["url"], stream=True, timeout=timeout) as resp:
                    resp.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=1 << 18):
                            if chunk:
                                f.write(chunk)
                os.replace(tmp, dest)
            except Exception as exc:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
                # Core tables are required; extra domain tables are best-effort
                if src["name"] in ("wanxiang_zi.dict.yaml", "mozillazg_char_pinyin.txt"):
                    raise
                LOG.warning("Failed to download optional tone reference %s: %s", src["name"], exc)
        return paths

    def _add_phrase(
        self,
        target: dict[tuple[str, str], str],
        word: str,
        raw_pinyin: str,
    ) -> None:
        if len(word) < 2:
            return
        raw_toks = raw_pinyin.split()
        if len(raw_toks) != len(word):
            return

        cleaned_toks: list[str] = []
        base_toks: list[str] = []
        any_diacritic = False
        for t in raw_toks:
            ct = sanitize_toned_syllable(t)
            if ct is None:
                return
            if has_tone_mark(ct):
                any_diacritic = True
            cleaned_toks.append(ct)
            base_toks.append(normalize_base_syllable(ct))

        # Reject dirty untoned multi-char entries unless every syllable is legitimate neutral tone
        if not any_diacritic and not all(b in NEUTRAL_OK_SYLLABLES for b in base_toks):
            return

        key = (word, " ".join(base_toks))
        if key not in target:
            target[key] = " ".join(cleaned_toks)
            if 2 <= len(word) <= self.MAX_PHRASE_LEN:
                self.known_words.add(word)

    def _load_rime_dict_phrases(
        self,
        path: Path,
        target: dict[tuple[str, str], str],
    ) -> int:
        if not path.exists():
            return 0
        added_before = len(target)
        in_body = False
        has_header = False
        # Peek first 30 lines to detect whether file has a YAML header
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            head = [f.readline() for _ in range(30)]
        has_header = any(l.strip() == "..." for l in head)
        in_body = not has_header

        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not in_body:
                    if line.strip() == "...":
                        in_body = True
                    continue
                if not line or line[0] == "#" or line[0] == "\n":
                    continue
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) < 2:
                    continue
                self._add_phrase(target, parts[0].strip(), parts[1].strip())
        return len(target) - added_before

    def _load_mozilla_phrases(
        self,
        path: Path,
        target: dict[tuple[str, str], str],
    ) -> int:
        if not path.exists():
            return 0
        added_before = len(target)
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not line or line[0] == "#":
                    continue
                idx = line.find(":")
                if idx <= 0:
                    continue
                word = line[:idx].strip()
                py = line[idx + 1:].split("#", 1)[0].strip()
                self._add_phrase(target, word, py)
        return len(target) - added_before

    def _load_wanxiang_zi(self, path: Path) -> int:
        if not path.exists():
            return 0
        count = 0
        in_body = False
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not in_body:
                    if line.strip() == "...":
                        in_body = True
                    continue
                if not line or line[0] == "#" or line[0] == "\n":
                    continue
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) < 2:
                    continue
                ch = parts[0].strip()
                if len(ch) != 1:
                    continue
                toned = sanitize_toned_syllable(parts[1])
                if toned is None:
                    continue
                try:
                    weight = int(parts[2]) if len(parts) >= 3 and parts[2].strip() else 0
                except ValueError:
                    weight = 0
                base = normalize_base_syllable(toned)
                key = (ch, base)
                bucket = self.wx_char.setdefault(key, [])
                # Deduplicate preserving max weight
                found = False
                for i, (t0, w0) in enumerate(bucket):
                    if t0 == toned:
                        if weight > w0:
                            bucket[i] = (t0, weight)
                        found = True
                        break
                if not found:
                    bucket.append((toned, weight))
                    count += 1
        # Sort every bucket descending by corpus weight
        for bucket in self.wx_char.values():
            bucket.sort(key=lambda item: item[1], reverse=True)
        return count

    def _load_mozilla_char_file(
        self,
        path: Path,
        target: dict[tuple[str, str], list[str]],
    ) -> int:
        if not path.exists():
            return 0
        count = 0
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not line or not line.startswith("U+"):
                    continue
                colon = line.find(":")
                if colon <= 2:
                    continue
                try:
                    cp = int(line[2:colon].strip(), 16)
                except ValueError:
                    continue
                ch = chr(cp)
                rest = line[colon + 1:].split("#", 1)[0].strip()
                if not rest:
                    continue
                for raw_tok in rest.split(","):
                    toned = sanitize_toned_syllable(raw_tok)
                    if toned is None:
                        continue
                    base = normalize_base_syllable(toned)
                    bucket = target.setdefault((ch, base), [])
                    if toned not in bucket:
                        bucket.append(toned)
                        count += 1
        return count

    def load(
        self,
        *,
        session: Optional[requests.Session] = None,
        force_refresh: bool = False,
        offline: bool = False,
    ) -> None:
        """Ensure reference files are cached and load them into memory."""
        if self._loaded and not force_refresh:
            return
        self.ensure_cache(session=session, force_refresh=force_refresh, offline=offline)

        self.tier1_phrases.clear()
        self.tier2_phrases.clear()
        self.known_words.clear()
        self.wx_char.clear()
        self.std_char.clear()
        self.fallback_char.clear()

        # 1. Local high-authority toned dicts FIRST (duoyin overrides everything)
        if self.local_dicts_dir:
            n_dy = self._load_rime_dict_phrases(
                self.local_dicts_dir / "duoyin.dict.yaml", self.tier1_phrases
            )
            LOG.info("Loaded local duoyin phrases: %d", n_dy)

        # 2. Cached Wanxiang & mozillazg tables in exact priority order
        for src in TONE_REF_SOURCES:
            p = self.cache_dir / src["name"]
            kind = src["kind"]
            if kind == "wanxiang_zi":
                n = self._load_wanxiang_zi(p)
                LOG.info("Loaded %s: %d (char, toned) readings", src["name"], n)
            elif kind == "wanxiang_phrase_t1":
                n = self._load_rime_dict_phrases(p, self.tier1_phrases)
                LOG.info("Loaded %s: +%d Tier-1 phrases", src["name"], n)
            elif kind == "mozilla_phrase_t2":
                n = self._load_mozilla_phrases(p, self.tier2_phrases)
                LOG.info("Loaded %s: +%d Tier-2 phrases", src["name"], n)
            elif kind == "mozilla_char_primary":
                n = self._load_mozilla_char_file(p, self.std_char)
                LOG.info("Loaded %s: %d standard char readings", src["name"], n)
            elif kind == "mozilla_char_fallback":
                n = self._load_mozilla_char_file(p, self.fallback_char)
                LOG.info("Loaded %s: +%d fallback char readings", src["name"], n)

        # 3. Local shici & cuoyin as supplementary Tier-1 phrases (after Wanxiang core)
        if self.local_dicts_dir:
            n_sc = self._load_rime_dict_phrases(
                self.local_dicts_dir / "shici.dict.yaml", self.tier1_phrases
            )
            n_cy = self._load_rime_dict_phrases(
                self.local_dicts_dir / "cuoyin.dict.yaml", self.tier1_phrases
            )
            LOG.info("Loaded local shici (+%d) & cuoyin (+%d) phrases", n_sc, n_cy)

        LOG.info(
            "ToneAnnotator ready: T1=%d phrases, T2=%d phrases, wx_char=%d, std_char=%d, fb_char=%d",
            len(self.tier1_phrases),
            len(self.tier2_phrases),
            len(self.wx_char),
            len(self.std_char),
            len(self.fallback_char),
        )
        self._loaded = True

    # ------------------------------------------------------------------
    # Single-character lookup
    # ------------------------------------------------------------------
    def lookup_char_primary(self, ch: str, base_syl: str) -> Optional[str]:
        """Return the single best (primary) toned reading for (char, norm_base_syl)."""
        key = (ch, base_syl)
        # Prefer toned reading over low-weight untoned entries when available
        wx = self.wx_char.get(key)
        if wx:
            top_t, top_w = wx[0]
            if has_tone_mark(top_t) or top_w > 1:
                return top_t
        std = self.std_char.get(key)
        if std:
            for t in std:
                if has_tone_mark(t):
                    return t
        fb = self.fallback_char.get(key)
        if fb:
            for t in fb:
                if has_tone_mark(t):
                    return t
        if wx:
            return wx[0][0]
        if std:
            return std[0]
        if fb:
            return fb[0]
        if self._t2s is not None:
            simp = self._t2s.convert(ch)
            if len(simp) == 1 and simp != ch:
                skey = (simp, base_syl)
                wx = self.wx_char.get(skey)
                if wx:
                    return wx[0][0]
                std = self.std_char.get(skey)
                if std:
                    return std[0]
                fb = self.fallback_char.get(skey)
                if fb:
                    return fb[0]
        if _pypinyin is not None:
            try:
                cands = _pypinyin.pinyin(ch, style=_pypinyin.Style.TONE, heteronym=True)[0]
                for c in cands:
                    ct = sanitize_toned_syllable(c)
                    if ct and normalize_base_syllable(ct) == base_syl:
                        return ct
            except Exception:
                pass
        return None

    def lookup_char_all_readings(
        self,
        ch: str,
        base_syl: str,
        orig_weight: int,
    ) -> list[tuple[str, int]]:
        """Return ordered [(toned_syl, weight), ...] for single-char dictionaries.

        Uses Wanxiang zi.dict.yaml (corpus-weighted) + mozillazg pinyin.txt
        (modern standard Mandarin) to emit all valid distinct tone-only polyphone
        readings (e.g. 好 hǎo/hào, 为 wéi/wèi, 数 shù/shǔ, 分 fēn/fèn, 看 kàn/kān).
        Primary reading retains exact `orig_weight`; secondary readings receive
        gently decayed weights proportional to Wanxiang frequencies (or //10 decay).
        """
        key = (ch, base_syl)
        wx = self.wx_char.get(key) or []
        std = self.std_char.get(key) or []

        # Combine Wanxiang (already sorted desc by frequency) + modern standard pinyin.txt
        ordered_tones: list[str] = []
        wx_weights: dict[str, int] = {}
        for t, w in wx:
            if t not in ordered_tones:
                ordered_tones.append(t)
                wx_weights[t] = w
        for t in std:
            if t not in ordered_tones:
                ordered_tones.append(t)

        # Rare character fallback (41448 / GB18030-2022): also check fallback if we
        # have no toned reading yet (e.g. std_char had only a toneless zdic entry).
        if not ordered_tones or not any(has_tone_mark(t) for t in ordered_tones):
            fb = self.fallback_char.get(key) or []
            for t in fb:
                if t not in ordered_tones:
                    ordered_tones.append(t)

        # Drop spurious untoned duplicates (e.g. zdic toneless fallback or weight<=1
        # placeholder) whenever a genuine toned reading exists for (char, base_syl),
        # while preserving real corpus-backed neutral-tone readings (wx_weight > 1).
        if any(has_tone_mark(t) for t in ordered_tones):
            filtered = [
                t for t in ordered_tones
                if has_tone_mark(t) or wx_weights.get(t, 0) > 1
            ]
            if filtered:
                ordered_tones = filtered

        # Traditional->Simplified fallback if still empty
        if not ordered_tones and self._t2s is not None:
            simp = self._t2s.convert(ch)
            if len(simp) == 1 and simp != ch:
                return self.lookup_char_all_readings(simp, base_syl, orig_weight)

        # Optional pypinyin fallback
        if not ordered_tones and _pypinyin is not None:
            try:
                cands = _pypinyin.pinyin(ch, style=_pypinyin.Style.TONE, heteronym=True)[0]
                for c in cands:
                    ct = sanitize_toned_syllable(c)
                    if ct and normalize_base_syllable(ct) == base_syl and ct not in ordered_tones:
                        ordered_tones.append(ct)
            except Exception:
                pass

        if not ordered_tones:
            return []

        primary_tone = ordered_tones[0]
        primary_wx = wx_weights.get(primary_tone, 0)
        results: list[tuple[str, int]] = [(primary_tone, orig_weight)]

        for rank, sec_tone in enumerate(ordered_tones[1:], start=1):
            if orig_weight <= 0:
                sec_w = 0
            else:
                sec_wx = wx_weights.get(sec_tone, 0)
                if primary_wx > 0 and sec_wx > 0:
                    # Scale smoothly by Wanxiang corpus ratio, keeping strictly < orig_weight
                    ratio = min(0.5, sec_wx / primary_wx)
                    sec_w = max(1, min(orig_weight - 1, round(orig_weight * ratio)))
                else:
                    # Gentle decay for standard readings absent from zi.dict.yaml
                    divisor = 10 if rank == 1 else 25 * rank
                    sec_w = max(1, min(orig_weight - 1, orig_weight // divisor))
            results.append((sec_tone, sec_w))

        return results

    # ------------------------------------------------------------------
    # Phrase & span annotation
    # ------------------------------------------------------------------
    def _to_simplified(self, text: str) -> str:
        """Convert Traditional/JP Shinjitai to Simplified for phrase-key lookup only."""
        if self._t2s is None:
            return text
        s = self._t2s.convert(text)
        if self._jp2t is not None:
            jt = self._jp2t.convert(text)
            if jt != text:
                js = self._t2s.convert(jt)
                if len(js) == len(text):
                    return js
        return s

    def _exact_phrase_lookup(self, word: str, norm_syl_str: str) -> Optional[str]:
        res = self.tier1_phrases.get((word, norm_syl_str))
        if res is not None:
            return res
        res = self.tier2_phrases.get((word, norm_syl_str))
        if res is not None:
            return res
        if self._t2s is not None:
            simp = self._t2s.convert(word)
            if simp != word and len(simp) == len(word):
                res = self.tier1_phrases.get((simp, norm_syl_str))
                if res is not None:
                    return res
                res = self.tier2_phrases.get((simp, norm_syl_str))
                if res is not None:
                    return res
            jsimp = self._to_simplified(word)
            if jsimp != word and jsimp != simp and len(jsimp) == len(word):
                res = self.tier1_phrases.get((jsimp, norm_syl_str))
                if res is not None:
                    return res
                res = self.tier2_phrases.get((jsimp, norm_syl_str))
                if res is not None:
                    return res
        return None

    def _annotate_han_span(
        self,
        chars: str,
        orig_syls: list[str],
    ) -> tuple[list[str], str]:
        """Annotate an aligned Han span (len(chars) == len(orig_syls)).

        Returns (toned_syllables, method) where method is one of:
        'exact', 'dp', 'char', 'none'.
        """
        n = len(chars)
        norm_syls = [normalize_base_syllable(s) for s in orig_syls]

        if n == 1:
            toned = self.lookup_char_primary(chars, norm_syls[0])
            if toned is not None:
                return [toned], "char"
            return [orig_syls[0]], "none"

        # Layer 1: Exact full-phrase lookup
        full_norm = " ".join(norm_syls)
        exact = self._exact_phrase_lookup(chars, full_norm)
        if exact is not None:
            return exact.split(" "), "exact"

        # Layer 2: Maximum-coverage DP over sub-phrases (length 2..MAX_PHRASE_LEN)
        # Try simplified mirror for DP matching if word contains Traditional/JP kanji
        dp_word = chars
        if self._t2s is not None:
            simp = self._to_simplified(chars)
            if len(simp) == n and simp != chars:
                dp_word = simp

        t1 = self.tier1_phrases
        t2 = self.tier2_phrases
        kw = self.known_words
        max_len = min(self.MAX_PHRASE_LEN, n)

        # dp_score[i] = best score covering prefix [0:i]
        # dp_prev[i]  = (prev_idx, matched_toned_str_or_None)
        dp_score = [-1] * (n + 1)
        dp_prev: list[tuple[int, Optional[str]]] = [(0, None)] * (n + 1)
        dp_score[0] = 0

        for i in range(n):
            base_sc = dp_score[i]
            # Single-char step (score +0)
            if base_sc > dp_score[i + 1]:
                dp_score[i + 1] = base_sc
                dp_prev[i + 1] = (i, None)

            # Multi-char phrase spans [i:i+L]
            limit = min(max_len, n - i)
            for L in range(2, limit + 1):
                j = i + L
                sub_w = chars[i:j]
                sub_s: Optional[str] = None
                matched: Optional[str] = None
                tier_bonus = 0

                if sub_w in kw:
                    sub_s = " ".join(norm_syls[i:j])
                    m1 = t1.get((sub_w, sub_s))
                    if m1 is not None:
                        matched = m1
                        tier_bonus = 5
                    else:
                        m2 = t2.get((sub_w, sub_s))
                        if m2 is not None:
                            matched = m2

                if matched is None and dp_word is not chars:
                    sub_w_s = dp_word[i:j]
                    if sub_w_s in kw:
                        if sub_s is None:
                            sub_s = " ".join(norm_syls[i:j])
                        m1 = t1.get((sub_w_s, sub_s))
                        if m1 is not None:
                            matched = m1
                            tier_bonus = 5
                        else:
                            m2 = t2.get((sub_w_s, sub_s))
                            if m2 is not None:
                                matched = m2

                if matched is not None:
                    # Prefer covering maximum chars with fewest segments, Tier 1 > Tier 2
                    cand_sc = base_sc + L * 100 - 15 + tier_bonus
                    if cand_sc > dp_score[j]:
                        dp_score[j] = cand_sc
                        dp_prev[j] = (i, matched)

        # Reconstruct DP path
        out = list(orig_syls)
        used_dp_phrase = False
        used_char = False
        idx = n
        while idx > 0:
            prev_i, matched = dp_prev[idx]
            if matched is not None:
                out[prev_i:idx] = matched.split(" ")
                used_dp_phrase = True
            else:
                toned = self.lookup_char_primary(chars[prev_i], norm_syls[prev_i])
                if toned is not None:
                    out[prev_i] = toned
                    used_char = True
            idx = prev_i

        if used_dp_phrase:
            return out, "dp"
        if used_char:
            return out, "char"
        return out, "none"

    def annotate_entry(self, word: str, code: str) -> tuple[str, str]:
        """Annotate a dictionary entry `(word, toneless_code)`.

        Returns `(annotated_code, method)` with strict round-trip verification.
        """
        syls = code.split()
        if not syls:
            return code, "none"

        # Fast path 1: pure Han chars aligned 1:1 with code syllables
        han_chars = "".join(ch for ch in word if is_han_char(ch))
        if len(han_chars) == len(syls) and all(INPUT_SYLLABLE_RE.match(s) for s in syls):
            toned_list, method = self._annotate_han_span(han_chars, syls)
            candidate = " ".join(toned_list)
            if verify_roundtrip(code, candidate):
                return candidate, method
            return code, "roundtrip_fallback"

        # Fast path 2: mixed Han + ASCII tokens (e.g. 东方Project, 暗符「Demarcation」, B站)
        mixed = _tokenize_mixed_text(word)
        if len(mixed) != len(syls):
            # Try expanding digits into Han numerals (e.g. 3D打印 -> 三 d 打 印)
            mixed_dig = _tokenize_han_and_digits(word)
            if len(mixed_dig) == len(syls):
                mixed = mixed_dig
        if len(mixed) != len(syls):
            # Try letter-by-letter ASCII tokens (e.g. A-LINE广播电台 -> A L I N E guang bo dian tai)
            mixed_single = _tokenize_han_and_single_ascii(word)
            if len(mixed_single) == len(syls):
                mixed = mixed_single

        if len(mixed) == len(syls):
            out = list(syls)
            methods_used: set[str] = set()
            i = 0
            n = len(mixed)
            while i < n:
                kind, val = mixed[i]
                if kind == "ascii":
                    # Keep verbatim English/alphanumeric token unchanged
                    i += 1
                    continue
                # Collect contiguous Han span
                j = i
                span_chars: list[str] = []
                span_syls: list[str] = []
                while j < n and mixed[j][0] == "han" and INPUT_SYLLABLE_RE.match(syls[j]):
                    span_chars.append(mixed[j][1])
                    span_syls.append(syls[j])
                    j += 1
                if span_chars:
                    toned_span, m = self._annotate_han_span("".join(span_chars), span_syls)
                    out[i:j] = toned_span
                    if m != "none":
                        methods_used.add(m)
                i = max(j, i + 1)

            candidate = " ".join(out)
            if candidate != code and verify_roundtrip(code, candidate):
                if "exact" in methods_used:
                    return candidate, "exact"
                if "dp" in methods_used:
                    return candidate, "dp"
                if "char" in methods_used:
                    return candidate, "char"
            elif candidate != code:
                return code, "roundtrip_fallback"

        return code, "none"

    # ------------------------------------------------------------------
    # Dictionary file processor
    # ------------------------------------------------------------------
    def annotate_dict_lines(
        self,
        lines: Iterable[str],
        *,
        single_char_mode: bool = False,
        force_reannotate: bool = False,
    ) -> tuple[list[str], AnnotationStats]:
        """Annotate all body lines of a Rime `.dict.yaml` file preserving headers/comments."""
        stats = AnnotationStats()
        out_lines: list[str] = []
        in_body = False
        seen_single_pairs: set[tuple[str, str]] = set()
        # Sibling tone map for paired CN/JP or alias entries (e.g. touhou.dict.yaml):
        # norm_untoned_code -> toned_code (or None if ambiguous across siblings)
        sibling_map: dict[str, Optional[str]] = {}
        pending_unmatched: list[tuple[int, list[str], str]] = []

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
            if len(parts) < 2 or not parts[1].strip():
                stats.no_code_lines += 1
                out_lines.append(line)
                continue

            word = parts[0]
            code = parts[1].strip()
            stats.total_entries += 1

            # Handle already-toned lines
            if has_tone_mark(code):
                if not force_reannotate:
                    stats.already_toned += 1
                    if single_char_mode and len(word) == 1:
                        pair = (word, code)
                        if pair in seen_single_pairs:
                            continue
                        seen_single_pairs.add(pair)
                        stats.single_char_emitted += 1
                    out_lines.append(line)
                    continue
                # Force mode: strip existing tones and re-annotate cleanly
                code = strip_tones(code)

            # Skip non-code columns (e.g. broken line where col2 is pure digits like "100")
            if code.isdigit():
                stats.preserved_untoned += 1
                out_lines.append(line)
                continue

            # Single-character dictionary expansion mode (8105, 41448, GB18030-2022)
            if single_char_mode and len(word) == 1 and INPUT_SYLLABLE_RE.match(code):
                base_syl = normalize_base_syllable(code)
                try:
                    orig_weight = int(parts[2].strip()) if len(parts) >= 3 and parts[2].strip() else 0
                    has_weight_col = len(parts) >= 3 and parts[2].strip() != ""
                except ValueError:
                    orig_weight = 0
                    has_weight_col = False

                readings = self.lookup_char_all_readings(word, base_syl, orig_weight)
                # Filter through strict round-trip check
                valid_readings = [
                    (t, w) for (t, w) in readings if verify_roundtrip(code, t)
                ]
                if valid_readings:
                    stats.single_char_expanded_from += 1
                    stats.char_hits += 1
                    for toned_syl, w in valid_readings:
                        pair = (word, toned_syl)
                        if pair in seen_single_pairs:
                            continue
                        seen_single_pairs.add(pair)
                        new_parts = list(parts)
                        new_parts[1] = toned_syl
                        if has_weight_col:
                            new_parts[2] = str(w)
                        out_lines.append("\t".join(new_parts))
                        stats.single_char_emitted += 1
                    continue
                else:
                    # e.g. virtual reading "ziang" or archaic "eh"
                    pair = (word, code)
                    if pair in seen_single_pairs:
                        continue
                    seen_single_pairs.add(pair)
                    stats.preserved_untoned += 1
                    stats.single_char_emitted += 1
                    if len(stats.unmatched_samples) < 15:
                        stats.unmatched_samples.append((word, code))
                    out_lines.append(line)
                    continue

            # Phrase / general mode
            annotated, method = self.annotate_entry(word, code)
            if method == "exact":
                stats.exact_phrase_hits += 1
            elif method == "dp":
                stats.dp_phrase_hits += 1
            elif method == "char":
                stats.char_hits += 1
            elif method == "roundtrip_fallback":
                stats.roundtrip_fallbacks += 1
                stats.preserved_untoned += 1
                if len(stats.unmatched_samples) < 15:
                    stats.unmatched_samples.append((word, code))
            else:
                stats.preserved_untoned += 1
                if not single_char_mode and " " in code:
                    pending_unmatched.append((len(out_lines), list(parts), code))
                if len(stats.unmatched_samples) < 15:
                    stats.unmatched_samples.append((word, code))

            # Record unambiguous multi-syllable toned readings for sibling propagation
            if not single_char_mode and method in ("exact", "dp", "char") and " " in code and has_tone_mark(annotated):
                norm_key = " ".join(normalize_base_syllable(t) for t in code.split())
                prev_val = sibling_map.get(norm_key, "")
                if prev_val == "":
                    sibling_map[norm_key] = annotated
                elif prev_val is not None and prev_val != annotated:
                    sibling_map[norm_key] = None

            new_parts = list(parts)
            new_parts[1] = annotated
            out_lines.append("\t".join(new_parts))

        # Second pass: resolve unmatched multi-syllable sibling entries (e.g. JP titles
        # or aliases in touhou.dict.yaml that share exact Chinese pinyin with a CN sibling)
        if pending_unmatched and sibling_map:
            for out_idx, p_parts, orig_code in pending_unmatched:
                norm_key = " ".join(normalize_base_syllable(t) for t in orig_code.split())
                sib = sibling_map.get(norm_key)
                if sib and verify_roundtrip(orig_code, sib):
                    p_parts[1] = sib
                    out_lines[out_idx] = "\t".join(p_parts)
                    stats.preserved_untoned -= 1
                    stats.exact_phrase_hits += 1

        return out_lines, stats

    def annotate_dict_file(
        self,
        path: Path,
        *,
        single_char_mode: bool = False,
        force_reannotate: bool = False,
        dry_run: bool = False,
    ) -> tuple[AnnotationStats, bool]:
        """Annotate a `.dict.yaml` file in place (atomic write). Returns (stats, changed)."""
        raw_bytes = path.read_bytes()
        raw_text = raw_bytes.decode("utf-8-sig")
        out_lines, stats = self.annotate_dict_lines(
            raw_text.splitlines(),
            single_char_mode=single_char_mode,
            force_reannotate=force_reannotate,
        )
        new_text = "\n".join(out_lines) + "\n"
        new_bytes = new_text.encode("utf-8")
        changed = new_bytes != raw_bytes

        if changed and not dry_run:
            tmp = path.with_name(path.name + ".tmp")
            try:
                with open(tmp, "wb") as f:
                    f.write(new_bytes)
                os.replace(tmp, path)
            except Exception:
                if tmp.exists():
                    tmp.unlink(missing_ok=True)
                raise
        return stats, changed
