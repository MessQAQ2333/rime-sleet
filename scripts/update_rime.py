#!/usr/bin/env python3
"""Automated dictionary, tone-annotation, grammar-model, and Cangjie5 updater for rime_sleet.

Sources integrated (all covered by `--all`, each toggleable via modular CLI flags):
    1. `--frost` (alias `--dicts`) : gaboolic/rime-frost core dicts (`cn_dicts/`:
                                     8105, 41448, GB18030-2022, base, ext, tencent, others)
    2. `--cell`                    : gaboolic/rime-frost domain cell dicts (`cn_dicts_cell/*`
                                     -> `dicts/cell/*.dict.yaml`, tone-annotated)
    3. `--gram`                    : amzxyz/RIME-LMDG LTS grammar model
                                     (`wanxiang-lts-zh-hans.gram`)
    4. `--wanxiang-dicts`          : amzxyz/rime-wanxiang-data (`dicts/`: duoyin, cuoyin, shici;
                                     fallback amzxyz/rime-wanxiang `base-dicts.zip`; auto-cleans
                                     non-pronunciation entries from `cuoyin.dict.yaml`)
    5. `--zhwiki`                  : felixonmars/fcitx5-pinyin-zhwiki latest release
                                     (`zhwiki`, `zhwiktionary`; `.dict.yaml` or `.dict` via
                                     `libime_pinyindict`, tone-annotated)
    6. `--moe`                     : suiginko/moetype latest release (`dicts/moe.dict.yaml`,
                                     CRLF->LF, ü->v, weight fix, tone-annotated)
    7. `--cangjie`                 : Fitzgerald-Porthmouth-Koenigsegg/Cangjie5_Integration
       (also `--update-cangjie`)     (`cangjie5.dict.yaml`, conditional SHA/ETag sync +
                                     Unicode block blacklist cleaning preserving CJKV Ext A–J+,
                                     future Unicode planes, Radicals, Strokes, 々, 〇)
    8. `--radical`                 : mirtlecn/rime-radical-pinyin (`radical_pinyin.dict.yaml`
                                     v3, Ext B–J)
    9. `--onion-dicts`             : oniondelta/Onion_Rime_Files (`easy_en_lower.dict.yaml`,
                                     `easy_en_lcomment.dict.yaml` -> `eng_chi.dict.yaml`,
                                     `space.dict.yaml`)
   10. `--jaroomaji`               : lazyfoxchan/rime-jaroomaji (`jaroomaji.kana_kigou.dict.yaml`
                                     -> `jaroomaji.kana.dict.yaml`)
   11. `--tone-local`              : Tone-annotate local custom dicts (`custom`, `touhou`,
                                     `minecraft`, `pokemon`, or arbitrary `--local-files`)
   12. `--kaomoji`                 : aoguai/rime_kaomoji_dict (`data/*.txt` -> OpenCC
                                     `opencc/kaomoji.txt` + `opencc/kaomoji.json` + `lua/data/tips_kaomoji.txt`, U+2002
                                     En Space sanitized, original keyword kept #1)
   13. `--clean-cuoyin`            : Remove non-pronunciation entries from `dicts/cuoyin.dict.yaml`
                                     via `scripts/cuoyin_cleaner.py` (also runs automatically in
                                     `--wanxiang-dicts` and `--all`)

Opt-in MediaWiki dictionary scrapers (intentionally separate from fast `--all`):
   - `--scrape-touhou`             : THBWiki scraper (`scripts/scrape_touhou.py`)
   - `--scrape-minecraft`          : zh.minecraft.wiki scraper (`scripts/scrape_minecraft.py`)
   - `--scrape-pokemon`            : wiki.52poke.com scraper (`scripts/scrape_pokemon.py`)
   - `--scrape-all`                : Run all three wiki scrapers above

Protected files NEVER touched by this script:
    opencc/SMTGTPhrases.txt, opencc/SMTGTLPhrases.txt, opencc/STPhrases.txt, user.yaml
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import inspect
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Optional

import requests
import yaml
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# Allow running both as `./scripts/update_rime.py` and `python3 scripts/update_rime.py`
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from cangjie_cleaner import (
    DEFAULT_UPSTREAM_CANGJIE_URL,
    clean_and_write_cangjie_raw,
    clean_cangjie_file,
)
from cuoyin_cleaner import (
    clean_cuoyin_file,
    clean_cuoyin_lines,
)
from kaomoji_opencc import (
    CONVERTER_VERSION as KAOMOJI_CONVERTER_VERSION,
    build_kaomoji_opencc,
    build_kaomoji_tips,
    load_sources_from_dir as load_kaomoji_sources_from_dir,
    write_kaomoji_opencc,
)
from tone_annotator import (
    AnnotationStats,
    ToneAnnotator,
    has_tone_mark,
    is_han_char,
    normalize_base_syllable,
    sanitize_toned_syllable,
    strip_tones,
    verify_roundtrip,
)

LOG = logging.getLogger("update_rime")

# ---------------------------------------------------------------------------
# Upstream source definitions
# ---------------------------------------------------------------------------
FROST_REPO = "gaboolic/rime-frost"
FROST_BRANCH = "master"
FROST_API_CONTENTS = f"https://api.github.com/repos/{FROST_REPO}/contents/cn_dicts"
FROST_RAW_BASE = f"https://raw.githubusercontent.com/{FROST_REPO}/{FROST_BRANCH}/cn_dicts"

FROST_CELL_API_CONTENTS = f"https://api.github.com/repos/{FROST_REPO}/contents/cn_dicts_cell"
FROST_CELL_RAW_BASE = f"https://raw.githubusercontent.com/{FROST_REPO}/{FROST_BRANCH}/cn_dicts_cell"

# Ordered list of core dicts synced from gaboolic/rime-frost/cn_dicts/ -> dicts/
FROST_DICTS: list[dict[str, Any]] = [
    {"filename": "8105.dict.yaml", "quote_name": True, "single_char": True, "columns": None},
    {"filename": "41448.dict.yaml", "quote_name": True, "single_char": True, "columns": None},
    {
        "filename": "GB18030-2022.dict.yaml",
        "quote_name": False,
        "single_char": True,
        "columns": ["text", "code", "weight", "comment"],
    },
    {"filename": "base.dict.yaml", "quote_name": False, "single_char": False, "columns": None},
    {"filename": "ext.dict.yaml", "quote_name": False, "single_char": False, "columns": None},
    {"filename": "tencent.dict.yaml", "quote_name": False, "single_char": False, "columns": None},
    {"filename": "others.dict.yaml", "quote_name": False, "single_char": False, "columns": None},
]

# Fallback list of gaboolic/rime-frost/cn_dicts_cell/*.dict.yaml (dynamic API discovery preferred)
FROST_CELL_FALLBACK: list[str] = [
    "animal.dict.yaml",
    "chess.dict.yaml",
    "chess2.dict.yaml",
    "composite.dict.yaml",
    "computer.dict.yaml",
    "exthot.dict.yaml",
    "food.dict.yaml",
    "game.dict.yaml",
    "geography.dict.yaml",
    "history.dict.yaml",
    "idiom.dict.yaml",
    "industry_product.dict.yaml",
    "inputmethod.dict.yaml",
    "literature.dict.yaml",
    "luna.dict.yaml",
    "media.dict.yaml",
    "medication.dict.yaml",
    "music.dict.yaml",
    "name.dict.yaml",
    "name2.dict.yaml",
    "place.dict.yaml",
    "shulihua.dict.yaml",
    "sport.dict.yaml",
]

# Wanxiang dicts (amzxyz/rime-wanxiang-data -> dicts/)
WANXIANG_DATA_REPO = "amzxyz/rime-wanxiang-data"
WANXIANG_DATA_BRANCH = "wanxiang"
WANXIANG_DATA_API_DICTS = (
    f"https://api.github.com/repos/{WANXIANG_DATA_REPO}/contents/dicts?ref={WANXIANG_DATA_BRANCH}"
)
WANXIANG_BASE_ZIP_URL = (
    "https://github.com/amzxyz/rime-wanxiang/releases/download/dict-nightly/base-dicts.zip"
)
WANXIANG_DICTS: list[dict[str, Any]] = [
    {"filename": "duoyin.dict.yaml", "name": "duoyin", "columns": None},
    {
        "filename": "cuoyin.dict.yaml",
        "name": "cuoyin",
        "columns": ["text", "code", "weight", "comment"],
    },
    {"filename": "shici.dict.yaml", "name": "shici", "columns": None},
]

# Curated fallback tones for deliberate misreadings in cuoyin.dict.yaml where the
# misread syllable is not a real pronunciation of that Han character (e.g. 胁 read as 肋 lèi).
CUOYIN_MISREAD_TONE_FALLBACK: dict[tuple[str, str], str] = {
    ("胁", "lei"): "lèi",
    ("陉", "jing"): "jìng",
    ("庠", "yang"): "yáng",
    ("媲", "bi"): "bì",
    ("诣", "zhi"): "zhǐ",
    ("诣", "yi"): "yì",
    ("舐", "ti"): "tiǎn",
    ("咎", "jiu"): "jiù",
    ("灸", "jiu"): "jiǔ",
    ("炙", "jiu"): "jiǔ",
    ("瞠", "tang"): "táng",
    ("戛", "ga"): "gā",
    ("酗", "xiong"): "xiōng",
    ("箴", "xian"): "xián",
    ("箴", "jian"): "jiān",
    ("莠", "xiu"): "xiù",
    ("龋", "yu"): "yǔ",
    ("酵", "xiao"): "xiào",
    ("炽", "zhi"): "zhì",
    ("犷", "kuang"): "kuàng",
    ("惬", "xia"): "xiá",
    ("锲", "qi"): "qì",
    ("塑", "suo"): "suò",
    ("溯", "shuo"): "shuò",
    ("濒", "pin"): "pín",
    ("氛", "fen"): "fèn",
    ("莘", "xin"): "xīn",
    ("祛", "qu"): "qū",
    ("诣", "qi"): "qǐ",
    ("掣", "zhi"): "zhì",
    ("胴", "tong"): "tóng",
    ("痉", "jing"): "jīng",
    ("毗", "bi"): "bì",
    ("胚", "pi"): "pī",
    ("坯", "pei"): "pēi",
    ("隅", "ou"): "ǒu",
    ("攫", "huo"): "huò",
    ("舛", "chuan"): "chuǎn",
    ("踝", "guo"): "guǒ",
    ("箴", "zhen"): "zhēn",
    ("档", "dang"): "dǎng",
}

# felixonmars/fcitx5-pinyin-zhwiki
ZHWIKI_REPO = "felixonmars/fcitx5-pinyin-zhwiki"
ZHWIKI_RELEASE_API = f"https://api.github.com/repos/{ZHWIKI_REPO}/releases/latest"
ZHWIKI_TARGETS: list[str] = ["zhwiki", "zhwiktionary"]

# suiginko/moetype
MOETYPE_REPO = "suiginko/moetype"
MOETYPE_RELEASE_API = f"https://api.github.com/repos/{MOETYPE_REPO}/releases/latest"

# Fitzgerald-Porthmouth-Koenigsegg/Cangjie5_Integration
CANGJIE_REPO = "Fitzgerald-Porthmouth-Koenigsegg/Cangjie5_Integration"
CANGJIE_BRANCH = "main"
CANGJIE_REL_PATH = "cangjiedict.txt"
CANGJIE_API_META = f"https://api.github.com/repos/{CANGJIE_REPO}/contents/{CANGJIE_REL_PATH}"

# mirtlecn/rime-radical-pinyin (canonical upstream, v3, Ext B–J)
RADICAL_REPO = "mirtlecn/rime-radical-pinyin"
RADICAL_BRANCH = "master"
RADICAL_REL_PATH = "radical_pinyin.dict.yaml"
RADICAL_API_META = (
    f"https://api.github.com/repos/{RADICAL_REPO}/contents/{RADICAL_REL_PATH}?ref={RADICAL_BRANCH}"
)

# oniondelta/Onion_Rime_Files
ONION_REPO = "oniondelta/Onion_Rime_Files"
ONION_BRANCH = "main"
ONION_API_RIMEFILES = f"https://api.github.com/repos/{ONION_REPO}/contents/rimefiles"
ONION_DICTS: list[dict[str, str]] = [
    {
        "remote_name": "easy_en_lower.dict.yaml",
        "local_name": "easy_en_lower.dict.yaml",
        "dict_name": "easy_en_lower",
    },
    {
        "remote_name": "easy_en_lcomment.dict.yaml",
        "local_name": "eng_chi.dict.yaml",
        "dict_name": "eng_chi",
    },
    {
        "remote_name": "space.dict.yaml",
        "local_name": "space.dict.yaml",
        "dict_name": "space",
    },
]

# lazyfoxchan/rime-jaroomaji
JAROOMAJI_REPO = "lazyfoxchan/rime-jaroomaji"
JAROOMAJI_BRANCH = "master"
JAROOMAJI_REL_PATH = "jaroomaji.kana_kigou.dict.yaml"
JAROOMAJI_API_META = f"https://api.github.com/repos/{JAROOMAJI_REPO}/contents/{JAROOMAJI_REL_PATH}"

# aoguai/rime_kaomoji_dict (OpenCC kaomoji filter)
KAOMOJI_REPO = "aoguai/rime_kaomoji_dict"
KAOMOJI_BRANCH = "master"
KAOMOJI_API_DATA = (
    f"https://api.github.com/repos/{KAOMOJI_REPO}/contents/data?ref={KAOMOJI_BRANCH}"
)
KAOMOJI_FALLBACK_FILES: tuple[str, ...] = (
    "A_kaomoji_dict_data.txt",
    "Temreg_dict_data.txt",
    "custom_phrase_dict_data.txt",
    "lmeee_dict_data.txt",
    "sougou_dict_data.txt",
)

# Local-only custom dicts annotated by --tone-local
LOCAL_TONE_DICTS: list[dict[str, Any]] = [
    {"filename": "custom.dict.yaml", "single_char": False},
    {"filename": "touhou.dict.yaml", "single_char": False},
    {"filename": "minecraft.dict.yaml", "single_char": False},
    {"filename": "pokemon.dict.yaml", "single_char": False},
]

# amzxyz/RIME-LMDG grammar model
GRAM_RELEASE_API = "https://api.github.com/repos/amzxyz/RIME-LMDG/releases/tags/LTS"
GRAM_FALLBACK_URL = "https://github.com/amzxyz/RIME-LMDG/releases/download/LTS/wanxiang-lts-zh-hans.gram"
GRAM_FILENAME = "wanxiang-lts-zh-hans.gram"

RIME_SHARED_DATA_DIR = "/usr/share/rime-data"

WEIGHT_RE = re.compile(r"^\d+(?:\.\d+)?%?$")
LOWER_ASCII_RE = re.compile(r"[a-z]")
# First vowel priority for fallback tone marking when a deliberate misreading has no char entry
_TONE1_MAP = {"a": "ā", "o": "ō", "e": "ē", "i": "ī", "u": "ū", "v": "ǖ"}
_TONE4_MAP = {"a": "à", "o": "ò", "e": "è", "i": "ì", "u": "ù", "v": "ǜ"}


# ---------------------------------------------------------------------------
# Helpers: state persistence, hashing, atomic writes, HTTP & GitHub resilience
# ---------------------------------------------------------------------------
def utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def make_session() -> requests.Session:
    sess = requests.Session()
    retry = Retry(
        total=4,
        connect=3,
        read=3,
        backoff_factor=0.7,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET", "HEAD"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    sess.headers.update({
        "User-Agent": "rime-sleet-updater/2.0 (https://github.com/MessQAQ2333/rime-sleet)",
        "Accept-Encoding": "gzip, deflate",
    })
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        sess.headers["Authorization"] = f"Bearer {token}"
    return sess


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as exc:
        LOG.warning("Could not parse %s (%s); starting fresh state", state_path, exc)
        return {}


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_name(state_path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, indent=2, ensure_ascii=False, sort_keys=True)
            f.write("\n")
        os.replace(tmp, state_path)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def git_blob_sha1(data: bytes) -> str:
    """Compute the exact Git blob SHA-1 matching GitHub REST API's `sha` field."""
    h = hashlib.sha1()
    h.update(f"blob {len(data)}\0".encode("ascii"))
    h.update(data)
    return h.hexdigest()


