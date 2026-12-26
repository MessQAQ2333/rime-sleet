#!/usr/bin/env python3
"""Clean non-pronunciation-error entries from `dicts/cuoyin.dict.yaml`.

Upstream `amzxyz/rime-wanxiang-data` (`dicts/cuoyin.dict.yaml`) is a mixed
"错音错字对照表" that includes three distinct kinds of comments in column 4:
  1. True pronunciation-error entries (`pinyin_only` / `inline_pinyin`):
     comment explicitly shows the correct Hanyu Pinyin reading, either bare
     (e.g. `qiǎ kòu`, `cēng`, `jǐ yǔ`, `nā mó ē mí tuó fó`) or inline /
     parenthesized beside Hanzi (e.g. `毛坯(pī)房`, `弃如敝屣(xǐ)`, `甭价(jie)`,
     `凑合(he)`, `(jīng)非金`, `(癣)xuǎn`, `血脉贲(bēn)张 | 血脉偾(fèn)张`).
     -> KEPT.
  2. Non-pronunciation category / source / media / pun tags (`category_tag`):
     comment is merely a label such as `有声`, `小说`, `乐队`, `网络语`,
     `歌曲名`, `书名`, `节目`, etc. rather than a pronunciation reading.
     -> REMOVED.
  3. Pure character-typo corrections without pronunciation (`typo_only`):
     comment only replaces a homophone/wrong character with Hanzi and shows no
     Pinyin reading (e.g. `佛教(圣)地`, `(巨)惠`, `林林总总`).
     -> REMOVED by default (configurable via `--keep-typo-corrections` /
     `keep_typo_corrections=True`).

Generalizes to future upstream updates without hardcoding entry word lists:
entries are kept iff their comment contains a genuine Hanyu Pinyin reading
(valid Pinyin syllable inventory + tone mark/digit or parenthesized neutral-
tone lowercase Pinyin), while rejecting non-Pinyin ASCII acronyms (`ACG`,
`RPG`, `AI`, `UP主`, `TV`), category tags, and pure-Hanzi non-pronunciation
comments.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
CLEANED_HEADER_COMMENT = (
    "# Cleaned: non-pronunciation entries removed via scripts/cuoyin_cleaner.py"
)

# Complete inventory of valid Mandarin Hanyu Pinyin base syllables (v represents ü).
VALID_PINYIN_SYLLABLES: frozenset[str] = frozenset({
    "a", "ai", "an", "ang", "ao",
    "ba", "bai", "ban", "bang", "bao", "bei", "ben", "beng", "bi", "bian", "biang", "biao", "bie", "bin", "bing", "bo", "bu",
    "ca", "cai", "can", "cang", "cao", "ce", "cen", "ceng", "cha", "chai", "chan", "chang", "chao", "che", "chen", "cheng", "chi", "chong", "chou", "chu", "chua", "chuai", "chuan", "chuang", "chui", "chun", "chuo", "ci", "cong", "cou", "cu", "cuan", "cui", "cun", "cuo",
    "da", "dai", "dan", "dang", "dao", "de", "dei", "den", "deng", "di", "dia", "dian", "diao", "die", "ding", "diu", "dong", "dou", "du", "duan", "dui", "dun", "duo",
    "e", "ei", "en", "eng", "er",
    "fa", "fan", "fang", "fei", "fen", "feng", "fiao", "fo", "fou", "fu",
    "ga", "gai", "gan", "gang", "gao", "ge", "gei", "gen", "geng", "gong", "gou", "gu", "gua", "guai", "guan", "guang", "gui", "gun", "guo",
    "ha", "hai", "han", "hang", "hao", "he", "hei", "hen", "heng", "hm", "hng", "hong", "hou", "hu", "hua", "huai", "huan", "huang", "hui", "hun", "huo",
    "ji", "jia", "jian", "jiang", "jiao", "jie", "jin", "jing", "jiong", "jiu", "ju", "juan", "jue", "jun",
    "ka", "kai", "kan", "kang", "kao", "ke", "kei", "ken", "keng", "kong", "kou", "ku", "kua", "kuai", "kuan", "kuang", "kui", "kun", "kuo",
    "la", "lai", "lan", "lang", "lao", "le", "lei", "leng", "li", "lia", "lian", "liang", "liao", "lie", "lin", "ling", "liu", "lo", "long", "lou", "lu", "lv", "luan", "lve", "lun", "luo",
    "m", "ma", "mai", "man", "mang", "mao", "me", "mei", "men", "meng", "mi", "mian", "miao", "mie", "min", "ming", "miu", "mo", "mou", "mu",
    "n", "na", "nai", "nan", "nang", "nao", "ne", "nei", "nen", "neng", "ng", "ni", "nian", "niang", "niao", "nie", "nin", "ning", "niu", "nong", "nou", "nu", "nv", "nuan", "nve", "nuo",
    "o", "ou",
    "pa", "pai", "pan", "pang", "pao", "pei", "pen", "peng", "pi", "pian", "piao", "pie", "pin", "ping", "po", "pou", "pu",
    "qi", "qia", "qian", "qiang", "qiao", "qie", "qin", "qing", "qiong", "qiu", "qu", "quan", "que", "qun",
    "ran", "rang", "rao", "re", "ren", "reng", "ri", "rong", "rou", "ru", "rua", "ruan", "rui", "run", "ruo",
    "sa", "sai", "san", "sang", "sao", "se", "sen", "seng", "sha", "shai", "shan", "shang", "shao", "she", "shei", "shen", "sheng", "shi", "shou", "shu", "shua", "shuai", "shuan", "shuang", "shui", "shun", "shuo", "si", "song", "sou", "su", "suan", "sui", "sun", "suo",
    "ta", "tai", "tan", "tang", "tao", "te", "tei", "teng", "ti", "tian", "tiao", "tie", "ting", "tong", "tou", "tu", "tuan", "tui", "tun", "tuo",
    "wa", "wai", "wan", "wang", "wei", "wen", "weng", "wo", "wu",
    "xi", "xia", "xian", "xiang", "xiao", "xie", "xin", "xing", "xiong", "xiu", "xu", "xuan", "xue", "xun",
    "ya", "yan", "yang", "yao", "ye", "yi", "yin", "ying", "yo", "yong", "you", "yu", "yuan", "yue", "yun",
    "za", "zai", "zan", "zang", "zao", "ze", "zei", "zen", "zeng", "zha", "zhai", "zhan", "zhang", "zhao", "zhe", "zhei", "zhen", "zheng", "zhi", "zhong", "zhou", "zhu", "zhua", "zhuai", "zhuan", "zhuang", "zhui", "zhun", "zhuo", "zi", "zong", "zou", "zu", "zuan", "zui", "zun", "zuo",
})

# Known non-pronunciation category / source / media / slang tags (Simplified + Traditional).
# Used for explicit categorization in reports and as a guard against tag+tag comments;
# removal does NOT depend solely on this set (comments without valid Pinyin are rejected too).
NON_PRONUNCIATION_TAG_COMMENTS: frozenset[str] = frozenset({
    "有声", "有聲", "有声书", "有聲書", "播客", "电台", "電台",
    "小说", "小說", "网文", "網文", "轻小说", "輕小說", "书名", "書名", "作品",
    "乐队", "樂隊", "组合", "組合", "歌手", "专辑", "專輯", "歌曲", "歌曲名", "歌名", "曲名", "歌词", "歌詞",
    "网络语", "網路語", "網絡語", "网络用语", "網路用語", "網絡用語", "网语", "網語",
    "梗", "热梗", "熱梗", "谐音梗", "諧音梗", "流行语", "流行語", "俗语", "俗語", "俚语", "俚語", "方言",
    "节目", "節目", "综艺", "綜藝", "电影", "電影", "电视剧", "電視劇", "剧名", "劇名", "片名",
    "动漫", "動漫", "动画", "動畫", "漫画", "漫畫", "番剧", "番劇", "二次元",
    "游戏", "遊戲", "手游", "手遊", "端游", "端遊", "战队", "戰隊", "主播", "演员", "演員", "角色名",
    "成语", "成語", "诗词", "詩詞", "典故",
    "品牌", "商标", "商標", "公司", "产品", "產品", "商品",
    "地名", "人名", "网名", "網名", "昵称", "暱稱", "组织", "組織", "机构", "機構", "简称", "簡稱", "专名", "專名",
    "错别字", "錯別字", "错字", "錯字", "通假字", "异体字", "異體字", "繁体", "繁體", "简体", "簡體", "旧称", "舊稱", "自造词", "自造詞",
})

# Precomposed toned Pinyin characters -> untoned base letter (v for ü).
TONE_DIACRITIC_MAP: dict[str, str] = {
    "ā": "a", "á": "a", "ǎ": "a", "à": "a",
    "Ā": "a", "Á": "a", "Ǎ": "a", "À": "a",
    "ē": "e", "é": "e", "ě": "e", "è": "e",
    "Ē": "e", "É": "e", "Ě": "e", "È": "e",
    "ī": "i", "í": "i", "ǐ": "i", "ì": "i",
    "Ī": "i", "Í": "i", "Ǐ": "i", "Ì": "i",
    "ō": "o", "ó": "o", "ǒ": "o", "ò": "o",
    "Ō": "o", "Ó": "o", "Ǒ": "o", "Ò": "o",
    "ū": "u", "ú": "u", "ǔ": "u", "ù": "u",
    "Ū": "u", "Ú": "u", "Ǔ": "u", "Ù": "u",
    "ǖ": "v", "ǘ": "v", "ǚ": "v", "ǜ": "v",
    "Ǖ": "v", "Ǘ": "v", "Ǚ": "v", "Ǜ": "v",
    "ń": "n", "ň": "n", "ǹ": "n",
    "Ń": "n", "Ň": "n", "Ǹ": "n",
    "ḿ": "m", "Ḿ": "m",
    "ê": "e", "ế": "e", "ề": "e", "ê̄": "e", "ê̌": "e",
}
_TONE_TRANSLATE = str.maketrans({k: v for k, v in TONE_DIACRITIC_MAP.items() if len(k) == 1})

COMBINING_TONE_MARKS = frozenset({"\u0304", "\u0301", "\u030c", "\u0300"})
TONED_CHARS_SET = frozenset(k for k in TONE_DIACRITIC_MAP if len(k) == 1 and k != "ê")

HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
PINYIN_TOKEN_RE = re.compile(
    r"[A-Za-zāáǎàĀÁǍÀēéěèĒÉĚÈīíǐìĪÍǏÌōóǒòŌÓǑÒūúǔùŪÚǓÙǖǘǚǜǕǗǙǛüÜńňǹŃŇǸḿḾê\u0300\u0301\u0304\u030c]+[1-5]?"
)
PAREN_GROUP_RE = re.compile(r"[(\[（【]([^()\[\]（）【】]+)[)\]）】]")
BRACKET_STRIP_RE = re.compile(r"^[(\[（【〔\s]+|[)\]）】〕\s]+$")
TOKEN_SEP_RE = re.compile(r"[\s'’/／,，;；·•\-—]+")


@dataclass(frozen=True)
class CuoyinClassification:
    keep: bool
    category: str
    reason: str


@dataclass(frozen=True)
class CuoyinRemovedEntry:
    line_no: int
    text: str
    code: str
    weight: str
    comment: str
    category: str
    reason: str


@dataclass
class CuoyinCleanStats:
    total_before: int = 0
    total_after: int = 0
    removed: int = 0
    kept_by_category: Counter = field(default_factory=Counter)
    removed_by_category: Counter = field(default_factory=Counter)
    removed_entries: list[CuoyinRemovedEntry] = field(default_factory=list)
    kept_samples: list[tuple[str, str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "total_before": self.total_before,
            "total_after": self.total_after,
            "removed": self.removed,
            "kept_by_category": dict(self.kept_by_category),
            "removed_by_category": dict(self.removed_by_category),
            "removed_entries": [
                {
                    "line": e.line_no,
                    "text": e.text,
                    "code": e.code,
                    "comment": e.comment,
                    "category": e.category,
                    "reason": e.reason,
                }
                for e in self.removed_entries
            ],
        }


def _check_pinyin_syllable(raw_token: str) -> tuple[bool, bool]:
    """Validate whether `raw_token` is a single Mandarin Hanyu Pinyin syllable.

    Returns `(is_valid_pinyin, has_tone_indicator)`.
    Rejects uppercase ASCII acronyms without tone diacritics (e.g. `AI`, `ACG`, `RPG`).
    """
    tok = unicodedata.normalize("NFC", raw_token.strip())
    if not tok:
        return False, False

    has_diacritic = any((ch in TONED_CHARS_SET or ch in COMBINING_TONE_MARKS) for ch in tok)
    has_tone_digit = len(tok) >= 2 and tok[-1] in "12345" and tok[-2].isalpha()
    has_tone = has_diacritic or has_tone_digit

    # Guard against English/acronym tags like AI, AM, AN, TV, RPG, ACG, UP, BGM.
    if not has_diacritic and tok != tok.lower():
        return False, False

    body = tok[:-1] if has_tone_digit else tok
    # Strip combining tone marks (e.g. m̀ -> m) and translate precomposed tone chars.
    stripped_chars = [ch for ch in body if ch not in COMBINING_TONE_MARKS]
    base = "".join(stripped_chars).translate(_TONE_TRANSLATE).lower()
    base = base.replace("ü", "v")
    if base.startswith(("jv", "qv", "xv", "yv")):
        base = base[0] + "u" + base[2:]

    if base in VALID_PINYIN_SYLLABLES:
        return True, has_tone
    return False, False


def _segment_has_valid_pinyin(segment: str) -> Optional[str]:
    """Check one pipe-delimited comment segment for a valid Pinyin pronunciation.

    Returns `"pinyin_only"` or `"inline_pinyin"` if valid, else `None`.
    """
    seg = unicodedata.normalize("NFC", segment).strip()
    if not seg:
        return None

    has_han = bool(HAN_RE.search(seg))

    if not has_han:
        # Pure Latin/diacritic comment: every non-empty token must be a valid Pinyin syllable.
        cleaned = BRACKET_STRIP_RE.sub("", seg)
        # Strip any inner punctuation delimiters cleanly.
        raw_tokens = [t for t in TOKEN_SEP_RE.split(cleaned) if t]
        if not raw_tokens:
            return None
        results = [_check_pinyin_syllable(t) for t in raw_tokens]
        if not all(ok for ok, _ in results):
            return None
        any_toned = any(toned for _, toned in results)
        # Require at least one tone indicator, OR multi-syllable lowercase Pinyin phrase.
        if any_toned or len(raw_tokens) >= 2:
            return "pinyin_only"
        return None

    # Mixed Hanzi + annotation: check parenthesized/bracketed Pinyin first.
    outside_text = PAREN_GROUP_RE.sub("", seg).strip()
    outside_is_tag = outside_text in NON_PRONUNCIATION_TAG_COMMENTS

    for m in PAREN_GROUP_RE.finditer(seg):
        inner = m.group(1).strip()
        if not inner or HAN_RE.search(inner):
            continue
        inner_tokens = [t for t in TOKEN_SEP_RE.split(inner) if t]
        if not inner_tokens:
            continue
        results = [_check_pinyin_syllable(t) for t in inner_tokens]
        if all(ok for ok, _ in results):
            any_toned = any(toned for _, toned in results)
            # If the surrounding Hanzi is purely a known category tag (e.g. "网络语(he)"),
            # require an explicit tone mark so English tags aren't mistaken for neutral tone.
            if any_toned or not outside_is_tag:
                return "inline_pinyin"

    # Also support inline/adjacent toned Pinyin outside parentheses, e.g. `(癣)xuǎn`, `毛坯 pī 房`.
    latin_tokens = PINYIN_TOKEN_RE.findall(seg)
    if latin_tokens:
        for tok in latin_tokens:
            ok, toned = _check_pinyin_syllable(tok)
            if ok and toned:
                return "inline_pinyin"

    return None


def _is_hanzi_typo_correction(comment: str, text: str) -> bool:
    """Detect Hanzi-only character/word typo corrections (no Pinyin reading).

    Examples: `佛教胜地 -> 佛教(圣)地`, `钜惠 -> (巨)惠`, `零零总总 -> 林林总总`.
    """
    if not HAN_RE.search(comment):
        return False
    # Parenthesized Hanzi replacement inside/beside Hanzi: e.g. `佛教(圣)地`, `(巨)惠`
    for m in PAREN_GROUP_RE.finditer(comment):
        inner = m.group(1).strip()
        if inner and HAN_RE.search(inner) and inner not in NON_PRONUNCIATION_TAG_COMMENTS:
            return True
    # Full-phrase Hanzi replacement of same length sharing >= 1 char with entry text: e.g. `零零总总 -> 林林总总`
    if text:
        t_han = HAN_RE.findall(text)
        c_han = HAN_RE.findall(comment)
        if (
            len(t_han) >= 2
            and len(c_han) == len(t_han)
            and c_han != t_han
            and bool(set(t_han) & set(c_han))
        ):
            return True
    return False


def classify_cuoyin_comment(
    comment: str,
    text: str = "",
    *,
    keep_typo_corrections: bool = False,
) -> CuoyinClassification:
    """Classify a `dicts/cuoyin.dict.yaml` column-4 comment."""
    norm = unicodedata.normalize("NFC", comment or "").strip()
    if not norm:
        return CuoyinClassification(False, "empty", "empty comment")

    stripped_tag = BRACKET_STRIP_RE.sub("", norm)
    if stripped_tag in NON_PRONUNCIATION_TAG_COMMENTS:
        return CuoyinClassification(
            False, "category_tag", f"non-pronunciation tag ({stripped_tag})"
        )

    # Support pipe-delimited dual annotations (e.g. `血脉贲(bēn)张 | 血脉偾(fèn)张`).
    segments = [s.strip() for s in re.split(r"[|｜]", norm) if s.strip()]
    seg_kinds = [_segment_has_valid_pinyin(s) for s in segments]
    if segments and all(k is not None for k in seg_kinds):
        kind = "pinyin_only" if all(k == "pinyin_only" for k in seg_kinds) else "inline_pinyin"
        reason = (
            "pure Pinyin pronunciation reading"
            if kind == "pinyin_only"
            else "inline/parenthesized Pinyin pronunciation"
        )
        return CuoyinClassification(True, kind, reason)

    if _is_hanzi_typo_correction(norm, text):
        if keep_typo_corrections:
            return CuoyinClassification(
                True, "typo_only", "Hanzi-only typo correction (kept via option)"
            )
        return CuoyinClassification(
            False,
            "typo_only",
            "Hanzi-only character/word correction without pronunciation reading",
        )

    return CuoyinClassification(
        False,
        "no_pronunciation",
        f"no valid Pinyin pronunciation reading ({norm})",
    )


def is_true_cuoyin_comment(
    comment: str,
    text: str = "",
    *,
    keep_typo_corrections: bool = False,
) -> bool:
    """Return True iff `comment` represents a genuine pronunciation-error reading."""
    return classify_cuoyin_comment(
        comment, text, keep_typo_corrections=keep_typo_corrections
    ).keep


def _inject_cleaned_header_comment(lines: list[str]) -> list[str]:
    """Ensure preamble carries a single idempotent `# Cleaned:` comment before `---`."""
    yaml_start: Optional[int] = None
    for idx, line in enumerate(lines[:30]):
        if line.strip() == "---":
            yaml_start = idx
            break
    if yaml_start is None:
        return lines

    preamble = [l for l in lines[:yaml_start] if not l.startswith("# Cleaned:")]
    insert_at = 0
    for idx, l in enumerate(preamble[:8]):
        if any(
            l.startswith(prefix)
            for prefix in ("# Rime dictionary", "# encoding:", "# Upstream:", "# Tone-annotated:")
        ):
            insert_at = idx + 1
    preamble.insert(insert_at, CLEANED_HEADER_COMMENT)
    return preamble + lines[yaml_start:]


def clean_cuoyin_lines(
    lines: Iterable[str],
    *,
    has_yaml_header: bool = True,
    keep_typo_corrections: bool = False,
    add_cleaned_header_comment: bool = True,
) -> tuple[list[str], CuoyinCleanStats]:
    """Filter non-pronunciation entries from `cuoyin.dict.yaml` lines."""
    stats = CuoyinCleanStats()
    out_lines: list[str] = []
    in_body = not has_yaml_header

    for idx, raw_line in enumerate(lines, 1):
        if idx == 1 and raw_line.startswith("\ufeff"):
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
        text = parts[0].strip()
        code = parts[1].strip()
        weight = parts[2].strip() if len(parts) >= 3 else ""
        comment = parts[3].strip() if len(parts) >= 4 else ""

        cls = classify_cuoyin_comment(
            comment, text, keep_typo_corrections=keep_typo_corrections
        )
        if cls.keep:
            out_lines.append(line)
            stats.total_after += 1
            stats.kept_by_category[cls.category] += 1
            stats.kept_samples.append((text, code, comment))
        else:
            stats.removed += 1
            stats.removed_by_category[cls.category] += 1
            stats.removed_entries.append(
                CuoyinRemovedEntry(
                    line_no=idx,
                    text=text,
                    code=code,
                    weight=weight,
                    comment=comment,
                    category=cls.category,
                    reason=cls.reason,
                )
            )

    if has_yaml_header and add_cleaned_header_comment:
        out_lines = _inject_cleaned_header_comment(out_lines)

    return out_lines, stats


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


def clean_cuoyin_file(
    path: Path,
    *,
    dry_run: bool = False,
    keep_typo_corrections: bool = False,
) -> CuoyinCleanStats:
    """Clean a `cuoyin.dict.yaml` file (atomically in-place unless `dry_run=True`)."""
    raw = path.read_text(encoding="utf-8-sig")
    out_lines, stats = clean_cuoyin_lines(
        raw.splitlines(),
        has_yaml_header=True,
        keep_typo_corrections=keep_typo_corrections,
        add_cleaned_header_comment=True,
    )
    new_content = "\n".join(out_lines) + "\n"
    if not dry_run:
        orig_bytes = path.read_bytes()
        new_bytes = new_content.encode("utf-8")
        if orig_bytes != new_bytes:
            _atomic_write_text(path, new_content)
    return stats


def format_report(stats: CuoyinCleanStats, *, path: Path, dry_run: bool) -> str:
    mode = "DRY-RUN" if dry_run else "APPLIED"
    lines = [
        f"[{mode}] {path}",
        f"  Total before : {stats.total_before}",
        f"  Kept         : {stats.total_after} ({dict(stats.kept_by_category)})",
        f"  Removed      : {stats.removed} ({dict(stats.removed_by_category)})",
    ]
    if stats.removed_entries:
        lines.append("  Removed entries:")
        for e in stats.removed_entries:
            lines.append(
                f"    L{e.line_no:3d}  {e.text}\t{e.code}\t{e.comment}  [{e.category}: {e.reason}]"
            )
    else:
        lines.append("  Removed entries: (none — file is already clean)")
    return "\n".join(lines)


def _self_test() -> None:
    """Built-in regression & generalization tests."""
    # Must KEEP: true pronunciation-error comments
    keep_cases = [
        ("毛坯房", "毛坯(pī)房"),
        ("弃如敝履", "弃如敝屣(xǐ)"),
        ("精诚所至", "(jīng)非金"),
        ("卡扣", "qiǎ kòu"),
        ("味噌", "cēng"),
        ("太差劲", "jìn"),
        ("大栅栏", "dà shí làn"),
        ("甭介", "甭价(jie)"),
        ("别介", "别价(jie)"),
        ("凑活", "凑合(he)"),
        ("牛皮癣", "(癣)xuǎn"),
        ("血脉偾张", "血脉贲(bēn)张 | 血脉偾(fèn)张"),
        ("南无阿弥陀佛", "nā mó ē mí tuó fó"),
        ("天秤座", "秤(chèng)"),
        ("给与", "给(jǐ)予"),
        ("全角测试", "毛坯（pī）房"),
        ("数字声调", "毛坯(pi1)房"),
        ("组合变音", "嗯(m\u0300)"),
    ]
    for text, comment in keep_cases:
        res = classify_cuoyin_comment(comment, text)
        assert res.keep, f"Expected KEEP for {text!r} / {comment!r}, got {res}"

    # Must REMOVE: category tags, acronyms, pure typos (default), empty
    remove_cases = [
        ("株木琅玛", "有声", "category_tag"),
        ("衾何以堪", "小说", "category_tag"),
        ("墨明棋妙", "乐队", "category_tag"),
        ("压力山大", "网络语", "category_tag"),
        ("毁人不倦", "歌曲名", "category_tag"),
        ("杉杉来吃", "书名", "category_tag"),
        ("食话食说", "节目", "category_tag"),
        ("佛教胜地", "佛教(圣)地", "typo_only"),
        ("零零总总", "林林总总", "typo_only"),
        ("钜惠", "(巨)惠", "typo_only"),
        ("某词", "", "empty"),
        ("某词", "ACG", "no_pronunciation"),
        ("某词", "RPG", "no_pronunciation"),
        ("某词", "AI", "no_pronunciation"),
        ("某词", "UP主", "no_pronunciation"),
        ("某词", "网络语(he)", "no_pronunciation"),
        ("某词", "某新标签", "no_pronunciation"),
    ]
    for text, comment, expected_cat in remove_cases:
        res = classify_cuoyin_comment(comment, text)
        assert not res.keep, f"Expected REMOVE for {text!r} / {comment!r}, got {res}"
        assert res.category == expected_cat, (
            f"Expected category {expected_cat!r} for {text!r} / {comment!r}, got {res.category!r}"
        )

    # Configurable typo retention
    assert is_true_cuoyin_comment("佛教(圣)地", "佛教胜地", keep_typo_corrections=True)
    assert is_true_cuoyin_comment("(巨)惠", "钜惠", keep_typo_corrections=True)
    assert is_true_cuoyin_comment("林林总总", "零零总总", keep_typo_corrections=True)
    assert not is_true_cuoyin_comment("网络语", "压力山大", keep_typo_corrections=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cuoyin_cleaner.py",
        description=(
            "Remove non-pronunciation-error entries (category/source/pun tags and "
            "Hanzi-only typo corrections without pronunciation readings) from dicts/cuoyin.dict.yaml."
        ),
    )
    p.add_argument(
        "--rime-dir",
        type=Path,
        default=SCRIPT_DIR.parent,
        help="Path to Rime user directory (default: %(default)s)",
    )
    p.add_argument(
        "--file",
        type=Path,
        default=None,
        help="Explicit path to cuoyin.dict.yaml (overrides --rime-dir/dicts/cuoyin.dict.yaml)",
    )
    p.add_argument(
        "--in-place",
        action="store_true",
        help="Write cleaned output back to cuoyin.dict.yaml atomically (otherwise previews only)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview changes without modifying the file (overrides --in-place)",
    )
    p.add_argument(
        "--report",
        action="store_true",
        help="Print detailed report listing every removed entry and classification reason",
    )
    p.add_argument(
        "--keep-typo-corrections",
        action="store_true",
        help="Keep Hanzi-only character/word typo corrections lacking Pinyin (e.g. 佛教(圣)地)",
    )
    p.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON statistics",
    )
    p.add_argument(
        "--self-test",
        action="store_true",
        help="Run built-in classification self-tests and exit",
    )
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.self_test:
        _self_test()
        print("cuoyin_cleaner self-test PASSED")
        return 0

    target = (
        args.file.resolve()
        if args.file is not None
        else (args.rime_dir.resolve() / "dicts" / "cuoyin.dict.yaml")
    )
    if not target.exists():
        print(f"ERROR: file not found: {target}", file=sys.stderr)
        return 1

    dry_run = args.dry_run or (not args.in_place)
    stats = clean_cuoyin_file(
        target,
        dry_run=dry_run,
        keep_typo_corrections=args.keep_typo_corrections,
    )

    if args.json:
        payload = stats.to_dict()
        payload["path"] = str(target)
        payload["dry_run"] = dry_run
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    elif args.report:
        print(format_report(stats, path=target, dry_run=dry_run))
    else:
        mode = "dry-run" if dry_run else "cleaned"
        print(
            f"[{mode}] {target}: {stats.total_before} -> {stats.total_after} entries "
            f"(removed {stats.removed}: {dict(stats.removed_by_category)})"
        )
        if dry_run and not args.dry_run and stats.removed > 0:
            print("Pass --in-place to apply changes.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