def should_skip_blob_update(
    dest: Path,
    prev: dict[str, Any],
    remote_sha: Optional[str],
    *,
    force: bool = False,
    api_unavailable: bool = False,
) -> tuple[bool, str]:
    """Decide whether a GitHub blob-backed dict can be conditionally skipped.

    Returns (skip_bool, reason_note).
    """
    if force or not dest.exists():
        return False, ""
    if remote_sha and prev.get("blob_sha") == remote_sha:
        return True, f"sha {remote_sha[:12]}"
    if remote_sha is None and api_unavailable and prev.get("blob_sha"):
        st = dest.stat()
        if prev.get("size") == st.st_size and prev.get("mtime_ns") == st.st_mtime_ns:
            return True, f"API rate-limited; local sha {prev['blob_sha'][:12]} unchanged"
    return False, ""


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def compact_api_payload(payload: Any) -> Any:
    """Shrink GitHub API responses before caching in .update_state.json."""
    if isinstance(payload, list):
        return [
            {
                "name": item.get("name"),
                "type": item.get("type"),
                "sha": item.get("sha"),
                "size": item.get("size"),
                "download_url": item.get("download_url"),
            }
            for item in payload
            if isinstance(item, dict)
        ]
    if isinstance(payload, dict):
        if "assets" in payload:
            return {
                "tag_name": payload.get("tag_name"),
                "published_at": payload.get("published_at"),
                "assets": [
                    {
                        "id": a.get("id"),
                        "name": a.get("name"),
                        "size": a.get("size"),
                        "updated_at": a.get("updated_at"),
                        "digest": a.get("digest"),
                        "browser_download_url": a.get("browser_download_url"),
                    }
                    for a in payload.get("assets", [])
                    if isinstance(a, dict)
                ],
            }
        return {
            "name": payload.get("name"),
            "type": payload.get("type"),
            "sha": payload.get("sha"),
            "size": payload.get("size"),
            "download_url": payload.get("download_url"),
        }
    return payload


def github_api_get(
    session: requests.Session,
    url: str,
    state: dict[str, Any],
    cache_key: str,
    *,
    timeout: int = 30,
) -> Optional[Any]:
    """Query GitHub REST API with conditional ETag caching (304 uses 0 rate-limit quota)."""
    api_cache = state.setdefault("api_cache", {})
    cached = api_cache.get(cache_key, {})
    headers: dict[str, str] = {"Accept": "application/vnd.github+json"}
    if cached.get("etag") and "data" in cached:
        headers["If-None-Match"] = cached["etag"]

    try:
        resp = session.get(url, headers=headers, timeout=timeout)
        if resp.status_code == 304 and "data" in cached:
            LOG.debug("GitHub API 304 Not Modified (cached): %s", cache_key)
            return cached["data"]
        if resp.status_code == 200:
            data = compact_api_payload(resp.json())
            api_cache[cache_key] = {
                "etag": resp.headers.get("ETag"),
                "checked_at": utc_now_iso(),
                "data": data,
            }
            return data
        LOG.warning("GitHub API %s returned HTTP %d", url, resp.status_code)
    except Exception as exc:
        LOG.warning("GitHub API request failed (%s): %s", cache_key, exc)

    if "data" in cached:
        LOG.warning("Using stale cached API metadata for %s", cache_key)
        return cached["data"]
    return None


class RepoZipballCache:
    """Lazily downloads a GitHub branch zipball once via codeload.github.com (0 API quota)."""

    def __init__(self, session: requests.Session, repo: str, branch: str) -> None:
        self.session = session
        self.repo = repo
        self.branch = branch
        self._tmp_path: Optional[Path] = None
        self._zf: Optional[zipfile.ZipFile] = None
        self._index: dict[str, str] = {}

    def _ensure_open(self) -> zipfile.ZipFile:
        if self._zf is not None:
            return self._zf
        urls = [
            f"https://codeload.github.com/{self.repo}/zip/refs/heads/{self.branch}",
            f"https://codeload.github.com/{self.repo}/zip/HEAD",
        ]
        fd, tmp_name = tempfile.mkstemp(prefix="rime_zip_", suffix=".zip")
        os.close(fd)
        self._tmp_path = Path(tmp_name)
        try:
            last_exc: Optional[Exception] = None
            downloaded = False
            for url in urls:
                LOG.info("Downloading branch zipball %s via %s ...", self.repo, url)
                try:
                    with self.session.get(url, stream=True, timeout=(30, 300)) as resp:
                        if resp.status_code == 404:
                            continue
                        resp.raise_for_status()
                        with open(self._tmp_path, "wb") as f:
                            for chunk in resp.iter_content(chunk_size=1 << 20):
                                if chunk:
                                    f.write(chunk)
                    downloaded = True
                    break
                except Exception as exc:
                    last_exc = exc
            if not downloaded:
                raise last_exc or RuntimeError(f"Could not download zipball for {self.repo}")
            self._zf = zipfile.ZipFile(self._tmp_path, "r")
            for member in self._zf.namelist():
                if "/" in member:
                    rel = member.split("/", 1)[1]
                    if rel:
                        self._index[rel] = member
            return self._zf
        except Exception:
            self.close()
            raise

    def read_bytes(self, rel_path: str) -> bytes:
        zf = self._ensure_open()
        member = self._index.get(rel_path)
        if member is None:
            raise FileNotFoundError(f"{rel_path} not found in {self.repo}@{self.branch} zipball")
        return zf.read(member)

    def close(self) -> None:
        if self._zf is not None:
            try:
                self._zf.close()
            except Exception:
                pass
            self._zf = None
        if self._tmp_path is not None:
            self._tmp_path.unlink(missing_ok=True)
            self._tmp_path = None

    def __enter__(self) -> "RepoZipballCache":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


def fetch_github_file_bytes(
    session: requests.Session,
    repo: str,
    branch: str,
    rel_path: str,
    *,
    raw_url: Optional[str] = None,
    blob_sha: Optional[str] = None,
    zipball: Optional[RepoZipballCache] = None,
    prefer_zipball: bool = False,
    timeout: int = 120,
) -> tuple[bytes, Optional[str]]:
    """Fetch a single file from a GitHub repo resiliently.

    Tries raw.githubusercontent.com first (unless prefer_zipball=True), falling back
    automatically to GitHub Git Blobs / Contents API raw media type and finally codeload
    zipball when raw.githubusercontent.com hits Fastly 503 errors.
    """
    if prefer_zipball and zipball is not None:
        return zipball.read_bytes(rel_path), None

    url = raw_url or f"https://raw.githubusercontent.com/{repo}/{branch}/{rel_path}"
    try:
        r = session.get(url, timeout=(20, timeout))
        if r.status_code == 200:
            return r.content, r.headers.get("ETag")
        LOG.warning("raw.githubusercontent.com returned HTTP %d for %s/%s; trying fallback", r.status_code, repo, rel_path)
    except Exception as exc:
        LOG.warning("raw.githubusercontent.com failed for %s/%s (%s); trying fallback", repo, rel_path, exc)

    # Fallback 1: GitHub Git Blobs API (handles up to 100 MB) or Contents API raw media type
    api_candidates: list[str] = []
    if blob_sha:
        api_candidates.append(f"https://api.github.com/repos/{repo}/git/blobs/{blob_sha}")
    api_candidates.append(f"https://api.github.com/repos/{repo}/contents/{rel_path}?ref={branch}")

    for api_url in api_candidates:
        try:
            r = session.get(
                api_url,
                headers={"Accept": "application/vnd.github.raw+json"},
                timeout=(20, timeout),
            )
            if r.status_code == 200:
                LOG.info("Fetched %s/%s via GitHub API raw fallback", repo, rel_path)
                return r.content, r.headers.get("ETag")
            LOG.warning("GitHub API raw (%s) returned HTTP %d", api_url, r.status_code)
        except Exception as exc:
            LOG.warning("GitHub API raw (%s) failed (%s)", api_url, exc)

    # Fallback 2: codeload branch zipball (0 API quota, no Fastly 503)
    if zipball is not None:
        return zipball.read_bytes(rel_path), None
    with RepoZipballCache(session, repo, branch) as zb:
        return zb.read_bytes(rel_path), None


def stream_url_to_file(
    session: requests.Session,
    url: str,
    dest_tmp: Path,
    *,
    expected_size: Optional[int] = None,
    expected_sha256: Optional[str] = None,
    headers: Optional[dict[str, str]] = None,
    log_label: str = "",
) -> tuple[int, str, Optional[str], int]:
    """Stream download to `dest_tmp`, computing SHA-256 and verifying size/digest.

    Returns (http_status, sha256_hex, etag, written_bytes).
    If HTTP 304 is returned, returns (304, "", None, 0).
    """
    with session.get(url, headers=headers or {}, stream=True, timeout=(30, 300)) as resp:
        if resp.status_code == 304:
            return 304, "", None, 0
        resp.raise_for_status()
        etag = resp.headers.get("ETag")
        total_expected = expected_size or (
            int(resp.headers["Content-Length"]) if resp.headers.get("Content-Length") else None
        )
        h = hashlib.sha256()
        written = 0
        next_log_mb = 50
        with open(dest_tmp, "wb") as f:
            for chunk in resp.iter_content(chunk_size=1 << 20):
                if not chunk:
                    continue
                f.write(chunk)
                h.update(chunk)
                written += len(chunk)
                if log_label and written >= next_log_mb * 1024 * 1024:
                    pct = f" ({100 * written / total_expected:.0f}%)" if total_expected else ""
                    LOG.info("  %s ... %.1f MiB%s", log_label, written / (1024 * 1024), pct)
                    next_log_mb += 50

    computed_sha = h.hexdigest()
    if expected_size is not None and written != expected_size:
        raise IOError(f"Size mismatch for {log_label or url}: got {written}, expected {expected_size}")
    if expected_sha256 and computed_sha != expected_sha256:
        raise IOError(
            f"SHA-256 mismatch for {log_label or url}: got {computed_sha}, expected {expected_sha256}"
        )
    return 200, computed_sha, etag, written


# ---------------------------------------------------------------------------
# YAML header & dictionary body hygiene helpers
# ---------------------------------------------------------------------------
def split_dict_header_and_body(raw_text: str, filename: str) -> tuple[list[str], list[str], list[str]]:
    """Split a Rime `.dict.yaml` into (preamble_lines, yaml_header_lines, body_lines)."""
    lines = raw_text.lstrip("\ufeff").splitlines()
    start_idx = None
    end_idx = None
    for i, line in enumerate(lines):
        if start_idx is None and line.strip() == "---":
            start_idx = i
        elif start_idx is not None and line.strip() == "...":
            end_idx = i
            break
    if start_idx is None or end_idx is None:
        raise ValueError(f"{filename}: missing YAML header delimiters ('---' ... '...')")
    return lines[:start_idx], lines[start_idx + 1 : end_idx], lines[end_idx + 1 :]


def normalize_dict_header(
    raw_text: str,
    *,
    filename: str,
    dict_name: Optional[str] = None,
    quote_name: bool = False,
    columns: Optional[list[str]] = None,
    version: Optional[str] = None,
    upstream_comment: Optional[str] = None,
    toned: bool = False,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Normalize a `.dict.yaml` header strictly. Returns (header_full_lines, body_lines, parsed_meta)."""
    preamble, yaml_lines, body = split_dict_header_and_body(raw_text, filename)

    header_data = yaml.safe_load("\n".join(yaml_lines)) or {}
    if not isinstance(header_data, dict):
        raise ValueError(f"{filename}: YAML header is not a mapping")

    new_preamble = [
        l for l in preamble
        if not l.startswith("# Upstream:")
        and not l.startswith("# Tone-annotated:")
        and not l.startswith("# Cleaned:")
    ]
    if not any("encoding:" in l for l in new_preamble[:5]):
        new_preamble = ["# Rime dictionary", "# encoding: utf-8"] + new_preamble

    insert_at = 0
    for idx, l in enumerate(new_preamble[:5]):
        if "encoding:" in l or "Rime dictionary" in l:
            insert_at = idx + 1
    extra_comments: list[str] = []
    if upstream_comment:
        extra_comments.append(f"# Upstream: {upstream_comment}")
    if toned:
        extra_comments.append("# Tone-annotated: Unicode diacritics via scripts/update_rime.py")
    new_preamble[insert_at:insert_at] = extra_comments

    rebuilt_yaml: list[str] = []
    has_columns = False
    has_version = False
    for line in yaml_lines:
        m_name = re.match(r"^name:\s*(.+?)\s*$", line)
        if m_name:
            raw_val = dict_name if dict_name is not None else m_name.group(1).strip().strip('"').strip("'")
            if quote_name:
                rebuilt_yaml.append(f'name: "{raw_val}"')
            else:
                rebuilt_yaml.append(f"name: {raw_val}")
            continue
        m_ver = re.match(r"^version:\s*(.+?)\s*$", line)
        if m_ver:
            has_version = True
            if version is not None:
                rebuilt_yaml.append(f'version: "{version}"')
            else:
                rebuilt_yaml.append(line)
            continue
        if re.match(r"^columns:\s*$", line):
            has_columns = True
        rebuilt_yaml.append(line)

    if version is not None and not has_version:
        rebuilt_yaml.append(f'version: "{version}"')
    if columns and not has_columns:
        rebuilt_yaml.append("columns:")
        for col in columns:
            rebuilt_yaml.append(f"  - {col}")

    parsed_check = yaml.safe_load("\n".join(rebuilt_yaml))
    if not isinstance(parsed_check, dict) or "name" not in parsed_check:
        raise ValueError(f"{filename}: rebuilt YAML header failed validation")

    header_full = new_preamble + ["---"] + rebuilt_yaml + ["..."]
    return header_full, body, parsed_check


def _fix_untoned_umlaut_token(tok: str) -> str:
    """Convert bare untoned ü -> v (or u after j/q/x/y) without touching toned syllables."""
    if "ü" not in tok or has_tone_mark(tok):
        return tok
    if tok and tok[0] in "jqxy":
        return tok.replace("ü", "u")
    return tok.replace("ü", "v")


def _apply_tone_to_syllable(base_syl: str, tone_map: dict[str, str] = _TONE4_MAP) -> str:
    """Place a tone mark on the standard Pinyin vowel of a toneless base syllable."""
    s = normalize_base_syllable(base_syl)
    if not s or not re.match(r"^[a-z]+$", s):
        return base_syl
    # Handle lve / nve -> lüè / nüè
    if s in ("lve", "nve"):
        return s[0] + "ü" + tone_map["e"]
    if "a" in s:
        return s.replace("a", tone_map["a"], 1)
    if "o" in s:
        return s.replace("o", tone_map["o"], 1)
    if "e" in s:
        return s.replace("e", tone_map["e"], 1)
    if "iu" in s:
        return s.replace("u", tone_map["u"], 1)
    if "ui" in s:
        return s.replace("i", tone_map["i"], 1)
    for v in ("i", "u", "v"):
        if v in s:
            return s.replace(v, tone_map[v], 1)
    return base_syl


def sanitize_pinyin_body(
    body_lines: list[str],
    *,
    require_han: bool = False,
    strip_empty_code: bool = True,
    fix_weights: bool = False,
    default_weight: Optional[str] = None,
    fix_untoned_umlaut: bool = True,
    sanitize_existing_tones: bool = False,
    drop_no_lower_pinyin: bool = False,
    expected_min_cols: int = 2,
) -> tuple[list[str], dict[str, int]]:
    """Clean body lines of a Pinyin `.dict.yaml` before/after tone annotation."""
    out: list[str] = []
    counters = {
        "dropped_empty_code": 0,
        "dropped_non_han": 0,
        "dropped_malformed": 0,
        "fixed_weights": 0,
        "fixed_umlaut": 0,
        "sanitized_tones": 0,
    }
    for raw in body_lines:
        line = raw.rstrip("\r\n")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            out.append(line)
            continue

        parts = line.split("\t")
        if len(parts) < expected_min_cols:
            if strip_empty_code:
                counters["dropped_malformed"] += 1
                continue
            out.append(line)
            continue

        word = parts[0].strip()
        code = parts[1].strip()
        if not word or (strip_empty_code and not code):
            counters["dropped_empty_code"] += 1
            continue

        if require_han and not any(is_han_char(ch) for ch in word):
            counters["dropped_non_han"] += 1
            continue

        if drop_no_lower_pinyin and not LOWER_ASCII_RE.search(strip_tones(code)):
            counters["dropped_non_han"] += 1
            continue

        # Normalize whitespace inside code
        toks = code.split()
        new_toks: list[str] = []
        for tok in toks:
            t = tok
            if fix_untoned_umlaut and "ü" in t and not has_tone_mark(t):
                t2 = _fix_untoned_umlaut_token(t)
                if t2 != t:
                    counters["fixed_umlaut"] += 1
                    t = t2
            if sanitize_existing_tones and has_tone_mark(t):
                ct = sanitize_toned_syllable(t)
                if ct is not None and ct != t:
                    counters["sanitized_tones"] += 1
                    t = ct
            new_toks.append(t)
        parts[0] = word
        parts[1] = " ".join(new_toks)

        if fix_weights and len(parts) >= 3:
            w_raw = parts[2].strip()
            if w_raw and not WEIGHT_RE.match(w_raw):
                # Extract leading digits if corrupted (e.g. "100abc"), else use default_weight or drop col
                m_dig = re.match(r"^(\d+)", w_raw)
                if m_dig:
                    parts[2] = m_dig.group(1)
                elif default_weight is not None:
                    parts[2] = default_weight
                else:
                    parts = parts[:2] + parts[3:]
                counters["fixed_weights"] += 1
            else:
                parts[2] = w_raw

        out.append("\t".join(parts))

    return out, counters


def extract_dict_entry_keys(path: Path) -> set[tuple[str, str]]:
    """Return set of (word, normalized_untoned_code) pairs present in a local dict."""
    if not path.exists():
        return set()
    keys: set[tuple[str, str]] = set()
    in_body = False
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            s = line.rstrip("\r\n")
            if not in_body:
                if s.strip() == "...":
                    in_body = True
                continue
            if not s or s.startswith("#"):
                continue
            parts = s.split("\t")
            if len(parts) >= 2:
                norm_code = " ".join(normalize_base_syllable(t) for t in parts[1].split())
                keys.add((parts[0], norm_code))
    return keys


def file_is_already_toned(path: Path, sample_limit: int = 2000) -> bool:
    """Quick check whether a local dict file already contains tone diacritics."""
    if not path.exists():
        return False
    in_body = False
    checked = 0
    toned = 0
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            s = line.rstrip("\r\n")
            if not in_body:
                if s.strip() == "...":
                    in_body = True
                continue
            if not s or s.startswith("#"):
                continue
            parts = s.split("\t")
            if len(parts) < 2 or not parts[1].strip():
                continue
            checked += 1
            if has_tone_mark(parts[1]):
                toned += 1
                if toned >= 5:
                    return True
            if checked >= sample_limit:
                break
    return checked > 0 and toned >= 1


def _ensure_annotator_loaded(
    annotator: Optional[ToneAnnotator],
    session: requests.Session,
    *,
    offline: bool = False,
) -> None:
    if annotator is not None and not annotator._loaded:
        annotator.load(session=session, offline=offline)


# ---------------------------------------------------------------------------
# Source 4: amzxyz/rime-wanxiang-data (duoyin, cuoyin, shici)
# ---------------------------------------------------------------------------
def _ensure_cuoyin_100pct_toned(
    body_lines: list[str],
    annotator: Optional[ToneAnnotator],
) -> tuple[list[str], int]:
    """Ensure every line in cuoyin.dict.yaml is toned while strictly passing round-trip."""
    fixed = 0
    out: list[str] = []
    for line in body_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "\t" not in line:
            out.append(line)
            continue
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1].strip():
            out.append(line)
            continue
        word = parts[0]
        code = parts[1].strip()
        toks = code.split()

        # Check if any Han-aligned token is still untoned (excluding genuine neutral-only or already toned)
        if all(has_tone_mark(t) for t in toks):
            out.append(line)
            continue

        han_chars = [ch for ch in word if is_han_char(ch)]
        new_toks = list(toks)
        changed = False
        for i, tok in enumerate(toks):
            if has_tone_mark(tok):
                continue
            base = normalize_base_syllable(tok)
            ch = han_chars[i] if i < len(han_chars) else ""
            # 1. Try curated cuoyin deliberate-misreading map first
            cand = CUOYIN_MISREAD_TONE_FALLBACK.get((ch, base))
            # 2. Try ToneAnnotator single-char lookup
            if cand is None and annotator is not None and ch:
                cand = annotator.lookup_char_primary(ch, base)
            # 3. For genuine misreadings where char doesn't have base reading, mark tone cleanly
            if cand is None and re.match(r"^[a-z]+$", base):
                cand = _apply_tone_to_syllable(base, _TONE4_MAP)
            if cand and verify_roundtrip(tok, cand):
                new_toks[i] = cand
                changed = True

        if changed:
            new_code = " ".join(new_toks)
            if verify_roundtrip(code, new_code):
                parts[1] = new_code
                fixed += 1
        out.append("\t".join(parts))
    return out, fixed


def update_wanxiang_dicts(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    annotator: Optional[ToneAnnotator],
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, dict[str, Any]]:
    """Sync duoyin, cuoyin, shici from amzxyz/rime-wanxiang-data (fallback base-dicts.zip)."""
    dicts_dir = rime_dir / "dicts"
    wx_state = state.setdefault("wanxiang_dicts", {})
    summary: dict[str, dict[str, Any]] = {}

    if offline:
        LOG.warning("Skipping --wanxiang-dicts in --offline mode")
        return summary

    listing = github_api_get(session, WANXIANG_DATA_API_DICTS, state, "wanxiang_data_dicts")
    remote_meta: dict[str, dict[str, Any]] = {}
    if isinstance(listing, list):
        for item in listing:
            if isinstance(item, dict) and item.get("type") == "file" and item.get("name"):
                remote_meta[item["name"]] = item
        LOG.info("Fetched %s/dicts listing (%d files)", WANXIANG_DATA_REPO, len(remote_meta))

    base_zip_cache: Optional[zipfile.ZipFile] = None
    base_zip_tmp: Optional[Path] = None

    def _fetch_from_base_zip(fname: str) -> bytes:
        nonlocal base_zip_cache, base_zip_tmp
        if base_zip_cache is None:
            LOG.info("Downloading fallback %s ...", WANXIANG_BASE_ZIP_URL)
            fd, tmp_name = tempfile.mkstemp(prefix="rime_wxbase_", suffix=".zip")
            os.close(fd)
            base_zip_tmp = Path(tmp_name)
            stream_url_to_file(session, WANXIANG_BASE_ZIP_URL, base_zip_tmp, log_label="base-dicts.zip")
            base_zip_cache = zipfile.ZipFile(base_zip_tmp, "r")
        for member in base_zip_cache.namelist():
            if member.endswith("/" + fname) or member == fname:
                return base_zip_cache.read(member)
        raise FileNotFoundError(f"{fname} not found in base-dicts.zip")

    try:
        with RepoZipballCache(session, WANXIANG_DATA_REPO, WANXIANG_DATA_BRANCH) as zb:
            for spec in WANXIANG_DICTS:
                fname = spec["filename"]
                dest = dicts_dir / fname
                meta = remote_meta.get(fname, {})
                remote_sha = meta.get("sha")
                prev = wx_state.get(fname, {})

                skip, reason = should_skip_blob_update(
                    dest, prev, remote_sha, force=force, api_unavailable=(listing is None)
                )
                cuoyin_clean_ok = (fname != "cuoyin.dict.yaml") or bool(prev.get("cuoyin_cleaned"))
                if skip and file_is_already_toned(dest) and cuoyin_clean_ok:
                    LOG.info("[skip] dicts/%s is up to date (%s)", fname, reason)
                    summary[fname] = {"status": "up_to_date", "blob_sha": remote_sha or prev.get("blob_sha")}
                    continue

                if dry_run:
                    LOG.info(
                        "[dry-run] Would update dicts/%s from %s (remote sha=%s, local sha=%s)",
                        fname,
                        WANXIANG_DATA_REPO,
                        (remote_sha or "unknown")[:12],
                        (prev.get("blob_sha") or "none")[:12],
                    )
                    summary[fname] = {"status": "would_update", "blob_sha": remote_sha}
                    continue

                t0 = time.monotonic()
                LOG.info("Downloading dicts/%s from %s ...", fname, WANXIANG_DATA_REPO)
                try:
                    raw_bytes, etag = fetch_github_file_bytes(
                        session,
                        WANXIANG_DATA_REPO,
                        WANXIANG_DATA_BRANCH,
                        f"dicts/{fname}",
                        raw_url=meta.get("download_url"),
                        blob_sha=remote_sha,
                        zipball=zb,
                    )
                except Exception as exc:
                    LOG.warning("Primary fetch failed for %s (%s); trying base-dicts.zip", fname, exc)
                    raw_bytes = _fetch_from_base_zip(fname)
                    etag = None

                if not remote_sha:
                    remote_sha = git_blob_sha1(raw_bytes)
                raw_text = raw_bytes.decode("utf-8-sig")
                sha_note = f" (sha: {remote_sha[:12]})" if remote_sha else ""
                header_lines, body_lines, header_meta = normalize_dict_header(
                    raw_text,
                    filename=fname,
                    dict_name=spec["name"],
                    columns=spec["columns"],
                    upstream_comment=(
                        f"https://github.com/{WANXIANG_DATA_REPO}/blob/{WANXIANG_DATA_BRANCH}/dicts/{fname}{sha_note}"
                    ),
                    toned=True,
                )

                clean_body, san_counts = sanitize_pinyin_body(
                    body_lines,
                    strip_empty_code=True,
                    fix_weights=True,
                    fix_untoned_umlaut=True,
                    sanitize_existing_tones=True,
                )

                # Clean non-pronunciation entries from cuoyin.dict.yaml automatically
                cuoyin_clean_stats = None
                if fname == "cuoyin.dict.yaml":
                    cleaned_full, cuoyin_clean_stats = clean_cuoyin_lines(
                        header_lines + clean_body,
                        has_yaml_header=True,
                        add_cleaned_header_comment=True,
                    )
                    sep_c = cleaned_full.index("...")
                    header_lines = cleaned_full[: sep_c + 1]
                    clean_body = cleaned_full[sep_c + 1 :]

                # Annotate any untoned entries (especially cuoyin.dict.yaml)
                needs_tone = any(
                    ("\t" in l and not l.startswith("#") and not has_tone_mark(l.split("\t")[1]))
                    for l in clean_body
                )
                ann_stats: Optional[AnnotationStats] = None
                cuoyin_extra = 0
                if needs_tone and annotator is not None:
                    _ensure_annotator_loaded(annotator, session, offline=offline)
                    full_for_ann = header_lines + clean_body
                    annotated_full, ann_stats = annotator.annotate_dict_lines(
                        full_for_ann,
                        single_char_mode=False,
                        force_reannotate=False,
                    )
                    # Split back header + body for cuoyin 100%-toned pass
                    sep = annotated_full.index("...")
                    header_lines = annotated_full[: sep + 1]
                    clean_body = annotated_full[sep + 1 :]

                if fname == "cuoyin.dict.yaml":
                    if annotator is not None:
                        _ensure_annotator_loaded(annotator, session, offline=offline)
                    clean_body, cuoyin_extra = _ensure_cuoyin_100pct_toned(clean_body, annotator)

                final_text = "\n".join(header_lines + clean_body) + "\n"
                atomic_write_bytes(dest, final_text.encode("utf-8"))
                st_written = dest.stat()
                elapsed = time.monotonic() - t0

                wx_entry_state: dict[str, Any] = {
                    "source": f"{WANXIANG_DATA_REPO}/dicts/{fname}",
                    "blob_sha": remote_sha,
                    "etag": etag,
                    "version": str(header_meta.get("version", "")),
                    "size": st_written.st_size,
                    "mtime_ns": st_written.st_mtime_ns,
                    "updated_at": utc_now_iso(),
                }
                if cuoyin_clean_stats is not None:
                    wx_entry_state["cuoyin_cleaned"] = True
                    wx_entry_state["cuoyin_removed"] = cuoyin_clean_stats.removed
                wx_state[fname] = wx_entry_state
                entries = sum(1 for l in clean_body if l.strip() and not l.strip().startswith("#") and "\t" in l)
                info: dict[str, Any] = {
                    "status": "updated",
                    "blob_sha": remote_sha,
                    "entries": entries,
                    "bytes": st_written.st_size,
                    "sanitized": san_counts,
                    "cuoyin_toned_extra": cuoyin_extra,
                    "elapsed_s": round(elapsed, 2),
                }
                if cuoyin_clean_stats is not None:
                    info["cuoyin_removed"] = cuoyin_clean_stats.removed
                    info["cuoyin_removed_by_category"] = dict(cuoyin_clean_stats.removed_by_category)
                if ann_stats is not None:
                    info["annotated_untoned"] = ann_stats.exact_phrase_hits + ann_stats.dp_phrase_hits + ann_stats.char_hits
                LOG.info(
                    "[updated] dicts/%s (%d entries, %.1fs, san=%s, cuoyin_extra=%d, cuoyin_removed=%s)",
                    fname,
                    entries,
                    elapsed,
                    san_counts,
                    cuoyin_extra,
                    cuoyin_clean_stats.removed if cuoyin_clean_stats is not None else 0,
                )
                summary[fname] = info
    finally:
        if base_zip_cache is not None:
            base_zip_cache.close()
        if base_zip_tmp is not None:
            base_zip_tmp.unlink(missing_ok=True)

    return summary


def run_clean_cuoyin(
    rime_dir: Path,
    state: dict[str, Any],
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Clean non-pronunciation entries from local `dicts/cuoyin.dict.yaml` (works offline)."""
    dest = rime_dir / "dicts" / "cuoyin.dict.yaml"
    if not dest.exists():
        LOG.warning("dicts/cuoyin.dict.yaml not found; skipping --clean-cuoyin")
        return {"status": "missing"}

    before_bytes = dest.read_bytes()
    stats = clean_cuoyin_file(dest, dry_run=dry_run)

    if dry_run:
        status = "would_clean" if stats.removed > 0 else "up_to_date"
        LOG.info(
            "[dry-run] dicts/cuoyin.dict.yaml: %d -> %d entries (would remove %d: %s)",
            stats.total_before,
            stats.total_after,
            stats.removed,
            dict(stats.removed_by_category),
        )
        return {
            "status": status,
            "before": stats.total_before,
            "after": stats.total_after,
            "removed": stats.removed,
            "kept_by_category": dict(stats.kept_by_category),
            "removed_by_category": dict(stats.removed_by_category),
            "removed_words": [e.text for e in stats.removed_entries],
        }

    after_bytes = dest.read_bytes()
    changed = after_bytes != before_bytes
    st = dest.stat()
    now_iso = utc_now_iso()
    state["cuoyin_clean"] = {
        "before": stats.total_before,
        "after": stats.total_after,
        "removed": stats.removed,
        "removed_by_category": dict(stats.removed_by_category),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "updated_at": now_iso,
    }
    wx_cuoyin = state.get("wanxiang_dicts", {}).get("cuoyin.dict.yaml")
    if isinstance(wx_cuoyin, dict):
        wx_cuoyin["cuoyin_cleaned"] = True
        wx_cuoyin["size"] = st.st_size
        wx_cuoyin["mtime_ns"] = st.st_mtime_ns
        if stats.removed > 0:
            wx_cuoyin["cuoyin_removed"] = stats.removed

    status = "cleaned" if (changed or stats.removed > 0) else "up_to_date"
    LOG.info(
        "[%s] dicts/cuoyin.dict.yaml: %d -> %d entries (removed %d: %s)",
        status,
        stats.total_before,
        stats.total_after,
        stats.removed,
        dict(stats.removed_by_category),
    )
    return {
        "status": status,
        "before": stats.total_before,
        "after": stats.total_after,
        "removed": stats.removed,
        "kept_by_category": dict(stats.kept_by_category),
        "removed_by_category": dict(stats.removed_by_category),
        "removed_words": [e.text for e in stats.removed_entries],
    }


# ---------------------------------------------------------------------------
# Source 1: gaboolic/rime-frost core dicts (--frost / --dicts)
# ---------------------------------------------------------------------------
def update_frost_dicts(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    annotator: Optional[ToneAnnotator],
    *,
    apply_tones: bool = True,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch core dictionaries from gaboolic/rime-frost and apply Unicode tones."""
    dicts_dir = rime_dir / "dicts"
    dicts_state = state.setdefault("frost_dicts", {})
    summary: dict[str, dict[str, Any]] = {}

    if offline:
        LOG.warning("Skipping --frost upstream fetch in --offline mode")
        return summary

    listing = github_api_get(session, FROST_API_CONTENTS, state, "frost_cn_dicts")
    remote_meta: dict[str, dict[str, Any]] = {}
    if isinstance(listing, list):
        for item in listing:
            if isinstance(item, dict) and item.get("type") == "file" and item.get("name"):
                remote_meta[item["name"]] = item
        LOG.info("Fetched %s/cn_dicts listing (%d files)", FROST_REPO, len(remote_meta))

    # Determine which files actually need updating
    pending: list[dict[str, Any]] = []
    for spec in FROST_DICTS:
        fname = spec["filename"]
        dest = dicts_dir / fname
        meta = remote_meta.get(fname, {})
        remote_sha = meta.get("sha")
        prev = dicts_state.get(fname, {})
        skip, reason = should_skip_blob_update(
            dest, prev, remote_sha, force=force, api_unavailable=(listing is None)
        )
        if (
            skip
            and prev.get("toned") == apply_tones
            and (not apply_tones or file_is_already_toned(dest))
        ):
            LOG.info("[skip] dicts/%s is up to date (%s)", fname, reason)
            summary[fname] = {"status": "up_to_date", "blob_sha": remote_sha or prev.get("blob_sha")}
        else:
            pending.append(spec)

    if not pending:
        return summary

    if dry_run:
        for spec in pending:
            fname = spec["filename"]
            remote_sha = remote_meta.get(fname, {}).get("sha")
            prev_sha = dicts_state.get(fname, {}).get("blob_sha")
            LOG.info(
                "[dry-run] Would download dicts/%s (remote sha=%s, local sha=%s)",
                fname,
                (remote_sha or "unknown")[:12],
                (prev_sha or "none")[:12],
            )
            summary[fname] = {"status": "would_update", "blob_sha": remote_sha}
        return summary

    prefer_zip = len(pending) >= 3
    with RepoZipballCache(session, FROST_REPO, FROST_BRANCH) as zb:
        for spec in pending:
            fname = spec["filename"]
            dest = dicts_dir / fname
            meta = remote_meta.get(fname, {})
            remote_sha = meta.get("sha")
            download_url = meta.get("download_url") or f"{FROST_RAW_BASE}/{fname}"

            t0 = time.monotonic()
            LOG.info("Downloading dicts/%s from %s ...", fname, FROST_REPO)
            raw_bytes, etag = fetch_github_file_bytes(
                session,
                FROST_REPO,
                FROST_BRANCH,
                f"cn_dicts/{fname}",
                raw_url=download_url,
                blob_sha=remote_sha,
                zipball=zb,
                prefer_zipball=prefer_zip,
            )
            if not remote_sha:
                remote_sha = git_blob_sha1(raw_bytes)
            raw_text = raw_bytes.decode("utf-8-sig")

            # Safeguard for others.dict.yaml: preserve any local-only custom entries
            preserved_custom_lines: list[str] = []
            if fname == "others.dict.yaml" and dest.exists():
                local_keys = extract_dict_entry_keys(dest)
                up_keys: set[tuple[str, str]] = set()
                in_b = False
                for ul in raw_text.splitlines():
                    if not in_b:
                        if ul.strip() == "...":
                            in_b = True
                        continue
                    if not ul or ul.startswith("#"):
                        continue
                    p = ul.split("\t")
                    if len(p) >= 2:
                        up_keys.add((p[0], " ".join(normalize_base_syllable(t) for t in p[1].split())))
                only_local = local_keys - up_keys
                if only_local:
                    LOG.warning(
                        "dicts/others.dict.yaml has %d local-only entries; preserving them at EOF",
                        len(only_local),
                    )
                    in_b = False
                    for ll in dest.read_text(encoding="utf-8-sig").splitlines():
                        if not in_b:
                            if ll.strip() == "...":
                                in_b = True
                            continue
                        if not ll or ll.startswith("#"):
                            continue
                        p = ll.split("\t")
                        if len(p) >= 2:
                            k = (p[0], " ".join(normalize_base_syllable(t) for t in p[1].split()))
                            if k in only_local:
                                preserved_custom_lines.append(ll)

            sha_note = f" (sha: {remote_sha[:12]})" if remote_sha else ""
            header_lines, body_lines, header_meta = normalize_dict_header(
                raw_text,
                filename=fname,
                quote_name=spec["quote_name"],
                columns=spec["columns"],
                upstream_comment=(
                    f"https://github.com/{FROST_REPO}/blob/{FROST_BRANCH}/cn_dicts/{fname}{sha_note}"
                ),
                toned=apply_tones,
            )
            if preserved_custom_lines:
                body_lines = body_lines + ["", "# Preserved local custom entries"] + preserved_custom_lines

            ann_stats: Optional[AnnotationStats] = None
            if apply_tones and annotator is not None:
                _ensure_annotator_loaded(annotator, session, offline=offline)
                out_lines, ann_stats = annotator.annotate_dict_lines(
                    header_lines + body_lines,
                    single_char_mode=spec["single_char"],
                    force_reannotate=False,
                )
                final_text = "\n".join(out_lines) + "\n"
            else:
                final_text = "\n".join(header_lines + body_lines) + "\n"

            atomic_write_bytes(dest, final_text.encode("utf-8"))
            elapsed = time.monotonic() - t0
            st_written = dest.stat()

            dicts_state[fname] = {
                "source": f"{FROST_REPO}/cn_dicts/{fname}",
                "blob_sha": remote_sha,
                "etag": etag,
                "version": str(header_meta.get("version", "")),
                "toned": apply_tones,
                "size": st_written.st_size,
                "mtime_ns": st_written.st_mtime_ns,
                "updated_at": utc_now_iso(),
            }
            info: dict[str, Any] = {
                "status": "updated",
                "version": str(header_meta.get("version", "")),
                "blob_sha": remote_sha,
                "bytes": st_written.st_size,
                "elapsed_s": round(elapsed, 2),
            }
            if ann_stats is not None:
                info.update({
                    "entries_in": ann_stats.total_entries,
                    "exact_hits": ann_stats.exact_phrase_hits,
                    "dp_hits": ann_stats.dp_phrase_hits,
                    "char_hits": ann_stats.char_hits,
                    "single_emitted": ann_stats.single_char_emitted,
                    "preserved_untoned": ann_stats.preserved_untoned,
                    "roundtrip_fallbacks": ann_stats.roundtrip_fallbacks,
                })
            LOG.info(
                "[updated] dicts/%s (ver=%s, %.1fs): in=%s exact=%s dp=%s char=%s untoned=%s",
                fname,
                info["version"],
                elapsed,
                info.get("entries_in", "-"),
                info.get("exact_hits", "-"),
                info.get("dp_hits", "-"),
                info.get("char_hits", "-"),
                info.get("preserved_untoned", "-"),
            )
            summary[fname] = info

    return summary


# ---------------------------------------------------------------------------
# Source 2 (Task 6 U7): gaboolic/rime-frost domain cell dicts (--cell)
# ---------------------------------------------------------------------------
def update_frost_cell_dicts(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    annotator: Optional[ToneAnnotator],
    *,
    apply_tones: bool = True,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch gaboolic/rime-frost/cn_dicts_cell/*.dict.yaml -> dicts/cell/*.dict.yaml + tone-annotate."""
    cell_dir = rime_dir / "dicts" / "cell"
    cell_state = state.setdefault("frost_cell_dicts", {})
    summary: dict[str, dict[str, Any]] = {}

    if offline:
        LOG.warning("Skipping --cell upstream fetch in --offline mode")
        return summary

    listing = github_api_get(session, FROST_CELL_API_CONTENTS, state, "frost_cn_dicts_cell")
    remote_meta: dict[str, dict[str, Any]] = {}
    if isinstance(listing, list):
        for item in listing:
            if (
                isinstance(item, dict)
                and item.get("type") == "file"
                and isinstance(item.get("name"), str)
                and item["name"].endswith(".dict.yaml")
            ):
                remote_meta[item["name"]] = item
        LOG.info("Fetched %s/cn_dicts_cell listing (%d files)", FROST_REPO, len(remote_meta))

    filenames = sorted(remote_meta.keys()) if remote_meta else list(FROST_CELL_FALLBACK)
    pending: list[str] = []
    for fname in filenames:
        dest = cell_dir / fname
        meta = remote_meta.get(fname, {})
        remote_sha = meta.get("sha")
        prev = cell_state.get(fname, {})
        skip, reason = should_skip_blob_update(
            dest, prev, remote_sha, force=force, api_unavailable=(listing is None)
        )
        if (
            skip
            and prev.get("toned") == apply_tones
            and (not apply_tones or prev.get("entries", 0) == 0 or file_is_already_toned(dest))
        ):
            LOG.info("[skip] dicts/cell/%s is up to date (%s)", fname, reason)
            summary[fname] = {"status": "up_to_date", "blob_sha": remote_sha or prev.get("blob_sha")}
        else:
            pending.append(fname)

    if not pending:
        return summary

    if dry_run:
        for fname in pending:
            remote_sha = remote_meta.get(fname, {}).get("sha")
            prev_sha = cell_state.get(fname, {}).get("blob_sha")
            LOG.info(
                "[dry-run] Would download dicts/cell/%s (remote sha=%s, local sha=%s)",
                fname,
                (remote_sha or "unknown")[:12],
                (prev_sha or "none")[:12],
            )
            summary[fname] = {"status": "would_update", "blob_sha": remote_sha}
        return summary

    cell_dir.mkdir(parents=True, exist_ok=True)
    prefer_zip = len(pending) >= 3
    with RepoZipballCache(session, FROST_REPO, FROST_BRANCH) as zb:
        for fname in pending:
            dest = cell_dir / fname
            meta = remote_meta.get(fname, {})
            remote_sha = meta.get("sha")
            download_url = meta.get("download_url") or f"{FROST_CELL_RAW_BASE}/{fname}"
            dict_stem = fname.removesuffix(".dict.yaml")

            t0 = time.monotonic()
            LOG.info("Syncing dicts/cell/%s ...", fname)
            raw_bytes, etag = fetch_github_file_bytes(
                session,
                FROST_REPO,
                FROST_BRANCH,
                f"cn_dicts_cell/{fname}",
                raw_url=download_url,
                blob_sha=remote_sha,
                zipball=zb,
                prefer_zipball=prefer_zip,
            )
            if not remote_sha:
                remote_sha = git_blob_sha1(raw_bytes)
            raw_text = raw_bytes.decode("utf-8-sig")
            sha_note = f" (sha: {remote_sha[:12]})" if remote_sha else ""
            header_lines, body_lines, header_meta = normalize_dict_header(
                raw_text,
                filename=fname,
                dict_name=dict_stem,
                upstream_comment=(
                    f"https://github.com/{FROST_REPO}/blob/{FROST_BRANCH}/cn_dicts_cell/{fname}{sha_note}"
                ),
                toned=apply_tones,
            )
            clean_body, san_counts = sanitize_pinyin_body(
                body_lines,
                strip_empty_code=True,
                fix_weights=True,
                fix_untoned_umlaut=True,
                sanitize_existing_tones=True,
            )

            ann_stats: Optional[AnnotationStats] = None
            if apply_tones and annotator is not None:
                _ensure_annotator_loaded(annotator, session, offline=offline)
                out_lines, ann_stats = annotator.annotate_dict_lines(
                    header_lines + clean_body,
                    single_char_mode=False,
                    force_reannotate=False,
                )
                final_text = "\n".join(out_lines) + "\n"
            else:
                final_text = "\n".join(header_lines + clean_body) + "\n"

            atomic_write_bytes(dest, final_text.encode("utf-8"))
            st_written = dest.stat()
            elapsed = time.monotonic() - t0
            entries_cnt = ann_stats.total_entries if ann_stats is not None else sum(
                1 for l in clean_body if l.strip() and not l.strip().startswith("#") and "\t" in l
            )

            cell_state[fname] = {
                "source": f"{FROST_REPO}/cn_dicts_cell/{fname}",
                "blob_sha": remote_sha,
                "etag": etag,
                "version": str(header_meta.get("version", "")),
                "toned": apply_tones,
                "entries": entries_cnt,
                "size": st_written.st_size,
                "mtime_ns": st_written.st_mtime_ns,
                "updated_at": utc_now_iso(),
            }
            info: dict[str, Any] = {
                "status": "updated",
                "blob_sha": remote_sha,
                "entries": entries_cnt,
                "bytes": st_written.st_size,
                "elapsed_s": round(elapsed, 2),
            }
            if ann_stats is not None:
                info.update({
                    "exact_hits": ann_stats.exact_phrase_hits,
                    "dp_hits": ann_stats.dp_phrase_hits,
                    "char_hits": ann_stats.char_hits,
                    "preserved_untoned": ann_stats.preserved_untoned,
                    "roundtrip_fallbacks": ann_stats.roundtrip_fallbacks,
                })
            LOG.info(
                "[updated] dicts/cell/%s (%d entries, %.1fs): exact=%s dp=%s char=%s untoned=%s",
                fname,
                entries_cnt,
                elapsed,
                info.get("exact_hits", "-"),
                info.get("dp_hits", "-"),
                info.get("char_hits", "-"),
                info.get("preserved_untoned", "-"),
            )
            summary[fname] = info

    return summary


# ---------------------------------------------------------------------------
# Source 5: felixonmars/fcitx5-pinyin-zhwiki (--zhwiki)
# ---------------------------------------------------------------------------
def _pick_zhwiki_asset(assets: list[dict[str, Any]], prefix: str) -> tuple[Optional[dict[str, Any]], str, str]:
    """Pick the latest dated `<prefix>-YYYYMMDD.dict.yaml` (fallback `.dict` for libime).

    Returns (asset_dict, kind ['yaml'|'libime'|''], date_str).
    """
    yaml_pat = re.compile(rf"^{re.escape(prefix)}-(\d{{8}})\.dict\.yaml$")
    bin_pat = re.compile(rf"^{re.escape(prefix)}-(\d{{8}})\.dict$")

    best_yaml: tuple[str, dict[str, Any]] | None = None
    best_bin: tuple[str, dict[str, Any]] | None = None
    for a in assets:
        name = a.get("name") or ""
        m = yaml_pat.match(name)
        if m and (best_yaml is None or m.group(1) > best_yaml[0]):
            best_yaml = (m.group(1), a)
            continue
        mb = bin_pat.match(name)
        if mb and (best_bin is None or mb.group(1) > best_bin[0]):
            best_bin = (mb.group(1), a)

    if best_yaml is not None:
        return best_yaml[1], "yaml", best_yaml[0]
    if best_bin is not None:
        return best_bin[1], "libime", best_bin[0]
    return None, "", ""


def _convert_libime_bin_to_yaml_text(bin_path: Path, dict_name: str, version: str) -> str:
    """Convert a libime `.dict` binary into Rime `.dict.yaml` text via `libime_pinyindict -d`."""
    tool = shutil.which("libime_pinyindict")
    if not tool:
        raise RuntimeError("libime_pinyindict not found in PATH; cannot decode binary .dict asset")
    with tempfile.NamedTemporaryFile(prefix="rime_libime_", suffix=".txt", delete=False) as tf:
        txt_path = Path(tf.name)
    try:
        proc = subprocess.run([tool, "-d", str(bin_path), str(txt_path)], capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"libime_pinyindict -d failed ({proc.returncode}): {proc.stderr}")
        lines = [
            "# Rime dictionary",
            "# encoding: utf-8",
            "---",
            f"name: {dict_name}",
            f'version: "{version}"',
            "sort: by_weight",
            "...",
        ]
        with open(txt_path, encoding="utf-8-sig", errors="replace") as f:
            for raw in f:
                s = raw.strip()
                if not s:
                    continue
                parts = s.split()
                if len(parts) < 2:
                    continue
                word = parts[0]
                code = parts[1].replace("'", " ").strip()
                if not code:
                    continue
                lines.append(f"{word}\t{code}")
        return "\n".join(lines) + "\n"
    finally:
        txt_path.unlink(missing_ok=True)


def update_zhwiki_dicts(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    annotator: Optional[ToneAnnotator],
    *,
    apply_tones: bool = True,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, dict[str, Any]]:
    """Sync zhwiki, zhwiktionary from felixonmars/fcitx5-pinyin-zhwiki latest release."""
    dicts_dir = rime_dir / "dicts"
    zw_state = state.setdefault("zhwiki_dicts", {})
    summary: dict[str, dict[str, Any]] = {}

    if offline:
        LOG.warning("Skipping --zhwiki in --offline mode")
        return summary

    rel = github_api_get(session, ZHWIKI_RELEASE_API, state, "zhwiki_latest_release")
    if not isinstance(rel, dict):
        raise RuntimeError(f"Could not query latest release for {ZHWIKI_REPO}")

    tag = str(rel.get("tag_name") or "")
    assets = rel.get("assets") or []
    LOG.info("Latest %s release: %s (%d assets)", ZHWIKI_REPO, tag, len(assets))

    for prefix in ZHWIKI_TARGETS:
        fname = f"{prefix}.dict.yaml"
        dest = dicts_dir / fname
        asset, kind, date_ver = _pick_zhwiki_asset(assets, prefix)
        if asset is None:
            LOG.warning("No matching asset found for %s in release %s", prefix, tag)
            summary[fname] = {"status": "missing_upstream", "tag": tag}
            continue

        asset_name = str(asset["name"])
        asset_id = asset.get("id")
        asset_url = str(asset["browser_download_url"])
        asset_size = asset.get("size")
        digest = asset.get("digest") or ""
        asset_sha256 = digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else None
        prev = zw_state.get(fname, {})

        if (
            not force
            and dest.exists()
            and prev.get("tag") == tag
            and prev.get("asset_name") == asset_name
            and prev.get("asset_id") == asset_id
            and prev.get("toned") == apply_tones
            and (not apply_tones or file_is_already_toned(dest))
        ):
            LOG.info("[skip] dicts/%s is up to date (%s / %s)", fname, tag, asset_name)
            summary[fname] = {"status": "up_to_date", "tag": tag, "asset": asset_name}
            continue

        if dry_run:
            LOG.info(
                "[dry-run] Would download dicts/%s from %s/%s (%.1f MiB, kind=%s)",
                fname,
                tag,
                asset_name,
                (asset_size or 0) / (1024 * 1024),
                kind,
            )
            summary[fname] = {"status": "would_update", "tag": tag, "asset": asset_name}
            continue

        t0 = time.monotonic()
        LOG.info(
            "Downloading %s (%.1f MiB, %s) from %s ...",
            asset_name,
            (asset_size or 0) / (1024 * 1024),
            kind,
            ZHWIKI_REPO,
        )
        fd, dl_tmp_name = tempfile.mkstemp(prefix=f"rime_{prefix}_", suffix=".dl")
        os.close(fd)
        dl_tmp = Path(dl_tmp_name)
        try:
            _, dl_sha256, etag, _ = stream_url_to_file(
                session,
                asset_url,
                dl_tmp,
                expected_size=asset_size,
                expected_sha256=asset_sha256,
                log_label=asset_name,
            )
            if kind == "libime":
                raw_text = _convert_libime_bin_to_yaml_text(dl_tmp, prefix, date_ver or tag)
            else:
                raw_text = dl_tmp.read_bytes().decode("utf-8-sig")
        finally:
            dl_tmp.unlink(missing_ok=True)

        header_lines, body_lines, _ = normalize_dict_header(
            raw_text,
            filename=fname,
            dict_name=prefix,
            version=date_ver or tag,
            upstream_comment=f"https://github.com/{ZHWIKI_REPO}/releases/tag/{tag} ({asset_name})",
            toned=apply_tones,
        )
        # Strip empty codes (`--`, `——`) and upstream 0.3.1 pure-non-Han hyphen bug entries
        clean_body, san_counts = sanitize_pinyin_body(
            body_lines,
            require_han=True,
            strip_empty_code=True,
            fix_weights=True,
            fix_untoned_umlaut=True,
            drop_no_lower_pinyin=True,
        )
        del body_lines
        del raw_text

        ann_stats: Optional[AnnotationStats] = None
        if apply_tones and annotator is not None:
            _ensure_annotator_loaded(annotator, session, offline=offline)
            LOG.info("Tone-annotating dicts/%s (%d cleaned lines) ...", fname, len(clean_body))
            out_lines, ann_stats = annotator.annotate_dict_lines(
                header_lines + clean_body,
                single_char_mode=False,
                force_reannotate=False,
            )
            del clean_body
            # Write directly to tmp file to avoid holding huge joined string + bytes simultaneously
            tmp_out = dest.with_name(dest.name + ".tmp")
            try:
                with open(tmp_out, "w", encoding="utf-8", newline="\n") as f:
                    for l in out_lines:
                        f.write(l)
                        f.write("\n")
                os.replace(tmp_out, dest)
            except Exception:
                tmp_out.unlink(missing_ok=True)
                raise
            del out_lines
        else:
            tmp_out = dest.with_name(dest.name + ".tmp")
            try:
                with open(tmp_out, "w", encoding="utf-8", newline="\n") as f:
                    for l in header_lines:
                        f.write(l)
                        f.write("\n")
                    for l in clean_body:
                        f.write(l)
                        f.write("\n")
                os.replace(tmp_out, dest)
            except Exception:
                tmp_out.unlink(missing_ok=True)
                raise

        st_written = dest.stat()
        elapsed = time.monotonic() - t0
        zw_state[fname] = {
            "source": f"{ZHWIKI_REPO}/releases/{tag}/{asset_name}",
            "tag": tag,
            "version": date_ver or tag,
            "asset_name": asset_name,
            "asset_id": asset_id,
            "asset_sha256": asset_sha256 or dl_sha256,
            "etag": etag,
            "toned": apply_tones,
            "size": st_written.st_size,
            "mtime_ns": st_written.st_mtime_ns,
            "updated_at": utc_now_iso(),
        }
        info: dict[str, Any] = {
            "status": "updated",
            "tag": tag,
            "asset": asset_name,
            "version": date_ver or tag,
            "bytes": st_written.st_size,
            "sanitized": san_counts,
            "elapsed_s": round(elapsed, 2),
        }
        if ann_stats is not None:
            info.update({
                "entries_in": ann_stats.total_entries,
                "exact_hits": ann_stats.exact_phrase_hits,
                "dp_hits": ann_stats.dp_phrase_hits,
                "char_hits": ann_stats.char_hits,
                "preserved_untoned": ann_stats.preserved_untoned,
                "roundtrip_fallbacks": ann_stats.roundtrip_fallbacks,
            })
        LOG.info(
            "[updated] dicts/%s (%s/%s, %.1f MiB, %.1fs): in=%s exact=%s dp=%s char=%s untoned=%s san=%s",
            fname,
            tag,
            asset_name,
            st_written.st_size / (1024 * 1024),
            elapsed,
            info.get("entries_in", "-"),
            info.get("exact_hits", "-"),
            info.get("dp_hits", "-"),
            info.get("char_hits", "-"),
            info.get("preserved_untoned", "-"),
            san_counts,
        )
        summary[fname] = info

    return summary


# ---------------------------------------------------------------------------
# Source 6: suiginko/moetype (--moe)
# ---------------------------------------------------------------------------
def update_moe_dict(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    annotator: Optional[ToneAnnotator],
    *,
    apply_tones: bool = True,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Sync dicts/moe.dict.yaml from suiginko/moetype latest release + normalize & tone-annotate."""
    dest = rime_dir / "dicts" / "moe.dict.yaml"
    moe_state = state.get("moe", {})

    if offline:
        LOG.warning("Skipping --moe in --offline mode")
        return {"status": "offline_skipped"}

    rel = github_api_get(session, MOETYPE_RELEASE_API, state, "moetype_latest_release")
    if not isinstance(rel, dict):
        raise RuntimeError(f"Could not query latest release for {MOETYPE_REPO}")

    tag = str(rel.get("tag_name") or "")
    assets = rel.get("assets") or []

    # Prefer toned moe.dict.yaml (or tone_moe.dict.yaml) when apply_tones=True, else toneless_moe
    preferred = (
        ["moe.dict.yaml", "tone_moe.dict.yaml", "toneless_moe.dict.yaml"]
        if apply_tones
        else ["toneless_moe.dict.yaml", "moe.dict.yaml"]
    )
    chosen: Optional[dict[str, Any]] = None
    for cand in preferred:
        for a in assets:
            if a.get("name") == cand:
                chosen = a
                break
        if chosen is not None:
            break

    if chosen is None:
        raise RuntimeError(f"No suitable moe dict asset found in {MOETYPE_REPO} release {tag}")

    asset_name = str(chosen["name"])
    asset_id = chosen.get("id")
    asset_url = str(chosen["browser_download_url"])
    asset_size = chosen.get("size")
    digest = chosen.get("digest") or ""
    asset_sha256 = digest.split(":", 1)[1].lower() if digest.startswith("sha256:") else None

    if (
        not force
        and dest.exists()
        and moe_state.get("tag") == tag
        and moe_state.get("asset_name") == asset_name
        and moe_state.get("asset_id") == asset_id
        and moe_state.get("toned") == apply_tones
        and (not apply_tones or file_is_already_toned(dest))
    ):
        LOG.info("[skip] dicts/moe.dict.yaml is up to date (%s / %s)", tag, asset_name)
        return {"status": "up_to_date", "tag": tag, "asset": asset_name}

    if dry_run:
        LOG.info(
            "[dry-run] Would download dicts/moe.dict.yaml from %s/%s (%.1f MiB)",
            tag,
            asset_name,
            (asset_size or 0) / (1024 * 1024),
        )
        return {"status": "would_update", "tag": tag, "asset": asset_name}

    t0 = time.monotonic()
    LOG.info("Downloading %s (%s) from %s ...", asset_name, tag, MOETYPE_REPO)
    fd, dl_tmp_name = tempfile.mkstemp(prefix="rime_moe_", suffix=".dl")
    os.close(fd)
    dl_tmp = Path(dl_tmp_name)
    try:
        _, dl_sha256, etag, _ = stream_url_to_file(
            session,
            asset_url,
            dl_tmp,
            expected_size=asset_size,
            expected_sha256=asset_sha256,
            log_label=asset_name,
        )
        raw_text = dl_tmp.read_bytes().decode("utf-8-sig")
    finally:
        dl_tmp.unlink(missing_ok=True)

    header_lines, body_lines, header_meta = normalize_dict_header(
        raw_text,
        filename="moe.dict.yaml",
        dict_name="moe",
        upstream_comment=f"https://github.com/{MOETYPE_REPO}/releases/tag/{tag} ({asset_name})",
        toned=apply_tones,
    )
    clean_body, san_counts = sanitize_pinyin_body(
        body_lines,
        strip_empty_code=True,
        fix_weights=True,
        default_weight="100",
        fix_untoned_umlaut=True,
        sanitize_existing_tones=True,
    )

    ann_stats: Optional[AnnotationStats] = None
    if apply_tones and annotator is not None:
        _ensure_annotator_loaded(annotator, session, offline=offline)
        out_lines, ann_stats = annotator.annotate_dict_lines(
            header_lines + clean_body,
            single_char_mode=False,
            force_reannotate=False,
        )
        final_text = "\n".join(out_lines) + "\n"
    else:
        final_text = "\n".join(header_lines + clean_body) + "\n"

    atomic_write_bytes(dest, final_text.encode("utf-8"))
    st_written = dest.stat()
    elapsed = time.monotonic() - t0

    state["moe"] = {
        "source": f"{MOETYPE_REPO}/releases/{tag}/{asset_name}",
        "tag": tag,
        "version": str(header_meta.get("version", "")),
        "asset_name": asset_name,
        "asset_id": asset_id,
        "asset_sha256": asset_sha256 or dl_sha256,
        "etag": etag,
        "toned": apply_tones,
        "size": st_written.st_size,
        "mtime_ns": st_written.st_mtime_ns,
        "updated_at": utc_now_iso(),
    }
    info: dict[str, Any] = {
        "status": "updated",
        "tag": tag,
        "version": str(header_meta.get("version", "")),
        "asset": asset_name,
        "bytes": st_written.st_size,
        "sanitized": san_counts,
        "elapsed_s": round(elapsed, 2),
    }
    if ann_stats is not None:
        info.update({
            "entries_in": ann_stats.total_entries,
            "already_toned": ann_stats.already_toned,
            "exact_hits": ann_stats.exact_phrase_hits,
            "dp_hits": ann_stats.dp_phrase_hits,
            "char_hits": ann_stats.char_hits,
            "preserved_untoned": ann_stats.preserved_untoned,
            "roundtrip_fallbacks": ann_stats.roundtrip_fallbacks,
        })
    LOG.info(
        "[updated] dicts/moe.dict.yaml (%s, ver=%s, %.1fs): total=%s already=%s exact=%s dp=%s char=%s untoned=%s san=%s",
        tag,
        info["version"],
        elapsed,
        info.get("entries_in", "-"),
        info.get("already_toned", "-"),
        info.get("exact_hits", "-"),
        info.get("dp_hits", "-"),
        info.get("char_hits", "-"),
        info.get("preserved_untoned", "-"),
        san_counts,
    )
    return info


# ---------------------------------------------------------------------------
# Source 8 (Task 6 U4): mirtlecn/rime-radical-pinyin radical_pinyin.dict.yaml (--radical)
# ---------------------------------------------------------------------------
def update_radical_dict(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Sync radical_pinyin.dict.yaml (v3, Ext B–J) from mirtlecn/rime-radical-pinyin."""
    dest = rime_dir / "radical_pinyin.dict.yaml"
    rad_state = state.get("radical_pinyin", {})
    expected_source = f"{RADICAL_REPO}/{RADICAL_REL_PATH}"

    if offline:
        LOG.warning("Skipping --radical in --offline mode")
        return {"status": "offline_skipped"}

    state.get("api_cache", {}).pop("rime_ice_radical_pinyin", None)
    meta = github_api_get(session, RADICAL_API_META, state, "mirtlecn_radical_pinyin")
    remote_sha = meta.get("sha") if isinstance(meta, dict) else None
    download_url = meta.get("download_url") if isinstance(meta, dict) else None

    source_changed = bool(rad_state.get("source")) and rad_state.get("source") != expected_source
    skip, reason = should_skip_blob_update(
        dest,
        rad_state,
        remote_sha,
        force=(force or source_changed),
        api_unavailable=(meta is None),
    )
    if skip:
        LOG.info("[skip] radical_pinyin.dict.yaml is up to date (%s)", reason)
        return {"status": "up_to_date", "blob_sha": remote_sha or rad_state.get("blob_sha")}

    if dry_run:
        LOG.info(
            "[dry-run] Would update radical_pinyin.dict.yaml from %s (remote sha=%s, local sha=%s)",
            RADICAL_REPO,
            (remote_sha or "unknown")[:12],
            (rad_state.get("blob_sha") or "none")[:12],
        )
        return {"status": "would_update", "blob_sha": remote_sha}

    t0 = time.monotonic()
    LOG.info("Downloading radical_pinyin.dict.yaml from %s ...", RADICAL_REPO)
    raw_bytes, etag = fetch_github_file_bytes(
        session,
        RADICAL_REPO,
        RADICAL_BRANCH,
        RADICAL_REL_PATH,
        raw_url=download_url,
        blob_sha=remote_sha,
    )
    if not remote_sha:
        remote_sha = git_blob_sha1(raw_bytes)
    raw_text = raw_bytes.decode("utf-8-sig")
    sha_note = f" (sha: {remote_sha[:12]})" if remote_sha else ""
    header_lines, body_lines, header_meta = normalize_dict_header(
        raw_text,
        filename="radical_pinyin.dict.yaml",
        dict_name="radical_pinyin",
        upstream_comment=f"https://github.com/{RADICAL_REPO}/blob/{RADICAL_BRANCH}/{RADICAL_REL_PATH}{sha_note}",
    )
    final_text = "\n".join(header_lines + body_lines) + "\n"
    atomic_write_bytes(dest, final_text.encode("utf-8"))
    st_written = dest.stat()
    elapsed = time.monotonic() - t0
    entries = sum(1 for l in body_lines if l.strip() and not l.strip().startswith("#") and "\t" in l)

    state["radical_pinyin"] = {
        "source": f"{RADICAL_REPO}/{RADICAL_REL_PATH}",
        "blob_sha": remote_sha,
        "etag": etag,
        "version": str(header_meta.get("version", "")),
        "entries": entries,
        "size": st_written.st_size,
        "mtime_ns": st_written.st_mtime_ns,
        "updated_at": utc_now_iso(),
    }
    LOG.info(
        "[updated] radical_pinyin.dict.yaml (ver=%s, %d entries, %.1fs)",
        header_meta.get("version", ""),
        entries,
        elapsed,
    )
    return {
        "status": "updated",
        "version": str(header_meta.get("version", "")),
        "blob_sha": remote_sha,
        "entries": entries,
        "bytes": st_written.st_size,
        "elapsed_s": round(elapsed, 2),
    }


# ---------------------------------------------------------------------------
# Source 9: oniondelta/Onion_Rime_Files (--onion-dicts)
# ---------------------------------------------------------------------------
def update_onion_dicts(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, dict[str, Any]]:
    """Sync easy_en_lower, eng_chi (easy_en_lcomment), and space dicts from Onion_Rime_Files."""
    onion_state = state.setdefault("onion_dicts", {})
    summary: dict[str, dict[str, Any]] = {}

    if offline:
        LOG.warning("Skipping --onion-dicts in --offline mode")
        return summary

    listing = github_api_get(session, ONION_API_RIMEFILES, state, "onion_rimefiles")
    remote_meta: dict[str, dict[str, Any]] = {}
    if isinstance(listing, list):
        for item in listing:
            if isinstance(item, dict) and item.get("type") == "file" and item.get("name"):
                remote_meta[item["name"]] = item
        LOG.info("Fetched %s/rimefiles listing (%d files)", ONION_REPO, len(remote_meta))

    api_unavailable = listing is None
    with RepoZipballCache(session, ONION_REPO, ONION_BRANCH) as zb:
        for spec in ONION_DICTS:
            remote_name = spec["remote_name"]
            local_name = spec["local_name"]
            dict_name = spec["dict_name"]
            dest = rime_dir / local_name
            meta = remote_meta.get(remote_name, {})
            remote_sha = meta.get("sha")
            prev = onion_state.get(local_name, {})

            skip, reason = should_skip_blob_update(
                dest, prev, remote_sha, force=force, api_unavailable=api_unavailable
            )
            if skip:
                LOG.info("[skip] %s is up to date (%s)", local_name, reason)
                summary[local_name] = {"status": "up_to_date", "blob_sha": remote_sha or prev.get("blob_sha")}
                continue

            if dry_run:
                LOG.info(
                    "[dry-run] Would update %s from %s/rimefiles/%s (remote sha=%s, local sha=%s)",
                    local_name,
                    ONION_REPO,
                    remote_name,
                    (remote_sha or "unknown")[:12],
                    (prev.get("blob_sha") or "none")[:12],
                )
                summary[local_name] = {"status": "would_update", "blob_sha": remote_sha}
                continue

            t0 = time.monotonic()
            LOG.info("Downloading %s (upstream rimefiles/%s) from %s ...", local_name, remote_name, ONION_REPO)
            raw_bytes, etag = fetch_github_file_bytes(
                session,
                ONION_REPO,
                ONION_BRANCH,
                f"rimefiles/{remote_name}",
                raw_url=meta.get("download_url"),
                blob_sha=remote_sha,
                zipball=zb,
                timeout=180,
            )
            if not remote_sha:
                remote_sha = git_blob_sha1(raw_bytes)
            raw_text = raw_bytes.decode("utf-8-sig")
            sha_note = f" (sha: {remote_sha[:12]})" if remote_sha else ""
            header_lines, body_lines, header_meta = normalize_dict_header(
                raw_text,
                filename=local_name,
                dict_name=dict_name,
                upstream_comment=(
                    f"https://github.com/{ONION_REPO}/blob/{ONION_BRANCH}/rimefiles/{remote_name}{sha_note}"
                ),
            )
            # Preserve exact whitespace in space.dict.yaml (leading space IS the candidate!)
            clean_body = [l.rstrip("\r") for l in body_lines]
            final_text = "\n".join(header_lines + clean_body) + "\n"
            atomic_write_bytes(dest, final_text.encode("utf-8"))
            st_written = dest.stat()
            elapsed = time.monotonic() - t0
            entries = sum(1 for l in clean_body if l.strip() and not l.strip().startswith("#") and "\t" in l)

            onion_state[local_name] = {
                "source": f"{ONION_REPO}/rimefiles/{remote_name}",
                "blob_sha": remote_sha,
                "etag": etag,
                "version": str(header_meta.get("version", "")),
                "entries": entries,
                "size": st_written.st_size,
                "mtime_ns": st_written.st_mtime_ns,
                "updated_at": utc_now_iso(),
            }
            LOG.info(
                "[updated] %s (ver=%s, %d entries, %.1f MiB, %.1fs)",
                local_name,
                header_meta.get("version", ""),
                entries,
                st_written.st_size / (1024 * 1024),
                elapsed,
            )
            summary[local_name] = {
                "status": "updated",
                "version": str(header_meta.get("version", "")),
                "blob_sha": remote_sha,
                "entries": entries,
                "bytes": st_written.st_size,
                "elapsed_s": round(elapsed, 2),
            }

    return summary


# ---------------------------------------------------------------------------
# Source 10: lazyfoxchan/rime-jaroomaji (--jaroomaji)
# ---------------------------------------------------------------------------
def update_jaroomaji_dict(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Sync jaroomaji.kana.dict.yaml from lazyfoxchan/rime-jaroomaji."""
    dest = rime_dir / "jaroomaji.kana.dict.yaml"
    jr_state = state.get("jaroomaji", {})

    if offline:
        LOG.warning("Skipping --jaroomaji in --offline mode")
        return {"status": "offline_skipped"}

    meta = github_api_get(session, JAROOMAJI_API_META, state, "jaroomaji_kana_kigou")
    remote_sha = meta.get("sha") if isinstance(meta, dict) else None
    download_url = meta.get("download_url") if isinstance(meta, dict) else None

    skip, reason = should_skip_blob_update(
        dest, jr_state, remote_sha, force=force, api_unavailable=(meta is None)
    )
    if skip:
        LOG.info("[skip] jaroomaji.kana.dict.yaml is up to date (%s)", reason)
        return {"status": "up_to_date", "blob_sha": remote_sha or jr_state.get("blob_sha")}

    if dry_run:
        LOG.info(
            "[dry-run] Would update jaroomaji.kana.dict.yaml from %s/%s (remote sha=%s, local sha=%s)",
            JAROOMAJI_REPO,
            JAROOMAJI_REL_PATH,
            (remote_sha or "unknown")[:12],
            (jr_state.get("blob_sha") or "none")[:12],
        )
        return {"status": "would_update", "blob_sha": remote_sha}

    t0 = time.monotonic()
    LOG.info("Downloading jaroomaji.kana.dict.yaml from %s ...", JAROOMAJI_REPO)
    raw_bytes, etag = fetch_github_file_bytes(
        session,
        JAROOMAJI_REPO,
        JAROOMAJI_BRANCH,
        JAROOMAJI_REL_PATH,
        raw_url=download_url,
        blob_sha=remote_sha,
    )
    if not remote_sha:
        remote_sha = git_blob_sha1(raw_bytes)
    raw_text = raw_bytes.decode("utf-8-sig")
    sha_note = f" (sha: {remote_sha[:12]})" if remote_sha else ""
    header_lines, body_lines, header_meta = normalize_dict_header(
        raw_text,
        filename="jaroomaji.kana.dict.yaml",
        dict_name="jaroomaji.kana",
        upstream_comment=(
            f"https://github.com/{JAROOMAJI_REPO}/blob/{JAROOMAJI_BRANCH}/{JAROOMAJI_REL_PATH}{sha_note}"
        ),
    )
    final_text = "\n".join(header_lines + body_lines) + "\n"
    atomic_write_bytes(dest, final_text.encode("utf-8"))
    st_written = dest.stat()
    elapsed = time.monotonic() - t0
    entries = sum(1 for l in body_lines if l.strip() and not l.strip().startswith("#") and "\t" in l)

    state["jaroomaji"] = {
        "source": f"{JAROOMAJI_REPO}/{JAROOMAJI_REL_PATH}",
        "blob_sha": remote_sha,
        "etag": etag,
        "version": str(header_meta.get("version", "")),
        "entries": entries,
        "size": st_written.st_size,
        "mtime_ns": st_written.st_mtime_ns,
        "updated_at": utc_now_iso(),
    }
    LOG.info("[updated] jaroomaji.kana.dict.yaml (%d entries, %.1fs)", entries, elapsed)
    return {
        "status": "updated",
        "version": str(header_meta.get("version", "")),
        "blob_sha": remote_sha,
        "entries": entries,
        "bytes": st_written.st_size,
        "elapsed_s": round(elapsed, 2),
    }


# ---------------------------------------------------------------------------
# Local custom dict tone annotation (--tone-local)
# ---------------------------------------------------------------------------
def tone_local_dicts(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    annotator: ToneAnnotator,
    *,
    target_files: Optional[list[str]] = None,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, dict[str, Any]]:
    """Annotate existing local untoned dictionaries under dicts/ (or dicts/cell/)."""
    dicts_dir = rime_dir / "dicts"
    local_state = state.setdefault("local_toned", {})
    summary: dict[str, dict[str, Any]] = {}

    specs = list(LOCAL_TONE_DICTS)
    if target_files:
        wanted = set(target_files)
        specs = [
            s for s in LOCAL_TONE_DICTS
            if s["filename"] in wanted or s["filename"].removesuffix(".dict.yaml") in wanted
        ]
        known_names = {s["filename"] for s in specs} | {
            s["filename"].removesuffix(".dict.yaml") for s in specs
        }
        for tf in target_files:
            if tf not in known_names:
                fn = tf if tf.endswith(".dict.yaml") else f"{tf}.dict.yaml"
                is_single = fn in ("8105.dict.yaml", "41448.dict.yaml", "GB18030-2022.dict.yaml")
                specs.append({"filename": fn, "single_char": is_single})

    for spec in specs:
        fname = spec["filename"]
        path = dicts_dir / fname
        if not path.exists():
            LOG.warning("[missing] dicts/%s not found; skipping", fname)
            summary[fname] = {"status": "missing"}
            continue

        prev = local_state.get(fname, {})
        st = path.stat()
        if (
            not force
            and prev.get("size") == st.st_size
            and prev.get("mtime_ns") == st.st_mtime_ns
            and file_is_already_toned(path)
        ):
            LOG.info("[skip] dicts/%s already tone-annotated (unchanged)", fname)
            summary[fname] = {"status": "up_to_date"}
            continue

        _ensure_annotator_loaded(annotator, session, offline=offline)

        t0 = time.monotonic()
        LOG.info("Annotating local dicts/%s ...", fname)
        ann_stats, changed = annotator.annotate_dict_file(
            path,
            single_char_mode=spec["single_char"],
            force_reannotate=force,
            dry_run=dry_run,
        )
        elapsed = time.monotonic() - t0

        if not dry_run:
            st_after = path.stat()
            local_state[fname] = {
                "size": st_after.st_size,
                "mtime_ns": st_after.st_mtime_ns,
                "entries": ann_stats.total_entries,
                "updated_at": utc_now_iso(),
            }

        status = "would_update" if (dry_run and changed) else ("updated" if changed else "unchanged")
        info = {
            "status": status,
            "entries_in": ann_stats.total_entries,
            "already_toned": ann_stats.already_toned,
            "exact_hits": ann_stats.exact_phrase_hits,
            "dp_hits": ann_stats.dp_phrase_hits,
            "char_hits": ann_stats.char_hits,
            "single_emitted": ann_stats.single_char_emitted,
            "preserved_untoned": ann_stats.preserved_untoned,
            "no_code_lines": ann_stats.no_code_lines,
            "roundtrip_fallbacks": ann_stats.roundtrip_fallbacks,
            "elapsed_s": round(elapsed, 2),
        }
        LOG.info(
            "[%s] dicts/%s (%.1fs): total=%d already=%d exact=%d dp=%d char=%d untoned=%d no_code=%d",
            status,
            fname,
            elapsed,
            ann_stats.total_entries,
            ann_stats.already_toned,
            ann_stats.exact_phrase_hits,
            ann_stats.dp_phrase_hits,
            ann_stats.char_hits,
            ann_stats.preserved_untoned,
            ann_stats.no_code_lines,
        )
        summary[fname] = info

    return summary


# ---------------------------------------------------------------------------
# Source 3: amzxyz/RIME-LMDG grammar model (--gram)
# ---------------------------------------------------------------------------
def update_grammar_model(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Conditionally download wanxiang-lts-zh-hans.gram from amzxyz/RIME-LMDG LTS."""
    dest = rime_dir / GRAM_FILENAME
    gram_state = state.get("gram", {})

    if offline:
        LOG.warning("Skipping --gram check in --offline mode")
        return {"status": "offline_skipped", "exists": dest.exists()}

    remote_url = GRAM_FALLBACK_URL
    remote_size: Optional[int] = None
    remote_updated_at: Optional[str] = None
    remote_sha256: Optional[str] = None
    remote_etag: Optional[str] = None
    remote_asset_id: Optional[int] = None

    rel = github_api_get(session, GRAM_RELEASE_API, state, "gram_lts_release")
    if isinstance(rel, dict):
        for asset in rel.get("assets", []):
            if asset.get("name") == GRAM_FILENAME:
                remote_url = asset.get("browser_download_url") or GRAM_FALLBACK_URL
                remote_size = asset.get("size")
                remote_updated_at = asset.get("updated_at")
                remote_asset_id = asset.get("id")
                digest = asset.get("digest") or ""
                if digest.startswith("sha256:"):
                    remote_sha256 = digest.split(":", 1)[1].lower()
                break
        LOG.info(
            "RIME-LMDG LTS asset: size=%s updated_at=%s sha256=%s",
            remote_size,
            remote_updated_at,
            (remote_sha256 or "none")[:16],
        )
    else:
        LOG.warning("Release API query failed; falling back to HEAD on %s", GRAM_FALLBACK_URL)
        try:
            hr = session.head(GRAM_FALLBACK_URL, allow_redirects=True, timeout=30)
            hr.raise_for_status()
            if hr.headers.get("Content-Length"):
                try:
                    remote_size = int(hr.headers["Content-Length"])
                except ValueError:
                    remote_size = None
            remote_etag = hr.headers.get("ETag")
            remote_updated_at = hr.headers.get("Last-Modified")
            if hr.url:
                remote_url = hr.url
        except Exception as head_exc:
            LOG.warning("HEAD fallback also failed (%s)", head_exc)

    if not force and dest.exists():
        st = dest.stat()
        local_size = st.st_size
        size_matches = remote_size is not None and local_size == remote_size

        if size_matches:
            state_meta_matches = (
                (remote_sha256 and gram_state.get("sha256") == remote_sha256)
                or (not remote_sha256 and remote_etag and gram_state.get("etag") == remote_etag)
                or (
                    not remote_sha256
                    and not remote_etag
                    and remote_updated_at
                    and gram_state.get("updated_at") == remote_updated_at
                )
            )
            if (
                gram_state.get("size") == local_size
                and gram_state.get("mtime_ns") == st.st_mtime_ns
                and state_meta_matches
            ):
                LOG.info(
                    "[skip] %s is already up to date (%d bytes, updated_at=%s, sha256=%s)",
                    GRAM_FILENAME,
                    local_size,
                    remote_updated_at,
                    (gram_state.get("sha256") or "")[:16],
                )
                return {
                    "status": "up_to_date",
                    "size": local_size,
                    "updated_at": remote_updated_at,
                    "etag": remote_etag or gram_state.get("etag"),
                    "sha256": gram_state.get("sha256"),
                }

            if remote_sha256:
                LOG.info("Verifying local %s SHA-256 against remote digest ...", GRAM_FILENAME)
                local_hash = sha256_file(dest)
                if local_hash == remote_sha256:
                    state["gram"] = {
                        "asset_id": remote_asset_id,
                        "size": local_size,
                        "sha256": local_hash,
                        "updated_at": remote_updated_at,
                        "etag": gram_state.get("etag"),
                        "mtime_ns": st.st_mtime_ns,
                        "download_url": remote_url,
                        "checked_at": utc_now_iso(),
                    }
                    LOG.info("[skip] %s verified up to date via SHA-256 (%s)", GRAM_FILENAME, local_hash[:16])
                    return {
                        "status": "up_to_date",
                        "size": local_size,
                        "updated_at": remote_updated_at,
                        "sha256": local_hash,
                    }

    if dry_run:
        local_sz = dest.stat().st_size if dest.exists() else 0
        LOG.info(
            "[dry-run] Would download %s (%s -> %s bytes, updated_at=%s)",
            GRAM_FILENAME,
            local_sz,
            remote_size,
            remote_updated_at,
        )
        return {
            "status": "would_update",
            "local_size": local_sz,
            "remote_size": remote_size,
            "updated_at": remote_updated_at,
        }

    tmp = dest.with_name(dest.name + ".tmp")
    t0 = time.monotonic()
    req_headers: dict[str, str] = {}
    if not force and not remote_sha256 and gram_state.get("etag") and dest.exists():
        req_headers["If-None-Match"] = gram_state["etag"]

    LOG.info(
        "Downloading %s (%.1f MiB) from %s ...",
        GRAM_FILENAME,
        (remote_size or 0) / (1024 * 1024),
        remote_url,
    )
    try:
        status_code, computed_sha, etag, _ = stream_url_to_file(
            session,
            remote_url,
            tmp,
            expected_size=remote_size,
            expected_sha256=remote_sha256,
            headers=req_headers,
            log_label=GRAM_FILENAME,
        )
        if status_code == 304 and dest.exists():
            tmp.unlink(missing_ok=True)
            LOG.info("[skip] %s unchanged (HTTP 304 ETag)", GRAM_FILENAME)
            return {"status": "up_to_date", "size": dest.stat().st_size}

        os.replace(tmp, dest)
        st_new = dest.stat()
        elapsed = time.monotonic() - t0
        state["gram"] = {
            "asset_id": remote_asset_id,
            "size": st_new.st_size,
            "sha256": computed_sha,
            "updated_at": remote_updated_at,
            "etag": etag,
            "mtime_ns": st_new.st_mtime_ns,
            "download_url": remote_url,
            "checked_at": utc_now_iso(),
        }
        LOG.info(
            "[updated] %s (%d bytes, sha256=%s, %.1fs)",
            GRAM_FILENAME,
            st_new.st_size,
            computed_sha[:16],
            elapsed,
        )
        return {
            "status": "updated",
            "size": st_new.st_size,
            "sha256": computed_sha,
            "updated_at": remote_updated_at,
            "elapsed_s": round(elapsed, 2),
        }
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Source 7: Cangjie5_Integration conditional upstream sync + blacklist clean
# ---------------------------------------------------------------------------
def run_cangjie(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    *,
    force_upstream: bool = False,
    upstream_url: str = DEFAULT_UPSTREAM_CANGJIE_URL,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Conditionally sync cangjie5.dict.yaml from Cangjie5_Integration and blacklist-clean."""
    path = rime_dir / "cangjie5.dict.yaml"
    cj_state = state.get("cangjie", {})

    if offline:
        LOG.info("Blacklist-cleaning local cangjie5.dict.yaml (--offline mode) ...")
        stats = clean_cangjie_file(path, dry_run=dry_run)
        action = "would_clean" if dry_run else "cleaned"
        LOG.info(
            "[%s] cangjie5.dict.yaml: before=%d after=%d removed=%d invisible_stripped=%d",
            action,
            stats.total_before,
            stats.total_after,
            stats.removed,
            stats.invisible_stripped,
        )
        return {
            "status": action,
            "before": stats.total_before,
            "after": stats.total_after,
            "removed": stats.removed,
            "invisible_stripped": stats.invisible_stripped,
            "kept_by_block": dict(stats.kept_by_block),
            "removed_by_block": dict(stats.removed_by_block),
        }

    # Check upstream metadata via GitHub API (default repo) or direct URL
    remote_sha: Optional[str] = None
    download_url = upstream_url
    api_unavailable = False
    if upstream_url == DEFAULT_UPSTREAM_CANGJIE_URL:
        meta = github_api_get(session, CANGJIE_API_META, state, "cangjie5_integration")
        api_unavailable = meta is None
        if isinstance(meta, dict):
            remote_sha = meta.get("sha")
            download_url = meta.get("download_url") or upstream_url

    skip, reason = should_skip_blob_update(
        path,
        cj_state,
        remote_sha,
        force=(force or force_upstream),
        api_unavailable=api_unavailable,
    )
    if skip:
        LOG.info("[skip] cangjie5.dict.yaml is up to date (%s)", reason)
        return {"status": "up_to_date", "blob_sha": remote_sha or cj_state.get("blob_sha")}

    if dry_run:
        LOG.info(
            "[dry-run] Would download & blacklist-clean cangjie5.dict.yaml from %s (remote sha=%s, local sha=%s)",
            download_url,
            (remote_sha or "unknown")[:12],
            (cj_state.get("blob_sha") or "none")[:12],
        )
        return {"status": "would_update_upstream", "blob_sha": remote_sha}

    t0 = time.monotonic()
    LOG.info("Updating and blacklist-cleaning cangjie5.dict.yaml from %s ...", CANGJIE_REPO)
    if upstream_url == DEFAULT_UPSTREAM_CANGJIE_URL:
        raw_bytes, etag = fetch_github_file_bytes(
            session,
            CANGJIE_REPO,
            CANGJIE_BRANCH,
            CANGJIE_REL_PATH,
            raw_url=download_url,
            blob_sha=remote_sha,
        )
    else:
        resp = session.get(upstream_url, timeout=60)
        resp.raise_for_status()
        raw_bytes = resp.content
        etag = resp.headers.get("ETag")
    if not remote_sha:
        remote_sha = git_blob_sha1(raw_bytes)

    raw_text = raw_bytes.decode("utf-8-sig")
    stats = clean_and_write_cangjie_raw(
        raw_text,
        path,
        source_url=upstream_url,
        blob_sha=remote_sha,
        dry_run=False,
    )
    st_written = path.stat()
    elapsed = time.monotonic() - t0
    state["cangjie"] = {
        "source": f"{CANGJIE_REPO}/{CANGJIE_REL_PATH}",
        "blob_sha": remote_sha,
        "etag": etag,
        "before": stats.total_before,
        "after": stats.total_after,
        "removed": stats.removed,
        "size": st_written.st_size,
        "mtime_ns": st_written.st_mtime_ns,
        "updated_at": utc_now_iso(),
    }

    LOG.info(
        "[updated_upstream] cangjie5.dict.yaml (%.1fs): before=%d after=%d removed=%d invisible_stripped=%d deduped=%d",
        elapsed,
        stats.total_before,
        stats.total_after,
        stats.removed,
        stats.invisible_stripped,
        stats.deduped,
    )
    if stats.removed_by_block:
        for blk, cnt in stats.removed_by_block.most_common():
            LOG.info("  removed %-48s : %d", blk, cnt)
    return {
        "status": "updated_upstream",
        "blob_sha": remote_sha,
        "before": stats.total_before,
        "after": stats.total_after,
        "removed": stats.removed,
        "invisible_stripped": stats.invisible_stripped,
        "deduped": stats.deduped,
        "kept_by_block": dict(stats.kept_by_block),
        "removed_by_block": dict(stats.removed_by_block),
        "elapsed_s": round(elapsed, 2),
    }


# ---------------------------------------------------------------------------
# Source 12: aoguai/rime_kaomoji_dict OpenCC filter (--kaomoji)
# ---------------------------------------------------------------------------
def _kaomoji_fingerprint(file_shas: dict[str, str]) -> str:
    payload = f"v{KAOMOJI_CONVERTER_VERSION}\n" + "\n".join(
        f"{name}:{sha}" for name, sha in sorted(file_shas.items())
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _kaomoji_outputs_match_state(
    txt_path: Path,
    json_path: Path,
    tips_path: Path,
    prev: dict[str, Any],
) -> bool:
    if (prev.get("converter_version") != KAOMOJI_CONVERTER_VERSION
            or not (txt_path.exists() and json_path.exists() and tips_path.exists())):
        return False
    st_txt = txt_path.stat()
    st_json = json_path.stat()
    st_tips = tips_path.stat()
    if (
        prev.get("txt_size") == st_txt.st_size
        and prev.get("txt_mtime_ns") == st_txt.st_mtime_ns
        and prev.get("json_size") == st_json.st_size
        and prev.get("json_mtime_ns") == st_json.st_mtime_ns
        and prev.get("tips_size") == st_tips.st_size
        and prev.get("tips_mtime_ns") == st_tips.st_mtime_ns
    ):
        return True
    if prev.get("txt_sha256") and prev.get("json_sha256") and prev.get("tips_sha256"):
        return (
            sha256_file(txt_path) == prev["txt_sha256"]
            and sha256_file(json_path) == prev["json_sha256"]
            and sha256_file(tips_path) == prev["tips_sha256"]
        )
    return False


def update_kaomoji_opencc(
    rime_dir: Path,
    state: dict[str, Any],
    session: requests.Session,
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Conditionally sync OpenCC kaomoji files and lua/data/tips_kaomoji.txt."""
    opencc_dir = rime_dir / "opencc"
    txt_path = opencc_dir / "kaomoji.txt"
    json_path = opencc_dir / "kaomoji.json"
    tips_path = rime_dir / "lua/data/tips_kaomoji.txt"
    cache_dir = SCRIPT_DIR / ".cache" / "kaomoji"
    prev = state.get("kaomoji", {})

    if offline:
        sources = load_kaomoji_sources_from_dir(cache_dir) if cache_dir.is_dir() else {}
        if not sources:
            if txt_path.exists():
                tips_bytes = build_kaomoji_tips(txt_path.read_text(encoding="utf-8")).encode("utf-8")
                same = not force and tips_path.exists() and tips_path.read_bytes() == tips_bytes
                status = "up_to_date" if same else "would_update" if dry_run else "updated"
                if not same and not dry_run:
                    atomic_write_bytes(tips_path, tips_bytes)
                LOG.info("[%s] lua/data/tips_kaomoji.txt from existing opencc/kaomoji.txt", status)
                return {"status": status, "mode": "existing_opencc", "tips": tips_bytes.count(b"\n")}
            LOG.warning("Skipping --kaomoji in --offline mode (no cached data under %s)", cache_dir)
            return {
                "status": "offline_skipped",
                "txt_exists": txt_path.exists(),
                "json_exists": json_path.exists(),
            }
        kaomoji_txt, kaomoji_json, stats = build_kaomoji_opencc(sources)
        txt_bytes = kaomoji_txt.encode("utf-8")
        json_bytes = kaomoji_json.encode("utf-8")
        tips_bytes = build_kaomoji_tips(kaomoji_txt).encode("utf-8")
        already_same = (
            not force
            and txt_path.exists()
            and json_path.exists()
            and txt_path.read_bytes() == txt_bytes
            and json_path.read_bytes() == json_bytes
            and tips_path.exists()
            and tips_path.read_bytes() == tips_bytes
        )
        if already_same:
            LOG.info(
                "[skip] opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt is up to date (offline cache: %d keywords, %d kaomoji)",
                stats.unique_keywords,
                stats.total_kaomoji,
            )
            return {
                "status": "up_to_date",
                "mode": "offline_cache",
                "keywords": stats.unique_keywords,
                "total_kaomoji": stats.total_kaomoji,
                "unique_kaomoji": stats.unique_kaomoji,
            }
        if dry_run:
            LOG.info(
                "[dry-run] Would rebuild opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt from offline cache (%d keywords, %d kaomoji)",
                stats.unique_keywords,
                stats.total_kaomoji,
            )
            return {
                "status": "would_update",
                "mode": "offline_cache",
                "keywords": stats.unique_keywords,
                "total_kaomoji": stats.total_kaomoji,
                "unique_kaomoji": stats.unique_kaomoji,
            }
        t0 = time.monotonic()
        write_kaomoji_opencc(sources, opencc_dir, dry_run=False)
        elapsed = time.monotonic() - t0
        file_shas = {
            name: git_blob_sha1((cache_dir / name).read_bytes())
            for name in sorted(sources)
        }
        fp = _kaomoji_fingerprint(file_shas)
        st_txt = txt_path.stat()
        st_json = json_path.stat()
        state["kaomoji"] = {
            "source": f"{KAOMOJI_REPO}/data",
            "converter_version": KAOMOJI_CONVERTER_VERSION,
            "fingerprint": fp,
            "files": file_shas,
            "keywords": stats.unique_keywords,
            "total_kaomoji": stats.total_kaomoji,
            "unique_kaomoji": stats.unique_kaomoji,
            "en_space_kaomoji": stats.en_space_kaomoji,
            "txt_size": st_txt.st_size,
            "txt_mtime_ns": st_txt.st_mtime_ns,
            "txt_sha256": sha256_file(txt_path),
            "json_size": st_json.st_size,
            "json_mtime_ns": st_json.st_mtime_ns,
            "json_sha256": sha256_file(json_path),
            "tips_size": tips_path.stat().st_size,
            "tips_mtime_ns": tips_path.stat().st_mtime_ns,
            "tips_sha256": sha256_file(tips_path),
            "updated_at": utc_now_iso(),
        }
        LOG.info(
            "[updated] opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt from offline cache (%d keywords, %d kaomoji, %.2fs)",
            stats.unique_keywords,
            stats.total_kaomoji,
            elapsed,
        )
        return {
            "status": "updated",
            "mode": "offline_cache",
            "fingerprint": fp,
            "keywords": stats.unique_keywords,
            "total_kaomoji": stats.total_kaomoji,
            "unique_kaomoji": stats.unique_kaomoji,
            "en_space_kaomoji": stats.en_space_kaomoji,
            "elapsed_s": round(elapsed, 2),
        }

    listing = github_api_get(session, KAOMOJI_API_DATA, state, "aoguai_kaomoji_data")
    api_unavailable = listing is None
    remote_meta: dict[str, dict[str, Any]] = {}
    if isinstance(listing, list):
        for item in listing:
            if (
                isinstance(item, dict)
                and item.get("type") == "file"
                and isinstance(item.get("name"), str)
                and item["name"].endswith(".txt")
            ):
                remote_meta[item["name"]] = item
        LOG.info("Fetched %s/data listing (%d .txt files)", KAOMOJI_REPO, len(remote_meta))

    remote_shas: dict[str, str] = {
        name: str(meta["sha"])
        for name, meta in sorted(remote_meta.items())
        if meta.get("sha")
    }
    remote_fp = _kaomoji_fingerprint(remote_shas) if remote_shas else None

    if not force and _kaomoji_outputs_match_state(txt_path, json_path, tips_path, prev):
        if remote_fp and prev.get("fingerprint") == remote_fp:
            LOG.info(
                "[skip] opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt is up to date (fingerprint %s, %s keywords, %s kaomoji)",
                remote_fp[:12],
                prev.get("keywords", "?"),
                prev.get("total_kaomoji", "?"),
            )
            return {
                "status": "up_to_date",
                "fingerprint": remote_fp,
                "keywords": prev.get("keywords"),
                "total_kaomoji": prev.get("total_kaomoji"),
                "unique_kaomoji": prev.get("unique_kaomoji"),
            }
        if remote_fp is None and api_unavailable and prev.get("fingerprint"):
            LOG.info(
                "[skip] opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt is up to date (API rate-limited; local fingerprint %s unchanged)",
                str(prev["fingerprint"])[:12],
            )
            return {
                "status": "up_to_date",
                "fingerprint": prev.get("fingerprint"),
                "keywords": prev.get("keywords"),
                "total_kaomoji": prev.get("total_kaomoji"),
                "unique_kaomoji": prev.get("unique_kaomoji"),
            }

    target_files = sorted(remote_meta.keys()) if remote_meta else list(KAOMOJI_FALLBACK_FILES)
    if dry_run:
        LOG.info(
            "[dry-run] Would sync %d files from %s/data -> opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt (remote fp=%s, local fp=%s)",
            len(target_files),
            KAOMOJI_REPO,
            (remote_fp or "unknown")[:12],
            (prev.get("fingerprint") or "none")[:12],
        )
        return {
            "status": "would_update",
            "fingerprint": remote_fp,
            "files": target_files,
        }

    t0 = time.monotonic()
    LOG.info("Downloading %d kaomoji source files from %s/data ...", len(target_files), KAOMOJI_REPO)
    sources: dict[str, str] = {}
    actual_shas: dict[str, str] = {}
    cache_dir.mkdir(parents=True, exist_ok=True)
    with RepoZipballCache(session, KAOMOJI_REPO, KAOMOJI_BRANCH) as zb:
        for fname in target_files:
            meta = remote_meta.get(fname, {})
            blob_sha = meta.get("sha")
            raw_bytes, _ = fetch_github_file_bytes(
                session,
                KAOMOJI_REPO,
                KAOMOJI_BRANCH,
                f"data/{fname}",
                raw_url=meta.get("download_url"),
                blob_sha=blob_sha,
                zipball=zb,
                timeout=60,
            )
            actual_shas[fname] = blob_sha or git_blob_sha1(raw_bytes)
            atomic_write_bytes(cache_dir / fname, raw_bytes)
            sources[fname] = raw_bytes.decode("utf-8-sig")

    _, _, stats = write_kaomoji_opencc(sources, opencc_dir, dry_run=False)
    fp = _kaomoji_fingerprint(actual_shas)
    st_txt = txt_path.stat()
    st_json = json_path.stat()
    txt_sha = sha256_file(txt_path)
    json_sha = sha256_file(json_path)
    elapsed = time.monotonic() - t0

    state["kaomoji"] = {
        "source": f"{KAOMOJI_REPO}/data",
        "converter_version": KAOMOJI_CONVERTER_VERSION,
        "fingerprint": fp,
        "files": actual_shas,
        "keywords": stats.unique_keywords,
        "total_kaomoji": stats.total_kaomoji,
        "unique_kaomoji": stats.unique_kaomoji,
        "en_space_kaomoji": stats.en_space_kaomoji,
        "txt_size": st_txt.st_size,
        "txt_mtime_ns": st_txt.st_mtime_ns,
        "txt_sha256": txt_sha,
        "json_size": st_json.st_size,
        "json_mtime_ns": st_json.st_mtime_ns,
        "json_sha256": json_sha,
        "tips_size": tips_path.stat().st_size,
        "tips_mtime_ns": tips_path.stat().st_mtime_ns,
        "tips_sha256": sha256_file(tips_path),
        "updated_at": utc_now_iso(),
    }
    LOG.info(
        "[updated] opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt (%d keywords, %d kaomoji, %d unique, %d with U+2002, %.2fs)",
        stats.unique_keywords,
        stats.total_kaomoji,
        stats.unique_kaomoji,
        stats.en_space_kaomoji,
        elapsed,
    )
    return {
        "status": "updated",
        "fingerprint": fp,
        "files": actual_shas,
        "keywords": stats.unique_keywords,
        "total_kaomoji": stats.total_kaomoji,
        "unique_kaomoji": stats.unique_kaomoji,
        "en_space_kaomoji": stats.en_space_kaomoji,
        "txt_bytes": st_txt.st_size,
        "json_bytes": st_json.st_size,
        "elapsed_s": round(elapsed, 2),
    }


# ---------------------------------------------------------------------------
# Opt-in MediaWiki dictionary scrapers (--scrape-*)
# ---------------------------------------------------------------------------
def run_wiki_scraper(
    module_name: str,
    rime_dir: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    offline: bool = False,
) -> dict[str, Any]:
    """Invoke `run_scrape(rime_dir, dry_run=..., force=...)` on a scraper module."""
    mod = importlib.import_module(module_name)
    fn = getattr(mod, "run_scrape")
    kwargs: dict[str, Any] = {"dry_run": dry_run, "force": force}
    sig = inspect.signature(fn)
    if "offline" in sig.parameters:
        kwargs["offline"] = offline
    LOG.info("Running wiki scraper %s.run_scrape(dry_run=%s, force=%s) ...", module_name, dry_run, force)
    return fn(rime_dir, **kwargs)


# ---------------------------------------------------------------------------
# Optional Rime deployment (--deploy)
# ---------------------------------------------------------------------------
def run_deploy(rime_dir: Path, *, dry_run: bool = False) -> dict[str, Any]:
    cmd = ["rime_deployer", "--build", str(rime_dir), RIME_SHARED_DATA_DIR]
    if dry_run:
        LOG.info("[dry-run] Would run: %s", " ".join(cmd))
        return {"status": "would_deploy", "cmd": cmd}
    LOG.info("Running: %s", " ".join(cmd))
    t0 = time.monotonic()
    proc = subprocess.run(cmd, capture_output=True, text=True)
    elapsed = time.monotonic() - t0
    if proc.returncode != 0:
        LOG.error("rime_deployer failed (exit %d):\n%s\n%s", proc.returncode, proc.stdout, proc.stderr)
        raise RuntimeError(f"rime_deployer exited with code {proc.returncode}")
    LOG.info("[deployed] rime_deployer succeeded in %.1fs", elapsed)
    return {"status": "deployed", "returncode": proc.returncode, "elapsed_s": round(elapsed, 2)}


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="update_rime.py",
        description=(
            "Update ALL external rime_sleet dictionaries (rime-frost core & cell, Wanxiang "
            "duoyin/cuoyin/shici & grammar model, zhwiki/zhwiktionary, moetype, "
            "Cangjie5_Integration, mirtlecn/rime-radical-pinyin, Onion_Rime_Files English/space, "
            "jaroomaji kana), annotate Unicode tones, clean cuoyin non-pronunciation entries, "
            "and blacklist-clean cangjie5."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  ./scripts/update_rime.py --all\n"
            "  ./scripts/update_rime.py --all --dry-run\n"
            "  ./scripts/update_rime.py --clean-cuoyin --dry-run\n"
            "  ./scripts/update_rime.py --cell --radical --onion-dicts --jaroomaji\n"
            "  ./scripts/update_rime.py --wanxiang-dicts --zhwiki --moe --cangjie\n"
            "  ./scripts/update_rime.py --tone-local --local-files custom touhou --offline\n"
            "  ./scripts/update_rime.py --scrape-minecraft --scrape-pokemon --dry-run\n"
            "  ./scripts/update_rime.py --scrape-all\n"
        ),
    )
    p.add_argument(
        "--all",
        action="store_true",
        help="Run ALL external dictionary syncs, cuoyin cleaning, local tone annotation, Cangjie5 update+clean, and grammar model sync",
    )
    p.add_argument(
        "--frost",
        "--dicts",
        dest="frost",
        action="store_true",
        help="Sync core dicts from gaboolic/rime-frost (cn_dicts/) and auto-add Unicode tones",
    )
    p.add_argument(
        "--cell",
        action="store_true",
        help="Sync domain cell dicts from gaboolic/rime-frost (cn_dicts_cell/ -> dicts/cell/) and auto-add Unicode tones",
    )
    p.add_argument(
        "--wanxiang-dicts",
        action="store_true",
        help="Sync duoyin, cuoyin, shici from amzxyz/rime-wanxiang-data (clean headers, cuoyin cleaned, 100%% toned)",
    )
    p.add_argument(
        "--clean-cuoyin",
        action="store_true",
        help="Clean non-pronunciation entries from dicts/cuoyin.dict.yaml via scripts/cuoyin_cleaner.py (auto-runs in --wanxiang-dicts and --all)",
    )
    p.add_argument(
        "--zhwiki",
        action="store_true",
        help="Sync zhwiki, zhwiktionary from felixonmars/fcitx5-pinyin-zhwiki latest release + tone-annotate",
    )
    p.add_argument(
        "--moe",
        action="store_true",
        help="Sync dicts/moe.dict.yaml from suiginko/moetype latest release + normalize & tone-annotate",
    )
    p.add_argument(
        "--radical",
        action="store_true",
        help="Sync radical_pinyin.dict.yaml (v3, Ext B–J) from mirtlecn/rime-radical-pinyin",
    )
    p.add_argument(
        "--onion-dicts",
        action="store_true",
        help="Sync easy_en_lower.dict.yaml, eng_chi.dict.yaml, and space.dict.yaml from oniondelta/Onion_Rime_Files",
    )
    p.add_argument(
        "--jaroomaji",
        action="store_true",
        help="Sync jaroomaji.kana.dict.yaml from lazyfoxchan/rime-jaroomaji",
    )
    p.add_argument(
        "--kaomoji",
        action="store_true",
        help="Sync aoguai/rime_kaomoji_dict and generate opencc/kaomoji.{txt,json} + lua/data/tips_kaomoji.txt (U+2002 sanitized)",
    )
    p.add_argument(
        "--gram",
        action="store_true",
        help="Conditionally update wanxiang-lts-zh-hans.gram from amzxyz/RIME-LMDG LTS release",
    )
    p.add_argument(
        "--cangjie",
        action="store_true",
        help="Conditionally sync cangjie5.dict.yaml from Cangjie5_Integration (or clean local in --offline) + Unicode block blacklist clean",
    )
    p.add_argument(
        "--update-cangjie",
        action="store_true",
        help="Force download upstream Cangjie5_Integration table and apply Unicode block blacklist cleaning",
    )
    p.add_argument(
        "--cangjie-url",
        default=DEFAULT_UPSTREAM_CANGJIE_URL,
        help="Override upstream URL for --cangjie / --update-cangjie",
    )
    p.add_argument(
        "--tone-local",
        action="store_true",
        help="Add Unicode tones to local custom dicts (custom, touhou, minecraft, pokemon, or --local-files)",
    )
    p.add_argument(
        "--scrape-touhou",
        action="store_true",
        help="Run THBWiki scraper (scripts/scrape_touhou.py) to regenerate dicts/touhou*.dict.yaml (not part of --all)",
    )
    p.add_argument(
        "--scrape-minecraft",
        action="store_true",
        help="Run zh.minecraft.wiki scraper (scripts/scrape_minecraft.py) to regenerate dicts/minecraft.dict.yaml (not part of --all)",
    )
    p.add_argument(
        "--scrape-pokemon",
        action="store_true",
        help="Run wiki.52poke.com scraper (scripts/scrape_pokemon.py) to regenerate dicts/pokemon.dict.yaml (not part of --all)",
    )
    p.add_argument(
        "--scrape-all",
        action="store_true",
        help="Run all wiki scrapers (--scrape-touhou, --scrape-minecraft, --scrape-pokemon; separate from --all)",
    )
    p.add_argument(
        "--local-files",
        nargs="+",
        metavar="DICT",
        help="Restrict --tone-local to specific dict names (e.g. custom touhou)",
    )
    p.add_argument(
        "--no-tone",
        action="store_true",
        help="Skip tone annotation during --frost / --cell / --zhwiki / --moe",
    )
    p.add_argument(
        "--deploy",
        action="store_true",
        help="Run rime_deployer --build after updates",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview actions without modifying any dictionary, grammar, or state files",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="Force re-downloading and re-annotating even when up to date",
    )
    p.add_argument(
        "--offline",
        action="store_true",
        help="Do not make network requests (use local scripts/.cache/ only)",
    )
    p.add_argument(
        "--refresh-tone-cache",
        action="store_true",
        help="Force refresh cached tone reference tables under scripts/.cache/tone_refs/",
    )
    p.add_argument(
        "--rime-dir",
        type=Path,
        default=SCRIPT_DIR.parent,
        help="Path to Rime user directory (default: %(default)s)",
    )
    p.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose debug logging",
    )
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.all:
        args.wanxiang_dicts = True
        args.clean_cuoyin = True
        args.frost = True
        args.cell = True
        args.zhwiki = True
        args.moe = True
        args.tone_local = True
        args.radical = True
        args.onion_dicts = True
        args.jaroomaji = True
        args.kaomoji = True
        args.cangjie = True
        args.gram = True

    if args.scrape_all:
        args.scrape_touhou = True
        args.scrape_minecraft = True
        args.scrape_pokemon = True

    if not any([
        args.wanxiang_dicts,
        args.clean_cuoyin,
        args.frost,
        args.cell,
        args.zhwiki,
        args.moe,
        args.tone_local,
        args.radical,
        args.onion_dicts,
        args.jaroomaji,
        args.kaomoji,
        args.cangjie,
        args.update_cangjie,
        args.gram,
        args.scrape_touhou,
        args.scrape_minecraft,
        args.scrape_pokemon,
        args.deploy,
        args.refresh_tone_cache,
    ]):
        parser.print_help()
        return 0

    rime_dir = args.rime_dir.resolve()
    state_path = SCRIPT_DIR / ".update_state.json"
    cache_dir = SCRIPT_DIR / ".cache" / "tone_refs"
    state = load_state(state_path)
    session = make_session()

    need_annotator = (
        args.wanxiang_dicts
        or (args.frost and not args.no_tone)
        or (args.cell and not args.no_tone)
        or (args.zhwiki and not args.no_tone)
        or (args.moe and not args.no_tone)
        or args.tone_local
        or args.refresh_tone_cache
    )
    annotator = ToneAnnotator(cache_dir=cache_dir, local_dicts_dir=rime_dir / "dicts") if need_annotator else None

    if args.refresh_tone_cache and annotator is not None and not args.offline:
        annotator.ensure_cache(session=session, force_refresh=True)

    results: dict[str, Any] = {}

    def _checkpoint() -> None:
        if not args.dry_run:
            save_state(state_path, state)

    # 1. Update Wanxiang Tier-1 toned dicts first so downstream tone annotation uses latest duoyin/shici/cuoyin
    if args.wanxiang_dicts:
        results["wanxiang_dicts"] = update_wanxiang_dicts(
            rime_dir,
            state,
            session,
            annotator,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()
        # Reload annotator if Wanxiang Tier-1 dicts changed after it was already loaded
        if annotator is not None and annotator._loaded and any(
            v.get("status") == "updated" for v in results["wanxiang_dicts"].values()
        ):
            annotator._loaded = False

    if args.clean_cuoyin:
        results["clean_cuoyin"] = run_clean_cuoyin(
            rime_dir,
            state,
            dry_run=args.dry_run,
        )
        _checkpoint()

    if args.frost:
        results["frost"] = update_frost_dicts(
            rime_dir,
            state,
            session,
            annotator,
            apply_tones=not args.no_tone,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.cell:
        results["cell"] = update_frost_cell_dicts(
            rime_dir,
            state,
            session,
            annotator,
            apply_tones=not args.no_tone,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.zhwiki:
        results["zhwiki"] = update_zhwiki_dicts(
            rime_dir,
            state,
            session,
            annotator,
            apply_tones=not args.no_tone,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.moe:
        results["moe"] = update_moe_dict(
            rime_dir,
            state,
            session,
            annotator,
            apply_tones=not args.no_tone,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.tone_local and annotator is not None:
        results["tone_local"] = tone_local_dicts(
            rime_dir,
            state,
            session,
            annotator,
            target_files=args.local_files,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.radical:
        results["radical"] = update_radical_dict(
            rime_dir,
            state,
            session,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.onion_dicts:
        results["onion_dicts"] = update_onion_dicts(
            rime_dir,
            state,
            session,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.jaroomaji:
        results["jaroomaji"] = update_jaroomaji_dict(
            rime_dir,
            state,
            session,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.kaomoji:
        results["kaomoji"] = update_kaomoji_opencc(
            rime_dir,
            state,
            session,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.cangjie or args.update_cangjie:
        results["cangjie"] = run_cangjie(
            rime_dir,
            state,
            session,
            force_upstream=args.update_cangjie,
            upstream_url=args.cangjie_url,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.gram:
        results["gram"] = update_grammar_model(
            rime_dir,
            state,
            session,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )
        _checkpoint()

    if args.scrape_touhou:
        results["scrape_touhou"] = run_wiki_scraper(
            "scrape_touhou",
            rime_dir,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )

    if args.scrape_minecraft:
        results["scrape_minecraft"] = run_wiki_scraper(
            "scrape_minecraft",
            rime_dir,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )

    if args.scrape_pokemon:
        results["scrape_pokemon"] = run_wiki_scraper(
            "scrape_pokemon",
            rime_dir,
            dry_run=args.dry_run,
            force=args.force,
            offline=args.offline,
        )

    if args.deploy:
        results["deploy"] = run_deploy(rime_dir, dry_run=args.dry_run)

    LOG.info("=== Summary ===")
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
