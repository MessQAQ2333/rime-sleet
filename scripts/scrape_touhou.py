#!/usr/bin/env python3
"""THBWiki (https://thwiki.cc) scraper & Rime dictionary builder for Touhou Project.

Generates TWO clean, UTF-8 LF, Unicode-tone-annotated Rime dictionaries:
  1. `dicts/touhou.dict.yaml` (active dict imported by `rime_sleet.dict.yaml`):
     Complete official Touhou Project coverage (TH01-TH20 including TH20
     《东方锦上京》, Windows & PC-98 characters + titles, official music albums &
     tracks, official books, spell cards, skills, incidents, locations, items,
     species, terms) + curated high-notability doujin/fandom entries (CPs, fan
     characters, circles, doujin works, groups, memes, events, tools).
  2. `dicts/touhou_full.dict.yaml` (unfiltered archive for manual curation; NOT
     imported by `rime_sleet.dict.yaml`):
     Complete official sections + complete unfiltered scrape of all remaining
     doujin/fandom sections.

Conventions preserved from original `dicts/touhou.dict.yaml` by MessQAQ2333:
  - Simplified Chinese + Japanese original paired sharing the Chinese pinyin
    code, auto-deduplicated whenever CN == JP.
  - English words in spell cards/titles kept verbatim in lowercase ASCII code
    (e.g. `暗符「Demarcation」` -> `àn fú demarcation`).
  - All Chinese syllables annotated with standard Unicode tone diacritics via
    `scripts/tone_annotator.py` cached tables (0 round-trip errors under
    `tone_strip_algebra`) plus a Touhou reading override table for notorious
    polyphones and rare kanji.
  - Thoughtful tiered weights with an everyday-word weight guard (reading
    `dicts/base.dict.yaml` & `dicts/8105.dict.yaml`) so generic common Chinese
    words (`中国`, `老鼠`, `橙`, `威严`, `幽灵`, `河童`, `妖精`, etc.) never
    hijack normal typing.

Module API (used by `scripts/update_rime.py`):
    run_scrape(rime_dir: Path, dry_run: bool = False, force: bool = False) -> dict
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import logging
import os
import re
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

import requests
import yaml
from bs4 import BeautifulSoup

# Allow importing sibling scripts/tone_annotator.py regardless of CWD
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from tone_annotator import (  # noqa: E402
    NEUTRAL_OK_SYLLABLES,
    ToneAnnotator,
    VALID_TONED_SYLLABLE_RE,
    has_tone_mark,
    is_han_char,
    normalize_base_syllable,
    sanitize_toned_syllable,
    strip_tones,
    verify_roundtrip,
)

try:
    import opencc as _opencc  # type: ignore
except ImportError:
    _opencc = None

LOG = logging.getLogger("scrape_touhou")

API_URL = "https://thwiki.cc/api.php"
USER_AGENT = "RimeSleetDictBot/1.0 (https://github.com/MessQAQ2333/rime-sleet)"

# ---------------------------------------------------------------------------
# Weight Tiers (aligned with core dicts & everyday-word guard)
# ---------------------------------------------------------------------------
W_CORE_CN = 360           # Iconic Touhou core terms (东方Project, 幻想乡, 上海爱丽丝幻乐团)
W_CORE_ALT = 240          # Secondary core aliases / romaji triggers
W_GAME_CN = 420           # Official game full CN title (东方红魔乡, 东方锦上京)
W_GAME_SHORT_CN = 360     # Official game short CN title (红魔乡, 锦上京)
W_GAME_JP = 210           # Official game JP title (東方紅魔郷, 東方錦上京)
W_GAME_FULL_JP = 150      # Official game JP title with subtitle
W_CHAR_CN = 220           # Official Windows character full CN name (博丽灵梦)
W_CHAR_SHORT_CN = 180     # Official character short CN name (灵梦, 魔理沙)
W_CHAR_PC98_CN = 160      # Official PC-98 character CN name (神绮, 魅魔, 玄爷)
W_CHAR_JP = 110           # Official character JP name (博麗霊夢)
W_CHAR_ALIAS = 70         # Official character fandom alias (红白巫女, PAD长)
W_TITLE_CN = 80           # Official character title CN (乐园的可爱巫女)
W_TITLE_JP = 60           # Official character title JP (楽園の素敵な巫女)
W_BOOK_CN = 120           # Official publication CN (东方求闻史纪, 东方铃奈庵)
W_BOOK_JP = 80            # Official publication JP
W_MUSIC_ALBUM_CN = 110    # Official music CD album CN (蓬莱人形, 莲台野夜行)
W_MUSIC_ALBUM_JP = 75     # Official music CD album JP
W_MUSIC_TRACK_CN = 85     # Official BGM track CN (二色莲花蝶, 少女绮想曲)
W_MUSIC_TRACK_JP = 60     # Official BGM track JP
W_INCIDENT_CN = 120       # Official incident CN (红雾异变, 春雪异变)
W_INCIDENT_JP = 80        # Official incident JP
W_LOCATION_CN = 100       # Official location CN (博丽神社, 红魔馆, 魔法森林)
W_LOCATION_JP = 70        # Official location JP
W_ITEM_CN = 90            # Official item CN (阴阳玉, 迷你八卦炉, 白楼剑)
W_ITEM_JP = 65            # Official item JP
W_SPECIES_CN = 80         # Distinctive species CN (付丧神, 骚灵, 八百万之神)
W_SPECIES_JP = 60         # Distinctive species JP
W_TERM_CN = 80            # Official & STG/FTG terms (符卡规则, 擦弹, 博丽大结界)
W_TERM_JP = 60
W_SPELL_CN = 40           # Spell card CN (灵符「梦想封印」)
W_SPELL_JP = 30           # Spell card JP (霊符「夢想封印」)
W_SKILL_CN = 35           # Character skill CN (人形操创, 博丽护符)
W_SKILL_JP = 25           # Character skill JP (人形操創)
W_GROUP_CN = 50           # Official/canonical group CN (普莉兹姆利巴乐团, 光之三妖精)
W_GROUP_JP = 35           # Official/canonical group JP
W_DOUJIN_HOT_CN = 45      # High-notability doujin/CP/meme/event/tool CN (active)
W_DOUJIN_HOT_JP = 30      # High-notability doujin JP (active)
W_DOUJIN_FULL_CN = 18     # Unfiltered tail entry in touhou_full.dict.yaml
W_DOUJIN_FULL_JP = 12     # Unfiltered tail JP entry in touhou_full.dict.yaml

# ---------------------------------------------------------------------------
# Everyday Common Words Guard (NEVER allowed to overpower normal typing!)
# ---------------------------------------------------------------------------
EVERYDAY_COMMON_WORDS: frozenset[str] = frozenset({
    # Explicitly called out in user requirements + existing touhou.dict.yaml offenders
    "中国", "老鼠", "橙", "威严", "胃炎", "幽灵", "河童", "妖精", "妖怪",
    "白", "黑", "红", "天狗", "人偶", "人类", "恶魔", "魔女", "黑白", "红白",
    "大小姐", "二小姐", "二妹", "雪", "舞", "鬼", "龙", "龟", "乌龟", "胡桃",
    "吸血鬼", "仙人", "死神", "神明", "神灵", "亡灵", "怨灵", "天人", "兽人",
    "外来人", "地狱", "冥界", "天界", "圣域", "神道教", "道教", "佛教",
    "弹幕", "疯狂", "信仰", "警察", "教授", "草莓", "门卫", "横纲", "沙沙",
    "莎莎", "大酱", "梅莉", "轮椅", "市场", "石油", "啤酒", "勺子", "吃货",
    "帽子", "红茶", "核爆", "城管", "笨蛋", "同人", "漫画", "小说", "周边",
    "音乐", "软件", "视频", "活动", "展会", "神社", "森林", "月亮", "太阳",
    "春天", "冬天", "结界", "魔法", "时间", "世界", "幻想", "境界", "污秽",
    "神隐", "激光", "炸弹", "录像", "练习", "工具", "大圣", "埃及", "青蛙",
    "蝴蝶", "兔子", "老虎", "狐狸", "乌鸦", "人鱼", "狼人", "天使", "恶灵",
    "公主", "女王", "骑士", "巫女", "女仆", "博士", "老师", "学生", "神主",
    "白百合", "无节操", "决死", "全避", "异变", "式神", "魔导书", "八卦炉",
    "旧都", "彼岸", "人里", "外星人", "大图书馆", "图书馆", "梦境", "梦想",
    "奇迹", "永恒", "永远", "乐园", "花园", "花田", "墓地", "山谷", "瀑布",
    "洞窟", "火山", "大海", "天空", "宇宙", "月球", "地球", "太阳系",
    "魔法师", "魔术师", "女仆长", "机器人", "大小", "前后", "左右", "上下",
    "东西", "南北", "春秋", "冬夏", "风神", "雷神", "水神", "火神", "山神",
    "海神", "战神", "酒神", "花神", "月神", "死后", "轮回", "重生", "复活",
    "觉醒", "进化", "退化", "变化", "融合", "分裂", "复制", "转移", "召唤",
    "封印", "解放", "破坏", "创造", "守护", "反击", "突击", "防御", "攻击",
    "陷阱", "起浪", "唤风", "星落", "残机", "道中", "关底", "收点", "擦弹",
    "弹幕狂", "人妖", "神签", "风铃", "雨伞", "扇子", "镜子", "剑", "刀",
    "枪", "弓", "箭", "杖", "盾", "锤", "钟", "鼓", "笛", "琴", "书", "画",
    "茶", "酒", "饭", "菜", "花", "草", "树", "木", "石", "水", "火", "风",
    "雷", "冰", "雾", "云", "雨", "霜", "露", "星", "月", "日", "光", "暗",
    "影", "魂", "魄", "灵", "神", "魔", "妖", "仙", "佛", "道", "儒", "法",
    "术", "器", "物", "事", "人", "家", "国", "城", "村", "镇", "乡", "都",
    "山", "川", "河", "湖", "海", "岛", "林", "田", "园", "庭", "院", "馆",
    "堂", "庙", "寺", "庵", "楼", "阁", "亭", "塔", "桥", "路", "道", "门",
    "窗", "墙", "屋", "房", "室", "殿", "宫", "府", "邸", "店", "铺", "坊",
    "街", "巷", "市", "集", "场", "台", "坛", "社", "会", "团", "组", "队",
    "帮", "派", "宗", "教", "门", "系", "类", "种", "族", "群", "部", "军",
    "红魔", "幽冥", "竹林", "冰精", "冰块", "日光", "月光", "星光", "阳光",
    "黑暗", "光明", "火焰", "寒冰", "暴风", "雷电", "地震", "海啸", "陨石",
    "核弹", "导弹", "鱼雷", "战车", "飞船", "宝船", "方舟", "列车", "新干线",
    "广播", "新闻", "报纸", "杂志", "书籍", "漫画书", "小说集", "设定集",
    "音乐会", "演唱会", "交响乐", "摇滚乐", "电子乐", "纯音乐", "手书",
    "东方风", "街机风", "街机", "故事模式", "练习模式", "联网", "联机",
    "黑市", "圣地", "金字塔", "迷宫", "遗迹", "古迹", "废墟", "神社",
    "二设", "一设", "厨", "黑", "粉", "坑", "梗", "梗图", "表情包",
    "紫妈", "花妈", "红白", "黑白", "后宫王", "摩托车", "阴谋论",
})

# Distinctively Touhou terms exempt from `base.dict.yaml` weight downgrade
TOUHOU_PROTECTED_TERMS: frozenset[str] = frozenset({
    "东方", "车万", "博丽", "灵梦", "魔理沙", "幻想乡",
    "红魔乡", "妖妖梦", "永夜抄", "花映塚", "风神录", "地灵殿", "星莲船",
    "神灵庙", "辉针城", "绀珠传", "天空璋", "鬼形兽", "虹龙洞", "兽王园",
    "锦上京", "萃梦想", "文花帖", "绯想天", "非想天则", "心绮楼", "深秘录",
    "凭依华", "刚欲异闻", "灵异传", "封魔录", "梦时空", "怪绮谈",
    "秘封", "例大祭", "符卡", "红魔馆", "白玉楼", "永远亭", "守矢神社",
    "命莲寺", "香霖堂", "铃奈庵", "琪露诺", "帕秋莉", "咲夜", "蕾米",
    "芙兰", "妖梦", "幽幽子", "早苗", "萃香", "永琳", "辉夜", "妹红",
    "小町", "映姬", "荷取", "天子", "衣玖", "阿燐", "阿空", "小伞",
    "白莲", "神子", "正邪", "探女", "隐岐奈", "袿姬", "尤魔", "千亦",
    "残无", "阿求", "华扇", "小铃", "美宵", "瑞灵", "莲子", "神绮",
    "玄爷", "油库里", "弹幕风", "爱丽丝", "露米娅", "铃仙", "八云紫",
    "八云蓝", "八云橙", "灵魔", "觉恋", "秘封组", "红魔组", "咏唱组",
    "幽冥组", "结界组", "竹林组", "不死组", "凋叶棕", "幽闭星光",
    "满福神社", "舞风", "豚乙女", "森罗万象", "魂音泉", "岸田教团",
    "上海人形", "蓬莱人形", "梦违科学世纪", "莲台野夜行", "卯酉东海道",
    "大空魔术", "伊奘诺物质", "鸟船遗迹", "燕石博物志", "旧约酒馆",
    "七夕坂梦幻能", "灵长新益京", "求闻史纪", "求闻口授", "茨歌仙",
    "醉蝶华", "智灵奇传", "儚月抄", "三月精", "幻存神签", "人妖名鉴",
    "红雾异变", "春雪异变", "永夜异变", "花之异变", "雾之异变",
})

# ---------------------------------------------------------------------------
# Authoritative Touhou Reading Overrides (longest-match-first before DP)
# Solves notorious Touhou polyphones, rare kanji, and community readings!
# ---------------------------------------------------------------------------
TOUHOU_READING_OVERRIDES: dict[str, str] = {
    # Core & Games
    "博丽灵梦": "bó lì líng mèng",
    "博丽神主": "bó lì shén zhǔ",
    "博丽大结界": "bó lì dà jié jiè",
    "博丽结界": "bó lì jié jiè",
    "博丽神社": "bó lì shén shè",
    "博丽护符": "bó lì hù fú",
    "博丽": "bó lì",
    "雾雨魔理沙": "wù yǔ mó lǐ shā",
    "魔理沙": "mó lǐ shā",
    "上海爱丽丝幻乐团": "shàng hǎi ài lì sī huàn yuè tuán",
    "幻乐团": "huàn yuè tuán",
    "幺乐团": "yāo yuè tuán",
    "黄昏边境": "huáng hūn biān jìng",
    "东方红魔乡": "dōng fāng hóng mó xiāng",
    "红魔乡": "hóng mó xiāng",
    "东方妖妖梦": "dōng fāng yāo yāo mèng",
    "妖妖梦": "yāo yāo mèng",
    "东方永夜抄": "dōng fāng yǒng yè chāo",
    "永夜抄": "yǒng yè chāo",
    "东方花映塚": "dōng fāng huā yìng zhǒng",
    "花映塚": "huā yìng zhǒng",
    "东方风神录": "dōng fāng fēng shén lù",
    "风神录": "fēng shén lù",
    "东方地灵殿": "dōng fāng dì líng diàn",
    "地灵殿": "dì líng diàn",
    "东方星莲船": "dōng fāng xīng lián chuán",
    "星莲船": "xīng lián chuán",
    "东方神灵庙": "dōng fāng shén líng miào",
    "神灵庙": "shén líng miào",
    "东方辉针城": "dōng fāng huī zhēn chéng",
    "辉针城": "huī zhēn chéng",
    "东方绀珠传": "dōng fāng gàn zhū chuán",
    "绀珠传": "gàn zhū chuán",
    "东方天空璋": "dōng fāng tiān kōng zhāng",
    "天空璋": "tiān kōng zhāng",
    "东方鬼形兽": "dōng fāng guǐ xíng shòu",
    "鬼形兽": "guǐ xíng shòu",
    "东方虹龙洞": "dōng fāng hóng lóng dòng",
    "虹龙洞": "hóng lóng dòng",
    "东方兽王园": "dōng fāng shòu wáng yuán",
    "兽王园": "shòu wáng yuán",
    "东方锦上京": "dōng fāng jǐn shàng jīng",
    "锦上京": "jǐn shàng jīng",
    "东方萃梦想": "dōng fāng cuì mèng xiǎng",
    "萃梦想": "cuì mèng xiǎng",
    "东方文花帖": "dōng fāng wén huā tiē",
    "文花帖": "wén huā tiē",
    "东方绯想天": "dōng fāng fēi xiǎng tiān",
    "绯想天": "fēi xiǎng tiān",
    "东方非想天则": "dōng fāng fēi xiǎng tiān zé",
    "非想天则": "fēi xiǎng tiān zé",
    "妖精大战争": "yāo jīng dà zhàn zhēng",
    "东方三月精": "dōng fāng sān yuè jīng",
    "东方心绮楼": "dōng fāng xīn qǐ lóu",
    "心绮楼": "xīn qǐ lóu",
    "弹幕天邪鬼": "dàn mù tiān xié guǐ",
    "天邪鬼": "tiān xié guǐ",
    "东方深秘录": "dōng fāng shēn mì lù",
    "深秘录": "shēn mì lù",
    "东方凭依华": "dōng fāng píng yī huá",
    "凭依华": "píng yī huá",
    "秘封噩梦日记": "mì fēng è mèng rì jì",
    "东方刚欲异闻": "dōng fāng gāng yù yì wén",
    "刚欲异闻": "gāng yù yì wén",
    "弹幕狂们的黑市": "dàn mù kuáng men de hēi shì",
    "东方灵异传": "dōng fāng líng yì zhuàn",
    "灵异传": "líng yì zhuàn",
    "东方封魔录": "dōng fāng fēng mó lù",
    "封魔录": "fēng mó lù",
    "东方梦时空": "dōng fāng mèng shí kōng",
    "梦时空": "mèng shí kōng",
    "东方幻想乡": "dōng fāng huàn xiǎng xiāng",
    "幻想乡": "huàn xiǎng xiāng",
    "东方怪绮谈": "dōng fāng guài qǐ tán",
    "怪绮谈": "guài qǐ tán",
    "弹幕": "dàn mù",
    "秘封": "mì fēng",
    "例大祭": "lì dà jì",
    "东方求闻史纪": "dōng fāng qiú wén shǐ jì",
    "求闻史纪": "qiú wén shǐ jì",
    "东方求闻口授": "dōng fāng qiú wén kǒu shòu",
    "求闻口授": "qiú wén kǒu shòu",
    "东方儚月抄": "dōng fāng méng yuè chāo",
    "儚月抄": "méng yuè chāo",
    "东方茨歌仙": "dōng fāng cí gē xiān",
    "茨歌仙": "cí gē xiān",
    "东方铃奈庵": "dōng fāng líng nài ān",
    "铃奈庵": "líng nài ān",
    "东方香霖堂": "dōng fāng xiāng lín táng",
    "香霖堂": "xiāng lín táng",
    "东方醉蝶华": "dōng fāng zuì dié huá",
    "醉蝶华": "zuì dié huá",
    "东方智灵奇传": "dōng fāng zhì líng qí zhuàn",
    "智灵奇传": "zhì líng qí zhuàn",
    "东方外来韦编": "dōng fāng wài lái wéi biān",
    "外来韦编": "wài lái wéi biān",
    "东方幻存神签": "dōng fāng huàn cún shén qiān",
    "幻存神签": "huàn cún shén qiān",
    "人妖名鉴": "rén yāo míng jiàn",
    "东方文果真报": "dōng fāng wén guǒ zhēn bào",
    "东方紫香花": "dōng fāng zǐ xiāng huā",
    "莲台野夜行": "lián tái yě yè xíng",
    "梦违科学世纪": "mèng wéi kē xué shì jì",
    "卯酉东海道": "mǎo yǒu dōng hǎi dào",
    "大空魔术": "dà kōng mó shù",
    "未知之花": "wèi zhī zhī huā",
    "魅知之旅": "mèi zhī zhī lǚ",
    "鸟船遗迹": "niǎo chuán yí jì",
    "伊奘诺物质": "yī zàng nuò wù zhì",
    "燕石博物志": "yàn shí bó wù zhì",
    "旧约酒馆": "jiù yuē jiǔ guǎn",
    "虹色的北斗七星": "hóng sè de běi dǒu qī xīng",
    "七夕坂梦幻能": "qī xī bǎn mèng huàn néng",
    "灵长新益京": "líng zhǎng xīn yì jīng",
    "完全凭依唱片名录": "wán quán píng yī chàng piàn míng lù",
    "暗黑能乐集": "àn hēi néng yuè jí",
    "暗黑能乐": "àn hēi néng yuè",
    "能乐": "néng yuè",
    "乐符": "yuè fú",
    "折伏": "zhé fú",
    "采血": "cǎi xuè",
    "全人类的天乐录": "quán rén lèi de tiān yuè lù",
    "核热造神": "hé rè zào shén",
    "深秘乐曲集": "shēn mì yuè qǔ jí",
    "幻想曲拔萃": "huàn xiǎng qǔ bá cuì",
    # Official Characters (Windows TH06-TH20 + Print Works + CD + PC-98)
    "露米娅": "lù mǐ yà",
    "琪露诺": "qí lù nuò",
    "红美铃": "hóng měi líng",
    "帕秋莉": "pà qiū lì",
    "诺蕾姬": "nuò lěi jī",
    "十六夜咲夜": "shí liù yè xiào yè",
    "咲夜": "xiào yè",
    "蕾米莉亚": "lěi mǐ lì yà",
    "斯卡蕾特": "sī kǎ lěi tè",
    "芙兰朵露": "fú lán duǒ lù",
    "冴月麟": "hù yuè lín",
    "蕾蒂": "lěi dì",
    "霍瓦特洛克": "huò wǎ tè luò kè",
    "爱丽丝": "ài lì sī",
    "玛格特洛依德": "mǎ gé tè luò yī dé",
    "玛格特罗伊德": "mǎ gé tè luó yī dé",
    "莉莉霍瓦特": "lì lì huò wǎ tè",
    "普莉兹姆利巴": "pǔ lì zī mǔ lì bā",
    "露娜萨": "lù nà sà",
    "梅露兰": "méi lù lán",
    "莉莉卡": "lì lì kǎ",
    "蕾拉": "lěi lā",
    "魂魄妖梦": "hún pò yāo mèng",
    "魂魄妖忌": "hún pò yāo jì",
    "西行寺幽幽子": "xī xíng sì yōu yōu zǐ",
    "西行寺": "xī xíng sì",
    "西行妖": "xī xíng yāo",
    "八云橙": "bā yún chéng",
    "八云蓝": "bā yún lán",
    "八云紫": "bā yún zǐ",
    "伊吹萃香": "yī chuī cuì xiāng",
    "莉格露": "lì gé lù",
    "奈特巴格": "nài tè bā gé",
    "米斯蒂娅": "mǐ sī dì yà",
    "萝蕾拉": "luó lěi lā",
    "上白泽慧音": "shàng bái zé huì yīn",
    "因幡帝": "yīn fān dì",
    "铃仙": "líng xiān",
    "优昙华院": "yōu tán huá yuàn",
    "八意永琳": "bā yì yǒng lín",
    "蓬莱山辉夜": "péng lái shān huī yè",
    "藤原妹红": "téng yuán mèi hóng",
    "射命丸文": "shè mìng wán wén",
    "梅蒂欣": "méi dì xīn",
    "梅兰可莉": "méi lán kě lì",
    "风见幽香": "fēng jiàn yōu xiāng",
    "小野塚小町": "xiǎo yě zhǒng xiǎo dīng",
    "小町": "xiǎo dīng",
    "四季映姬": "sì jì yìng jī",
    "亚玛萨那度": "yà mǎ sà nà dù",
    "秋静叶": "qiū jìng yè",
    "秋穰子": "qiū ráng zǐ",
    "键山雏": "jiàn shān chú",
    "河城荷取": "hé chéng hé qǔ",
    "犬走椛": "quǎn zǒu huā",
    "东风谷早苗": "dōng fēng gǔ zǎo miáo",
    "八坂神奈子": "bā bǎn shén nài zǐ",
    "洩矢诹访子": "xiè shǐ zōu fǎng zǐ",
    "诹访子": "zōu fǎng zǐ",
    "永江衣玖": "yǒng jiāng yī jiǔ",
    "比那名居天子": "bǐ nà míng jū tiān zǐ",
    "琪斯美": "qí sī měi",
    "黑谷山女": "hēi gǔ shān nǚ",
    "水桥帕露西": "shuǐ qiáo pà lù xī",
    "星熊勇仪": "xīng xióng yǒng yí",
    "古明地觉": "gǔ míng dì jué",
    "火焰猫燐": "huǒ yàn māo lín",
    "灵乌路空": "líng wū lù kōng",
    "古明地恋": "gǔ míng dì liàn",
    "娜兹玲": "nà zī líng",
    "多多良小伞": "duō duō liáng xiǎo sǎn",
    "云居一轮": "yún jū yī lún",
    "村纱水蜜": "cūn shā shuǐ mì",
    "寅丸星": "yín wán xīng",
    "圣白莲": "shèng bái lián",
    "封兽鵺": "fēng shòu yè",
    "姬海棠果": "jī hǎi táng guǒ",
    "姬海棠羽立": "jī hǎi táng yǔ lì",
    "幽谷响子": "yōu gǔ xiǎng zǐ",
    "宫古芳香": "gōng gǔ fāng xiāng",
    "霍青娥": "huò qīng é",
    "苏我屠自古": "sū wǒ tú zì gǔ",
    "物部布都": "wù bù bù dū",
    "丰聪耳神子": "fēng cōng ěr shén zǐ",
    "二岩猯藏": "èr yán tuān zàng",
    "秦心": "qín xīn",
    "若鹭姬": "ruò lù jī",
    "赤蛮奇": "chì mán qí",
    "今泉影狼": "jīn quán yǐng láng",
    "九十九弁弁": "jiǔ shí jiǔ biàn biàn",
    "九十九八桥": "jiǔ shí jiǔ bā qiáo",
    "鬼人正邪": "guǐ rén zhèng xié",
    "少名针妙丸": "shǎo míng zhēn miào wán",
    "堀川雷鼓": "kū chuān léi gǔ",
    "宇佐见堇子": "yǔ zuǒ jiàn jǐn zǐ",
    "宇佐见莲子": "yǔ zuǒ jiàn lián zǐ",
    "玛艾露贝莉": "mǎ ài lù bèi lì",
    "赫恩": "hè ēn",
    "哆来咪": "duō lái mī",
    "苏伊特": "sū yī tè",
    "稀神探女": "xī shén tàn nǚ",
    "克劳恩皮丝": "kè láo ēn pí sī",
    "赫卡提亚": "hè kǎ tí yà",
    "拉碧丝拉祖利": "lā bì sī lā zǔ lì",
    "依神女苑": "yī shén nǚ yuàn",
    "依神紫苑": "yī shén zǐ yuàn",
    "爱塔妮缇拉尔瓦": "ài tǎ nī tí lā ěr wǎ",
    "坂田合欢": "bǎn tián hé huān",
    "高丽野阿吽": "gāo lì yě ā hōng",
    "矢田寺成美": "shǐ tián sì chéng měi",
    "尔子田里乃": "ěr zǐ tián lǐ nǎi",
    "丁礼田舞": "dīng lǐ tián wǔ",
    "摩多罗隐岐奈": "mó duō luó yǐn qí nài",
    "戎璎花": "róng yīng huā",
    "牛崎润美": "niú qí rùn měi",
    "庭渡久侘歌": "tíng dù jiǔ chà gē",
    "吉吊八千慧": "jí diào bā qiān huì",
    "杖刀偶磨弓": "zhàng dāo ǒu mó gōng",
    "埴安神袿姬": "zhí ān shén guī jī",
    "骊驹早鬼": "lí jū zǎo guǐ",
    "饕餮尤魔": "tāo tiè yóu mó",
    "豪德寺三花": "háo dé sì sān huā",
    "山城高岭": "shān chéng gāo lǐng",
    "驹草山如": "jū cǎo shān rú",
    "玉造魅须丸": "yù zào mèi xū wán",
    "菅牧典": "jiān mù diǎn",
    "饭纲丸龙": "fàn gāng wán lóng",
    "天弓千亦": "tiān gōng qiān yì",
    "姬虫百百世": "jī chóng bǎi bǎi shì",
    "孙美天": "sūn měi tiān",
    "三头慧之子": "sān tóu huì zhī zǐ",
    "天火人血枪": "tiān huǒ rén xuè qiāng",
    "豫母都日狭美": "yù mǔ dū rì xiá měi",
    "日白残无": "rì bái cán wú",
    # TH20 东方锦上京 characters & locations
    "尘塚姥芽": "chén zhǒng lǎo yá",
    "封兽魑魅": "fēng shòu chī mèi",
    "道神驯子": "dào shén xùn zǐ",
    "维缦": "wéi màn",
    "浅间净秽山": "qiǎn jiān jìng huì shān",
    "磐永阿梨夜": "pán yǒng ā lí yè",
    "渡里贝子": "dù lǐ bèi zǐ",
    "渡里妮娜": "dù lǐ nī nà",
    # Print Works & PC-98 characters
    "森近霖之助": "sēn jìn lín zhī zhù",
    "稗田阿求": "bài tián ā qiú",
    "绵月丰姬": "mián yuè fēng jī",
    "绵月依姬": "mián yuè yī jī",
    "茨木华扇": "cí mù huá shàn",
    "本居小铃": "běn jū xiǎo líng",
    "奥野田美宵": "ào yě tián měi xiāo",
    "宫出口瑞灵": "gōng chū kǒu ruì líng",
    "桑尼米尔克": "sāng ní mǐ ěr kè",
    "露娜切露德": "lù nà qiē lù dé",
    "斯塔萨菲雅": "sī tǎ sà fēi yǎ",
    "朱鹭子": "zhū lù zǐ",
    "矜羯罗": "jīn jié luó",
    "神绮": "shén qǐ",
    "魅魔": "mèi mó",
    "玄爷": "xuán yé",
    "萨丽爱尔": "sà lì ài ěr",
    "冈崎梦美": "gāng qí mèng měi",
    "北白河千百合": "běi bái hé qiān bǎi hé",
    "朝仓理香子": "cháo cāng lǐ xiāng zǐ",
    "卡娜": "kǎ nà",
    "安娜贝拉尔": "ān nà bèi lā ěr",
    "奥莲姬": "ào lián jī",
    "露易兹": "lù yì zī",
    "鲵吞亭": "ní tūn tíng",
    "鯢呑亭": "ní tūn tíng",
    # Common Touhou polyphones & domain compounds
    "无缘塚": "wú yuán zhǒng",
    "山姥": "shān lǎo",
    "少女觉": "shào nǚ jué",
    "觉妖怪": "jué yāo guài",
    "少女文乐": "shào nǚ wén lè",
    "未来文乐": "wèi lái wén lè",
    "文乐": "wén lè",
    "乐团": "yuè tuán",
    "音乐": "yīn yuè",
    "乐曲": "yuè qǔ",
    "乐器": "yuè qì",
    "乐祭": "yuè jì",
    "绮想曲": "qǐ xiǎng qǔ",
    "狂想曲": "kuáng xiǎng qǔ",
    "幻想曲": "huàn xiǎng qǔ",
    "协奏曲": "xié zòu qǔ",
    "奏鸣曲": "zòu míng qǔ",
    "夜想曲": "yè xiǎng qǔ",
    "圆舞曲": "yuán wǔ qǔ",
    "进行曲": "jìn xíng qǔ",
    "摇篮曲": "yáo lán qǔ",
    "主题曲": "zhǔ tí qǔ",
    "原曲": "yuán qǔ",
    "七重奏": "qī chóng zòu",
    "二重结界": "èr chóng jié jiè",
    "二重": "èr chóng",
    "三重": "sān chóng",
    "四重": "sì chóng",
    "五重": "wǔ chóng",
    "六重": "liù chóng",
    "七重": "qī chóng",
    "八重": "bā chóng",
    "九重": "jiǔ chóng",
    "多重": "duō chóng",
    "重生": "chóng shēng",
    "女仆长": "nǚ pú zhǎng",
    "灵长类": "líng zhǎng lèi",
    "山姥长": "shān lǎo zhǎng",
    "长发": "cháng fà",
    "红发": "hóng fà",
    "金发": "jīn fà",
    "黑发": "hēi fà",
    "白发": "bái fà",
    "银发": "yín fà",
    "紫发": "zǐ fà",
    "绿发": "lǜ fà",
    "蓝发": "lán fà",
    "短发": "duǎn fà",
    "间隙": "jiàn xì",
    "间歇泉": "jiàn xiē quán",
    "隙间": "xì jiān",
    "降伏": "xiáng fú",
    "调伏": "tiáo fú",
    "还魂": "huán hún",
    "归还": "guī huán",
    "百鬼夜行": "bǎi guǐ yè xíng",
    "夜行": "yè xíng",
    "不可思议": "bù kě sī yì",
    "大图书馆": "dà tú shū guǎn",
    "魔法使": "mó fǎ shǐ",
    "人偶使": "rén ǒu shǐ",
    "人偶师": "rén ǒu shī",
    "人形操创": "rén xíng cāo chuàng",
    "乾神招来": "qián shén zhāo lái",
    "坤神招来": "kūn shén zhāo lái",
    "绯绯色金": "fēi fēi sè jīn",
    "祓杖": "fú zhàng",
    "御币": "yù bì",
    "魔法之帚": "mó fǎ zhī zhǒu",
    "万宝槌": "wàn bǎo chuí",
    "天狗团扇": "tiān gǒu tuán shàn",
    "伊吹瓢": "yī chuī piáo",
    "楼观剑": "lóu guān jiàn",
    "白楼剑": "bái lóu jiàn",
    "红雾异变": "hóng wù yì biàn",
    "春雪异变": "chūn xuě yì biàn",
    "永夜异变": "yǒng yè yì biàn",
    "花之异变": "huā zhī yì biàn",
    "雾之异变": "wù zhī yì biàn",
    "重华": "chóng huá",
    "高丽": "gāo lì",
    "阿吽": "ā hōng",
    "堀莉兹姆利巴": "jué lì zī mǔ lì bā",
    "凋叶棕": "diāo yè zōng",
    "幽闭星光": "yōu bì xīng guāng",
    "满福神社": "mǎn fú shén shè",
    "豚乙女": "tún yǐ nǚ",
    "森罗万象": "sēn luó wàn xiàng",
    "魂音泉": "hún yīn quán",
    "岸田教团": "àn tián jiào tuán",
    "幻想万华镜": "huàn xiǎng wàn huá jìng",
    "梦想夏乡": "mèng xiǎng xià xiāng",
    "秘封活动记录": "mì fēng huó dòng jì lù",
    "东方幼灵梦": "dōng fāng yòu líng mèng",
    "东方灵灵梦": "dōng fāng líng líng mèng",
    "东方夜雀食堂": "dōng fāng yè què shí táng",
    "东方月神夜": "dōng fāng yuè shén yè",
    "红魔城传说": "hóng mó chéng chuán shuō",
    "油库里": "yóu kù lǐ",
    "不自然": "bú zì rán",
    "不动": "bú dòng",
    "不到": "bú dào",
    "畜生界": "chù shēng jiè",
    "畜生": "chù shēng",
    "古明地": "gǔ míng dì",
    "地上": "dì shàng",
    "地下": "dì xià",
    "地底": "dì dǐ",
    "地狱": "dì yù",
    "地灵": "dì líng",
    "圣地": "shèng dì",
    "墓地": "mù dì",
    "土地": "tǔ dì",
    "天地": "tiān dì",
    "大地": "dà dì",
    "琪露": "qí lù",
    "看着": "kàn zhe",
    "你在看": "nǐ zài kàn",
    "那天": "nà tiān",
    "吗": "ma",
}

# Single rare-kanji fallback table for Japanese/Touhou characters absent or weird in standard tables
RARE_CHAR_PINYIN: dict[str, str] = {
    "露": "lù",
    "椛": "huā",
    "冴": "hù",
    "鵺": "yè",
    "洩": "xiè",
    "塚": "zhǒng",
    "儚": "méng",
    "袿": "guī",
    "侘": "chà",
    "猯": "tuān",
    "弁": "biàn",
    "吽": "hōng",
    "颪": "guā",
    "咲": "xiào",
    "姫": "jī",
    "霊": "líng",
    "郷": "xiāng",
    "伝": "chuán",
    "獣": "shòu",
    "龍": "lóng",
    "剣": "jiàn",
    "戦": "zhàn",
    "録": "lù",
    "輝": "huī",
    "針": "zhēn",
    "紺": "gàn",
    "錦": "jǐn",
    "暁": "xiǎo",
    "酔": "zuì",
    "鉄": "tiě",
    "満": "mǎn",
    "楽": "yuè",
    "黒": "hēi",
    "桜": "yīng",
    "絵": "huì",
    "辺": "biān",
    "蛍": "yíng",
    "仏": "fó",
    "亜": "yà",
    "弾": "dàn",
    "厳": "yán",
    "広": "guǎng",
    "悪": "è",
    "呪": "zhòu",
    "詛": "zǔ",
    "廻": "huí",
    "弐": "èr",
    "壱": "yī",
    "参": "sān",
    "犠": "xī",
    "試": "shì",
    "験": "yàn",
    "創": "chuàng",
    "帰": "guī",
    "巣": "cháo",
    "無": "wú",
    "槍": "qiāng",
    "薬": "yào",
    "爆": "bào",
    "騒": "sāo",
    "氷": "bīng",
    "気": "qì",
    "変": "biàn",
    "異": "yì",
    "夢": "mèng",
    "園": "yuán",
    "鳥": "niǎo",
    "華": "huá",
    "憑": "píng",
    "剛": "gāng",
    "欲": "yù",
    "聞": "wén",
    "秘": "mì",
    "封": "fēng",
    "綺": "qǐ",
    "楼": "lóu",
    "緋": "fēi",
    "則": "zé",
    "萃": "cuì",
    "蓮": "lián",
    "廟": "miào",
    "風": "fēng",
    "紅": "hóng",
    "麗": "lì",
    "霧": "wù",
    "雲": "yún",
    "諏": "zōu",
    "訪": "fǎng",
    "鈴": "líng",
    "優": "yōu",
    "曇": "tán",
    "藍": "lán",
    "燐": "lín",
    "覚": "jué",
    "恋": "liàn",
    "聖": "shèng",
    "豊": "fēng",
    "聡": "cōng",
    "蔵": "zàng",
    "雛": "chú",
    "穣": "ráng",
    "静": "jìng",
    "葉": "yè",
    "傘": "sǎn",
    "輪": "lún",
    "紗": "shā",
    "鶴": "hè",
    "鷺": "lù",
    "蛮": "mán",
    "橋": "qiáo",
    "針": "zhēn",
    "鼓": "gǔ",
    "菫": "jǐn",
    "純": "chún",
    "苑": "yuàn",
    "歓": "huān",
    "駒": "jū",
    "驪": "lí",
    "瓔": "yīng",
    "潤": "rùn",
    "慧": "huì",
    "徳": "dé",
    "嶺": "lǐng",
    "飯": "fàn",
    "綱": "gāng",
    "蟲": "chóng",
    "狭": "xiá",
    "残": "cán",
    "塵": "chén",
    "姥": "lǎo",
    "馴": "xùn",
    "縵": "màn",
    "浅": "qiǎn",
    "浄": "jìng",
    "穢": "huì",
    "貝": "bèi",
    "鯢": "ní",
    "呑": "tūn",
    "〇": "líng",
}

DIGIT_TONED: dict[str, str] = {
    "0": "líng", "1": "yī", "2": "èr", "3": "sān", "4": "sì",
    "5": "wǔ", "6": "liù", "7": "qī", "8": "bā", "9": "jiǔ",
}

# Hepburn Kana -> Romaji table (fallback ONLY for untranslated JP-only doujin entries)
_KANA_DIGRAPHS: dict[str, str] = {
    "きゃ": "kya", "きゅ": "kyu", "きょ": "kyo",
    "しゃ": "sha", "しゅ": "shu", "しょ": "sho",
    "ちゃ": "cha", "ちゅ": "chu", "ちょ": "cho",
    "にゃ": "nya", "にゅ": "nyu", "にょ": "nyo",
    "ひゃ": "hya", "ひゅ": "hyu", "ひょ": "hyo",
    "みゃ": "mya", "みゅ": "myu", "みょ": "myo",
    "りゃ": "rya", "りゅ": "ryu", "りょ": "ryo",
    "ぎゃ": "gya", "ぎゅ": "gyu", "ぎょ": "gyo",
    "じゃ": "ja", "じゅ": "ju", "じょ": "jo",
    "びゃ": "bya", "びゅ": "byu", "びょ": "byo",
    "ぴゃ": "pya", "ぴゅ": "pyu", "ぴょ": "pyo",
    "てぃ": "ti", "でぃ": "di", "ふぁ": "fa", "ふぃ": "fi",
    "ふぇ": "fe", "ふぉ": "fo", "うぃ": "wi", "うぇ": "we",
    "うぉ": "wo", "ゔぁ": "va", "ゔぃ": "vi", "ゔぇ": "ve", "ゔぉ": "vo",
    "しぇ": "she", "ちぇ": "che", "じぇ": "je", "つぁ": "tsa",
}
_KANA_MONOGRAPHS: dict[str, str] = {
    "あ": "a", "い": "i", "う": "u", "え": "e", "お": "o",
    "か": "ka", "き": "ki", "く": "ku", "け": "ke", "こ": "ko",
    "さ": "sa", "し": "shi", "す": "su", "せ": "se", "そ": "so",
    "た": "ta", "ち": "chi", "つ": "tsu", "て": "te", "と": "to",
    "な": "na", "に": "ni", "ぬ": "nu", "ね": "ne", "の": "no",
    "は": "ha", "ひ": "hi", "ふ": "fu", "へ": "he", "ほ": "ho",
    "ま": "ma", "み": "mi", "む": "mu", "め": "me", "も": "mo",
    "や": "ya", "ゆ": "yu", "よ": "yo",
    "ら": "ra", "り": "ri", "る": "ru", "れ": "re", "ろ": "ro",
    "わ": "wa", "ゐ": "wi", "ゑ": "we", "を": "wo", "ん": "n",
    "が": "ga", "ぎ": "gi", "ぐ": "gu", "げ": "ge", "ご": "go",
    "ざ": "za", "じ": "ji", "ず": "zu", "ぜ": "ze", "ぞ": "zo",
    "だ": "da", "ぢ": "ji", "づ": "zu", "で": "de", "ど": "do",
    "ば": "ba", "び": "bi", "ぶ": "bu", "べ": "be", "ぼ": "bo",
    "ぱ": "pa", "ぴ": "pi", "ぷ": "pu", "ぺ": "pe", "ぽ": "po",
    "ぁ": "a", "ぃ": "i", "ぅ": "u", "ぇ": "e", "ぉ": "o",
    "ゃ": "ya", "ゅ": "yu", "ょ": "yo", "ゔ": "vu", "ゎ": "wa",
}


def _katakana_to_hiragana(text: str) -> str:
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if 0x30A1 <= cp <= 0x30F6:
            out.append(chr(cp - 0x60))
        else:
            out.append(ch)
    return "".join(out)


def is_kana_char(ch: str) -> bool:
    cp = ord(ch)
    return (0x3041 <= cp <= 0x3096) or (0x30A1 <= cp <= 0x30FA) or cp == 0x30FC


def kana_to_romaji(text: str) -> str:
    """Convert a Hiragana/Katakana string into clean lowercase ASCII romaji."""
    h = _katakana_to_hiragana(text)
    out: list[str] = []
    i = 0
    n = len(h)
    geminate = False
    while i < n:
        ch = h[i]
        if ch == "っ":
            geminate = True
            i += 1
            continue
        if ch == "ー":
            # Elongation mark: skip to keep romaji simple & typeable
            i += 1
            continue
        rom = ""
        if i + 1 < n and h[i:i + 2] in _KANA_DIGRAPHS:
            rom = _KANA_DIGRAPHS[h[i:i + 2]]
            i += 2
        elif ch in _KANA_MONOGRAPHS:
            rom = _KANA_MONOGRAPHS[ch]
            i += 1
        else:
            i += 1
            continue
        if geminate and rom and rom[0].isalpha():
            out.append(rom[0])
        geminate = False
        out.append(rom)
    return "".join(out)


# ---------------------------------------------------------------------------
# Cached MediaWiki Client for THBWiki
# ---------------------------------------------------------------------------
class THBWikiClient:
    """Polite, throttled, disk-cached MediaWiki Action API client for THBWiki."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        force: bool = False,
        offline: bool = False,
        delay: float = 0.35,
        timeout: int = 45,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.force = force
        self.offline = offline
        self.delay = delay
        self.timeout = timeout
        self._last_req = 0.0
        self.network_calls = 0
        self.cache_hits = 0

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept-Encoding": "gzip",
        })

    def _cache_path(self, key: str) -> Path:
        safe = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "_", key)[:80]
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        return self.cache_dir / f"{safe}_{digest}.json"

    def api_call(self, cache_key: str, params: dict[str, Any]) -> dict[str, Any]:
        cp = self._cache_path(cache_key)
        if cp.exists() and not self.force:
            self.cache_hits += 1
            return json.loads(cp.read_text(encoding="utf-8"))

        if self.offline:
            raise RuntimeError(f"Offline mode and missing cache for {cache_key} ({cp.name})")

        req_params = {"format": "json", "formatversion": "2"}
        req_params.update(params)

        last_exc: Optional[Exception] = None
        for attempt in range(4):
            wait = self.delay - (time.monotonic() - self._last_req)
            if wait > 0:
                time.sleep(wait)
            try:
                self._last_req = time.monotonic()
                use_post = req_params.get("action") == "expandtemplates" or sum(
                    len(str(k)) + len(str(v)) for k, v in req_params.items()
                ) > 1500
                if use_post:
                    resp = self.session.post(API_URL, data=req_params, timeout=self.timeout)
                else:
                    resp = self.session.get(API_URL, params=req_params, timeout=self.timeout)
                if resp.status_code in (429, 500, 502, 503, 504):
                    backoff = (2 ** attempt) * 1.5
                    LOG.warning("HTTP %s for %s; backing off %.1fs", resp.status_code, cache_key, backoff)
                    time.sleep(backoff)
                    continue
                resp.raise_for_status()
                data = resp.json()
                self.network_calls += 1
                tmp = cp.with_name(cp.name + ".tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, cp)
                return data
            except Exception as exc:
                last_exc = exc
                backoff = (2 ** attempt) * 1.5
                LOG.warning("Request failed (%s) for %s; retry in %.1fs", exc, cache_key, backoff)
                time.sleep(backoff)
        raise RuntimeError(f"THBWiki API request failed after retries for {cache_key}: {last_exc}")

    def get_category_members(
        self,
        category: str,
        *,
        with_info: bool = False,
        namespaces: str = "0",
        max_pages: int = 20000,
    ) -> list[dict[str, Any]]:
        """Fetch all members of a category (optionally with page byte lengths via generator+info)."""
        cache_key = f"catall_{category}_info{int(with_info)}_ns{namespaces}"
        cp = self._cache_path(cache_key)
        if cp.exists() and not self.force:
            self.cache_hits += 1
            return json.loads(cp.read_text(encoding="utf-8"))

        items: list[dict[str, Any]] = []
        cont: dict[str, Any] = {}
        page_idx = 0

        while len(items) < max_pages:
            if with_info:
                params: dict[str, Any] = {
                    "action": "query",
                    "generator": "categorymembers",
                    "gcmtitle": category,
                    "gcmlimit": "500",
                    "gcmnamespace": namespaces,
                    "prop": "info",
                }
            else:
                params = {
                    "action": "query",
                    "list": "categorymembers",
                    "cmtitle": category,
                    "cmlimit": "500",
                    "cmnamespace": namespaces,
                }
            params.update(cont)
            data = self.api_call(f"{cache_key}_p{page_idx}", params)
            page_idx += 1

            if with_info:
                for pg in data.get("query", {}).get("pages", []):
                    if not pg.get("missing"):
                        items.append({
                            "title": pg["title"],
                            "ns": pg.get("ns", 0),
                            "length": pg.get("length", 0),
                            "pageid": pg.get("pageid", 0),
                        })
            else:
                for m in data.get("query", {}).get("categorymembers", []):
                    items.append({
                        "title": m["title"],
                        "ns": m.get("ns", 0),
                        "pageid": m.get("pageid", 0),
                    })

            if "continue" in data:
                cont = data["continue"]
            else:
                break

        # Deduplicate by title preserving max length
        dedup: dict[str, dict[str, Any]] = {}
        for it in items:
            t = it["title"]
            if t not in dedup or it.get("length", 0) > dedup[t].get("length", 0):
                dedup[t] = it
        result = list(dedup.values())

        tmp = cp.with_name(cp.name + ".tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, cp)
        return result

    def get_pages_wikitext(self, titles: list[str], batch_tag: str) -> dict[str, str]:
        """Batch-fetch raw wikitext of titles (50 per API call), cached cleanly."""
        clean_titles = sorted(set(t.strip() for t in titles if t and t.strip()))
        out: dict[str, str] = {}
        batch_size = 50
        for i in range(0, len(clean_titles), batch_size):
            batch = clean_titles[i:i + batch_size]
            key = f"wt_{batch_tag}_{i // batch_size}_{hashlib.sha1('|'.join(batch).encode()).hexdigest()[:8]}"
            data = self.api_call(key, {
                "action": "query",
                "titles": "|".join(batch),
                "prop": "revisions",
                "rvprop": "content",
                "rvslots": "main",
                "redirects": "1",
            })
            # Map redirects back so caller finds original requested title too
            redir_map: dict[str, str] = {}
            for r in data.get("query", {}).get("redirects", []):
                redir_map[r["to"]] = r["from"]
            for pg in data.get("query", {}).get("pages", []):
                if pg.get("missing"):
                    continue
                revs = pg.get("revisions")
                if not revs:
                    continue
                content = revs[0].get("slots", {}).get("main", {}).get("content", "")
                title = pg["title"]
                out[title] = content
                if title in redir_map:
                    out[redir_map[title]] = content
        return out

    def get_parsed_html(self, page: str) -> str:
        data = self.api_call(f"parse_html_{page}", {
            "action": "parse",
            "page": page,
            "prop": "text",
        })
        return data.get("parse", {}).get("text", "")

    def get_parsed_links(self, page: str) -> list[str]:
        data = self.api_call(f"parse_links_{page}", {
            "action": "parse",
            "page": page,
            "prop": "links",
        })
        return [
            lnk["title"]
            for lnk in data.get("parse", {}).get("links", [])
            if lnk.get("ns", 0) == 0 and lnk.get("exists", True)
        ]

    def expand_templates(self, cache_key: str, wikitext: str) -> str:
        data = self.api_call(f"expand_{cache_key}", {
            "action": "expandtemplates",
            "text": wikitext,
            "prop": "wikitext",
        })
        return data.get("expandtemplates", {}).get("wikitext", "")

    def smw_ask(self, cache_key: str, query: str) -> dict[str, Any]:
        return self.api_call(f"smw_{cache_key}", {
            "action": "ask",
            "query": query,
        })


# ---------------------------------------------------------------------------
# Offline Touhou Chinese -> Toned Pinyin Engine (powered by ToneAnnotator)
# ---------------------------------------------------------------------------
class TouhouPinyinEngine:
    """Converts Simplified/Traditional/JP Kanji + verbatim English into toned Rime codes."""

    MAX_PHRASE_LEN = 12

    def __init__(self, rime_dir: Path) -> None:
        self.rime_dir = Path(rime_dir)
        self.annotator = ToneAnnotator(
            cache_dir=self.rime_dir / "scripts" / ".cache" / "tone_refs",
            local_dicts_dir=self.rime_dir / "dicts",
        )
        self.annotator.load(offline=True)

        self._t2s = None
        self._jp2t = None
        if _opencc is not None:
            try:
                self._t2s = _opencc.OpenCC("t2s")
            except Exception:
                pass
            try:
                self._jp2t = _opencc.OpenCC("jp2t")
            except Exception:
                pass

        # Build fast word -> toned_pinyin map (Tier 1 > Tier 2)
        self.phrase_best: dict[str, str] = {}
        for (word, _), toned in self.annotator.tier1_phrases.items():
            if word not in self.phrase_best:
                self.phrase_best[word] = toned
        for (word, _), toned in self.annotator.tier2_phrases.items():
            if word not in self.phrase_best:
                self.phrase_best[word] = toned

        # Build single-char -> highest-frequency toned syllable map
        self.char_best: dict[str, str] = {}
        char_weights: dict[str, int] = {}
        for (ch, _base), bucket in self.annotator.wx_char.items():
            if not bucket:
                continue
            # Prefer toned entry with highest corpus weight
            best_t = None
            best_w = -1
            for t, w in bucket:
                if has_tone_mark(t) and w > best_w:
                    best_t = t
                    best_w = w
            if best_t is None:
                best_t, best_w = bucket[0]
            if best_w > char_weights.get(ch, -1):
                char_weights[ch] = best_w
                self.char_best[ch] = best_t

        for (ch, _base), tones in self.annotator.std_char.items():
            if ch not in self.char_best:
                for t in tones:
                    if has_tone_mark(t):
                        self.char_best[ch] = t
                        break
                else:
                    if tones:
                        self.char_best[ch] = tones[0]

        for (ch, _base), tones in self.annotator.fallback_char.items():
            if ch not in self.char_best:
                for t in tones:
                    if has_tone_mark(t):
                        self.char_best[ch] = t
                        break
                else:
                    if tones:
                        self.char_best[ch] = tones[0]

        # Build Touhou override index + max length
        self.overrides: dict[str, str] = {}
        for word, py in TOUHOU_READING_OVERRIDES.items():
            toks = [sanitize_toned_syllable(t) or t for t in py.split()]
            if len(toks) == len(word):
                self.overrides[word] = " ".join(toks)

        # Load common everyday word weights from base.dict.yaml & 8105.dict.yaml
        self.base_weights: dict[str, int] = {}
        self.single_8105: set[str] = set()
        self._load_common_word_tables()

    def _load_common_word_tables(self) -> None:
        base_path = self.rime_dir / "dicts" / "base.dict.yaml"
        if base_path.exists():
            in_body = False
            with open(base_path, encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    if not in_body:
                        if line.strip() == "...":
                            in_body = True
                        continue
                    if not line or line[0] in ("#", "\n"):
                        continue
                    parts = line.rstrip("\r\n").split("\t")
                    if len(parts) >= 3:
                        w = parts[0].strip()
                        try:
                            wt = int(parts[2].strip())
                        except ValueError:
                            wt = 0
                        if wt > self.base_weights.get(w, -1):
                            self.base_weights[w] = wt

        c8105_path = self.rime_dir / "dicts" / "8105.dict.yaml"
        if c8105_path.exists():
            in_body = False
            with open(c8105_path, encoding="utf-8-sig", errors="replace") as f:
                for line in f:
                    if not in_body:
                        if line.strip() == "...":
                            in_body = True
                        continue
                    if not line or line[0] in ("#", "\n"):
                        continue
                    parts = line.rstrip("\r\n").split("\t")
                    if parts and len(parts[0].strip()) == 1:
                        self.single_8105.add(parts[0].strip())

    def guard_weight(self, text: str, raw_weight: int) -> int:
        """Apply everyday-word weight guard so common Chinese words are never hijacked."""
        t = text.strip()
        if not t:
            return raw_weight
        if t in TOUHOU_PROTECTED_TERMS:
            return raw_weight
        if len(t) == 1 and (is_han_char(t) or t in self.single_8105):
            return min(raw_weight, 10)
        if t in EVERYDAY_COMMON_WORDS:
            return min(raw_weight, 10 if len(t) <= 2 else 15)
        bw = self.base_weights.get(t)
        if bw is not None and len(t) <= 2:
            if bw >= 1000:
                return min(raw_weight, 10)
            if bw >= 300:
                return min(raw_weight, 15)
            return min(raw_weight, 20)
        if bw is not None and len(t) == 3 and bw >= 2000:
            return min(raw_weight, 20)
        return raw_weight

    def to_simplified_lookup(self, text: str) -> str:
        s = text
        if self._jp2t is not None:
            jt = self._jp2t.convert(s)
            if len(jt) == len(s):
                s = jt
        if self._t2s is not None:
            ts = self._t2s.convert(s)
            if len(ts) == len(s):
                s = ts
        return s

    def _lookup_char(self, ch: str) -> Optional[str]:
        if ch in RARE_CHAR_PINYIN:
            return RARE_CHAR_PINYIN[ch]
        if ch in self.char_best:
            return self.char_best[ch]
        simp = self.to_simplified_lookup(ch)
        if len(simp) == 1 and simp != ch:
            if simp in RARE_CHAR_PINYIN:
                return RARE_CHAR_PINYIN[simp]
            if simp in self.char_best:
                return self.char_best[simp]
        return None

    def _convert_han_span(self, span: str) -> Optional[list[str]]:
        """Segment a Han-only span via DP over Touhou overrides -> Wanxiang/Mozilla phrases -> char_best."""
        # Expand Japanese repetition mark 々
        chars = list(span)
        for idx, ch in enumerate(chars):
            if ch == "々" and idx > 0 and is_han_char(chars[idx - 1]):
                chars[idx] = chars[idx - 1]
        word = "".join(chars)
        simp_word = self.to_simplified_lookup(word)
        n = len(word)

        dp_score = [-10**9] * (n + 1)
        dp_prev: list[tuple[int, Optional[list[str]]]] = [(0, None)] * (n + 1)
        dp_score[0] = 0

        for i in range(n):
            base = dp_score[i]
            # 1-char step
            if base > dp_score[i + 1]:
                dp_score[i + 1] = base
                dp_prev[i + 1] = (i, None)

            limit = min(self.MAX_PHRASE_LEN, n - i)
            for L in range(1, limit + 1):
                j = i + L
                sub = word[i:j]
                sub_s = simp_word[i:j]

                # Priority 1: Touhou reading overrides (huge bonus)
                ov = self.overrides.get(sub) or (self.overrides.get(sub_s) if sub_s != sub else None)
                if ov is not None:
                    sc = base + L * 250 + (200 if L >= 2 else 50)
                    if sc > dp_score[j]:
                        dp_score[j] = sc
                        dp_prev[j] = (i, ov.split(" "))
                    continue

                if L < 2:
                    continue

                # Priority 2: Tier1 / Tier2 phrase dictionaries
                ph = self.phrase_best.get(sub) or (self.phrase_best.get(sub_s) if sub_s != sub else None)
                if ph is not None:
                    sc = base + L * 100 - 15
                    if sc > dp_score[j]:
                        dp_score[j] = sc
                        dp_prev[j] = (i, ph.split(" "))

        out: list[str] = [""] * n
        idx = n
        while idx > 0:
            prev_i, seg = dp_prev[idx]
            if seg is not None:
                out[prev_i:idx] = seg
            else:
                ch = word[prev_i]
                syl = self._lookup_char(ch)
                if syl is None:
                    return None
                out[prev_i] = syl
            idx = prev_i

        # Sanitize & verify every Chinese syllable
        cleaned: list[str] = []
        any_toned = False
        for s in out:
            cs = sanitize_toned_syllable(s)
            if cs is None:
                return None
            if has_tone_mark(cs):
                any_toned = True
            cleaned.append(cs)
        # Reject spans with zero tone marks unless every syllable is a legitimate neutral tone
        if not any_toned and not all(normalize_base_syllable(c) in NEUTRAL_OK_SYLLABLES for c in cleaned):
            return None
        return cleaned

    def text_to_code(self, text: str) -> Optional[str]:
        """Convert CN (or mixed CN+EN, or fallback JP) text to a verified Rime code."""
        if not text:
            return None
        # NFKC converts fullwidth ASCII/digits (ＳＰ -> SP, ２０ -> 20) without hurting Han
        work = unicodedata.normalize("NFKC", text)
        tokens: list[str] = []
        i = 0
        n = len(work)

        while i < n:
            ch = work[i]
            # 1. Han span
            if is_han_char(ch):
                j = i + 1
                while j < n and is_han_char(work[j]):
                    j += 1
                syls = self._convert_han_span(work[i:j])
                if syls is None:
                    return None
                tokens.extend(syls)
                i = j
                continue

            # 2. Latin letter (including accented European letters like é, ö, ê, ä)
            if ch.isalpha() and not is_kana_char(ch):
                j = i + 1
                while j < n:
                    c2 = work[j]
                    if c2.isalpha() and not is_kana_char(c2) and not is_han_char(c2):
                        j += 1
                    elif c2 in ("'", "’") and j + 1 < n and work[j + 1].isalpha() and not is_han_char(work[j + 1]):
                        # Keep apostrophe inside English word (Doll's -> dolls)
                        j += 1
                    else:
                        break
                raw_word = work[i:j]
                # Strip combining marks (Café -> cafe, Schrödinger -> schrodinger) and apostrophes
                norm_ascii = unicodedata.normalize("NFKD", raw_word)
                ascii_word = "".join(
                    c.lower() for c in norm_ascii
                    if c.isascii() and c.isalpha()
                )
                if ascii_word:
                    tokens.append(ascii_word)
                i = j
                continue

            # 3. Digit -> toned Chinese numeral
            if ch.isdigit() and ch in DIGIT_TONED:
                tokens.append(DIGIT_TONED[ch])
                i += 1
                continue

            # 4. Kana span (fallback for untranslated JP-only doujin titles)
            if is_kana_char(ch):
                j = i + 1
                while j < n and is_kana_char(work[j]):
                    j += 1
                rom = kana_to_romaji(work[i:j])
                if rom:
                    tokens.append(rom)
                i = j
                continue

            # 5. Punctuation / whitespace / symbol -> separator
            i += 1

        if not tokens:
            return None

        code = " ".join(tokens)
        if not self.validate_code(code):
            return None
        return code

    @staticmethod
    def validate_code(code: str) -> bool:
        """Strictly verify code syntax and `tone_strip_algebra` round-trip invariant."""
        if not code or not code.strip():
            return False
        toks = code.split()
        for t in toks:
            if not VALID_TONED_SYLLABLE_RE.match(t):
                return False
        stripped = strip_tones(code)
        return verify_roundtrip(stripped, code)


# ---------------------------------------------------------------------------
# Entry Model & Text Cleaning Utilities
# ---------------------------------------------------------------------------
@dataclass
class DictItem:
    section: str
    subsection: str
    cn: str
    jp: str = ""
    code: Optional[str] = None
    cn_weight: int = 50
    jp_weight: int = 35
    in_active: bool = True
    in_full: bool = True
    notability: float = 0.0


_WIKI_REF_RE = re.compile(r"<ref[^>]*>.*?</ref>|<ref[^/>]*/>", re.S | re.I)
_WIKI_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_WIKI_TAG_RE = re.compile(r"<[^>]+>")
_WIKI_LINK_RE = re.compile(r"\[\[([^|\]]+)(?:\|([^\]]+))?\]\]")
_WIKI_BRACKET_GLOSS_RE = re.compile(r"[（(]([^（）()]{1,40})[）)]\s*$")
_DISAMBIG_SUFFIX_RE = re.compile(
    r"[（(](?:旧作角色|旧作|新作|角色|场景|地点|种族|书籍|小说|漫画|四格|游戏|"
    r"同人视频|同人游戏|同人软件|同人志|同人社团|专辑|活动|概念|物品|设定|消歧义|"
    r"东方Project|东方|音乐CD|附属CD|曲目|符卡|技能|二次角色|东方红魔乡|东方妖妖梦)[）)]\s*$"
)
_CJK_RE = re.compile(r"[\u3400-\u9fff]")
_LATIN_RE = re.compile(r"[A-Za-z]{2,}")


def clean_wikitext_inline(s: str) -> str:
    """Strip MediaWiki refs, HTML tags, comments, bold/italic quotes, and simplify wikilinks."""
    if not s:
        return ""
    s = _WIKI_COMMENT_RE.sub("", s)
    s = _WIKI_REF_RE.sub("", s)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = _WIKI_TAG_RE.sub("", s)
    # Replace [[target|label]] -> label, [[target]] -> target
    s = _WIKI_LINK_RE.sub(lambda m: (m.group(2) or m.group(1)).strip(), s)
    s = s.replace("'''", "").replace("''", "")
    # Remove unresolved template calls {{...}} if any remain
    s = re.sub(r"\{\{[^{}]*\}\}", "", s)
    return s.strip()


def strip_disambig(title: str) -> str:
    s = title.strip()
    while True:
        s2 = _DISAMBIG_SUFFIX_RE.sub("", s).strip()
        if s2 == s:
            break
        s = s2
    return s


def clean_spell_cn(raw_cn: str) -> str:
    """Clean THBWiki spell card/skill CN text matching header note #2.

    Strips trailing Chinese translation gloss `（...）` appended after English
    spell card names (e.g. `魔符「Stardust Reverie」（星尘幻想）` -> `魔符「Stardust Reverie」`),
    and strips THBWiki footnote notes appended via `;注释`.
    """
    s = raw_cn.strip()
    # Remove any wiki edit/footnote markers
    s = re.sub(r"\[\d+\]", "", s).strip()
    # Strip trailing parenthetical gloss when text has English/Latin or brackets 「」
    m = _WIKI_BRACKET_GLOSS_RE.search(s)
    if m:
        prefix = s[:m.start()].strip()
        # If prefix already contains English letters or closes a spell card quote 「...」/『...』
        if _LATIN_RE.search(prefix) or prefix.endswith(("」", "』", "＊")):
            s = prefix
    return s.strip()


def parse_template_blocks(wikitext: str, template_names: Iterable[str]) -> list[dict[str, str]]:
    """Parse top-level `{{TemplateName|k=v|...}}` blocks supporting nested `{{...}}`."""
    names = tuple(template_names)
    blocks: list[dict[str, str]] = []
    # Find start positions
    pattern = re.compile(
        r"\{\{\s*(?:" + "|".join(re.escape(n) for n in names) + r")\s*(?:\||$)",
        re.M,
    )
    pos = 0
    n = len(wikitext)
    while pos < n:
        m = pattern.search(wikitext, pos)
        if not m:
            break
        start = m.start()
        depth = 0
        i = start
        while i < n - 1:
            two = wikitext[i:i + 2]
            if two == "{{":
                depth += 1
                i += 2
            elif two == "}}":
                depth -= 1
                i += 2
                if depth == 0:
                    break
            else:
                i += 1
        if depth != 0:
            break
        body = wikitext[m.end():i - 2]
        # Split top-level `|` (ignoring `{{...}}` and `[[...]]`)
        params: dict[str, str] = {}
        parts: list[str] = []
        buf: list[str] = []
        d_curly = 0
        d_sq = 0
        k = 0
        blen = len(body)
        while k < blen:
            two = body[k:k + 2]
            if two == "{{":
                d_curly += 1
                buf.append(two)
                k += 2
            elif two == "}}":
                d_curly = max(0, d_curly - 1)
                buf.append(two)
                k += 2
            elif two == "[[":
                d_sq += 1
                buf.append(two)
                k += 2
            elif two == "]]":
                d_sq = max(0, d_sq - 1)
                buf.append(two)
                k += 2
            elif body[k] == "|" and d_curly == 0 and d_sq == 0:
                parts.append("".join(buf))
                buf = []
                k += 1
            else:
                buf.append(body[k])
                k += 1
        if buf:
            parts.append("".join(buf))
        pos_idx = 1
        for part in parts:
            if "=" in part:
                k_name, v_val = part.split("=", 1)
                params[k_name.strip()] = v_val.strip()
            else:
                params[str(pos_idx)] = part.strip()
                pos_idx += 1
        blocks.append(params)
        pos = i
    return blocks


def extract_infobox_fields(wikitext: str, template_names: Iterable[str]) -> dict[str, str]:
    blocks = parse_template_blocks(wikitext, template_names)
    return blocks[0] if blocks else {}


def clean_jp_name(jp: str) -> str:
    """Clean Japanese original name (remove ruby/furigana/romaji parentheticals)."""
    s = clean_wikitext_inline(jp)
    s = s.split("\n")[0].strip()
    # Strip parentheticals containing hiragana/katakana reading glosses (and optional romaji)
    s = re.sub(r"[（(][^（）()]*[ぁ-んァ-ヶー][^（）()]*[）)]", "", s).strip()
    # Strip trailing pure-Latin romaji parentheticals when Japanese precedes it
    if _CJK_RE.search(s) or any(is_kana_char(c) for c in s):
        s = re.sub(r"[（(][A-Za-z0-9\s,，.'\-]+[）)]\s*$", "", s).strip()
    return s


def is_usable_term(text: str, *, max_len: int = 40) -> bool:
    """Filter out junk wiki page titles (subpages, pure punctuation, overly long sentences)."""
    if not text:
        return False
    s = text.strip()
    if not s or len(s) > max_len:
        return False
    if "/" in s or "\t" in s or "\n" in s or "\r" in s:
        return False
    if "缺少参数" in s or "{{" in s or "}}" in s or "[[" in s or "]]" in s:
        return False
    if s.startswith(("分类:", "模板:", "文件:", "用户", "帮助:", "THBWiki:", "MediaWiki:")):
        return False
    # Must contain at least one CJK char or at least 2 ASCII letters
    if not (_CJK_RE.search(s) or _LATIN_RE.search(s)):
        return False
    return True


# ---------------------------------------------------------------------------
# Curated High-Signal Baseline & Popularity Whitelists
# ---------------------------------------------------------------------------

# Preserved core entries from MessQAQ2333's original `dicts/touhou.dict.yaml`
CURATED_COMMON_WORDS: list[tuple[str, str, Optional[str], int, int]] = [
    # (cn, jp, code_override, cn_weight, jp_weight)
    ("东方", "", "dōng fāng", 320, 0),
    ("车万", "", "dōng fāng", 60, 0),
    ("车万", "", "chē wàn", 350, 0),
    ("东方", "", "touhou", 360, 0),
    ("车万", "", "touhou", 260, 0),
    ("东方Project", "東方Project", "dōng fāng project", 380, 220),
    ("东方Project", "", "touhou project", 360, 0),
    ("东方计划", "", "dōng fāng jì huà", 150, 0),
    ("西方Project", "", "xī fāng project", 220, 0),
    ("西方Project", "", "seihou project", 200, 0),
    ("东方众", "", "dōng fāng zhòng", 320, 0),
    ("车万人", "", "chē wàn rén", 300, 0),
    ("车车人", "", "chē chē rén", 240, 0),
    ("ZUN", "", "zun", 340, 0),
    ("太田顺也", "", "zun", 180, 0),
    ("神主", "", "zun", 180, 0),
    ("博丽神主", "", "zun", 180, 0),
    ("太田顺也", "太田順也", "tài tián shùn yě", 220, 120),
    ("神主", "", "shén zhǔ", 20, 0),
    ("博丽神主", "博麗神主", "bó lì shén zhǔ", 240, 120),
    ("上海爱丽丝幻乐团", "上海アリス幻樂団", "shàng hǎi ài lì sī huàn yuè tuán", 380, 200),
    ("ZUNSoft", "", "zunsoft", 220, 0),
    ("黄昏边境", "黄昏フロンティア", "huáng hūn biān jìng", 340, 180),
    ("博丽", "博麗", "bó lì", 260, 140),
    ("整数作", "", "zhěng shù zuò", 240, 0),
    ("小数作", "", "xiǎo shù zuò", 240, 0),
    ("黄昏作", "", "huáng hūn zuò", 220, 0),
    ("旧五作", "", "jiù wǔ zuò", 240, 0),
    ("新作", "", "xīn zuò", 15, 0),
    ("旧作", "", "jiù zuò", 20, 0),
    ("THBWiki", "", "thbwiki", 320, 0),
    ("Touhou Wiki", "", "touhou wiki", 260, 0),
    ("ふもふも", "", "fumo", 180, 0),
    ("秘封俱乐部", "秘封倶楽部", "mì fēng jù lè bù", 340, 180),
    ("秘封组", "", "mì fēng zǔ", 260, 0),
    ("秘封", "", "mì fēng", 220, 0),
    ("例大祭", "", "lì dà jì", 340, 0),
    ("博丽神社例大祭", "博麗神社例大祭", "bó lì shén shè lì dà jì", 360, 200),
    ("秋季例大祭", "", "qiū jì lì dà jì", 240, 0),
    ("幻想乡", "幻想郷", "huàn xiǎng xiāng", 400, 200),
    ("符卡", "スペルカード", "fú kǎ", 300, 120),
    ("神主绘", "", "shén zhǔ huì", 180, 0),
    ("ZUN绘", "", "zun huì", 180, 0),
    ("一设", "", "yī shè", 120, 0),
    ("二设", "", "èr shè", 120, 0),
    ("幻想入", "", "huàn xiǎng rù", 220, 0),
]

# Classic curated character nicknames from original touhou.dict.yaml (preserved with safe weights!)
CURATED_CHAR_NICKNAMES: list[tuple[str, str, Optional[str], int]] = [
    ("红白巫女", "博丽灵梦", "hóng bái wū nǚ", 80),
    ("赤色杀人魔", "博丽灵梦", "chì sè shā rén mó", 60),
    ("腋巫女", "博丽灵梦", "yè wū nǚ", 60),
    ("十万巫女", "博丽灵梦", "shí wàn wū nǚ", 60),
    ("无节操", "博丽灵梦", "wú jié cāo", 15),
    ("薄利零梦", "博丽灵梦", "bó lì líng mèng", 40),
    ("幻想乡城管", "博丽灵梦", "huàn xiǎng xiāng chéng guǎn", 60),
    ("勃力♂灵梦", "博丽灵梦", "bó lì líng mèng", 35),
    ("老鼠", "雾雨魔理沙", "lǎo shǔ", 10),
    ("黑白老鼠", "雾雨魔理沙", "hēi bái lǎo shǔ", 70),
    ("黑白", "雾雨魔理沙", "hēi bái", 10),
    ("摸你傻", "雾雨魔理沙", "mō nǐ shǎ", 70),
    ("金发小女孩", "雾雨魔理沙", "jīn fà xiǎo nǚ hái", 45),
    ("可怜的金发小女孩", "雾雨魔理沙", "kě lián de jīn fà xiǎo nǚ hái", 45),
    ("金可怜", "雾雨魔理沙", "jīn kě lián", 55),
    ("魔胖子", "雾雨魔理沙", "mó pàng zi", 55),
    ("魔梨沙", "雾雨魔理沙", "mó lí shā", 45),
    ("云里雾里沙", "雾雨魔理沙", "yún lǐ wù lǐ shā", 50),
    ("从不偷东西的魔法使", "雾雨魔理沙", "cóng bù tōu dōng xi de mó fǎ shǐ", 45),
    ("爱丽丝·威震天", "爱丽丝·玛格特洛依德", "ài lì sī wēi zhèn tiān", 65),
    ("⑩", "露米娅", "lù mǐ yà", 30),
    ("大酱", "大妖精", "dà jiàng", 15),
    ("⑨", "琪露诺", "qí lù nuò", 40),
    ("バカ", "琪露诺", "baka", 60),
    ("中国", "红美铃", "zhōng guó", 10),
    ("红师傅", "红美铃", "hóng shī fu", 70),
    ("斯卡雷特家的花女仆", "红美铃", "sī kǎ léi tè jiā de huā nǚ pú", 40),
    ("帕琪", "帕秋莉·诺蕾姬", "pà qí", 80),
    ("广藿香", "帕秋莉·诺蕾姬", "guǎng huò xiāng", 30),
    ("PAD长", "十六夜咲夜", "pad zhǎng", 80),
    ("女仆长", "十六夜咲夜", "nǚ pú zhǎng", 20),
    ("蕾米莉亚·威严满满·抱头蹲防·斯卡蕾特", "蕾米莉亚·斯卡蕾特", "lěi mǐ lì yà sī kǎ lěi tè", 45),
    ("蕾咪", "蕾米莉亚·斯卡蕾特", "lěi mī", 85),
    ("大小姐", "蕾米莉亚·斯卡蕾特", "dà xiǎo jiě", 15),
    ("威严", "蕾米莉亚·斯卡蕾特", "wēi yán", 10),
    ("胃炎", "蕾米莉亚·斯卡蕾特", "wèi yán", 10),
    ("芙兰", "芙兰朵露·斯卡蕾特", "fú lán", 140),
    ("二小姐", "芙兰朵露·斯卡蕾特", "èr xiǎo jiě", 15),
    ("二妹", "芙兰朵露·斯卡蕾特", "èr mèi", 15),
    ("兰兰露", "芙兰朵露·斯卡蕾特", "lán lán lù", 60),
    ("绿钻镯子", "芙兰朵露·斯卡蕾特", "lǜ zuān zhuó zi", 40),
    ("圣枪哥", "芙兰朵露·斯卡蕾特", "shèng qiāng gē", 40),
    ("西红柿炒鸡蛋", "芙兰朵露·斯卡蕾特", "xī hóng shì chǎo jī dàn", 15),
    ("冴月麟", "冴月麟", "yà yuè lín", 160),  # alternate famous community reading!
    ("阿卡麟", "冴月麟", "ā kǎ lín", 70),
    ("⑨妈", "蕾蒂·霍瓦特洛克", "jiǔ mā", 50),
    ("⑨媽", "蕾蒂·霍瓦特洛克", "jiǔ mā", 40),
    ("SGGK", "蕾蒂·霍瓦特洛克", "sggk", 40),
    ("八云橙", "橙", "bā yún chéng", 140),
    ("八雲橙", "橙", "bā yún chéng", 80),
    ("橙喵", "橙", "chéng miāo", 70),
    ("莉莉白", "莉莉霍瓦特", "lì lì bái", 120),
    ("叫春精", "莉莉霍瓦特", "jiào chūn jīng", 55),
    ("满脑子春的妖精", "莉莉霍瓦特", "mǎn nǎo zi chūn de yāo jīng", 40),
    ("骚灵大姊", "露娜萨·普莉兹姆利巴", "sāo líng dà zǐ", 55),
    ("阿燐", "火焰猫燐", "ā lín", 120),
    ("阿空", "灵乌路空", "ā kōng", 120),
    ("恋恋", "古明地恋", "liàn liàn", 120),
    ("觉大人", "古明地觉", "jué dà rén", 80),
    ("紫妈", "八云紫", "zǐ mā", 20),
    ("花妈", "风见幽香", "huā mā", 20),
    ("文文", "射命丸文", "wén wén", 60),
    ("荷取", "河城荷取", "hé qǔ", 120),
    ("青蛙子", "洩矢诹访子", "qīng wā zǐ", 75),
    ("早苗", "东风谷早苗", "zǎo miáo", 160),
    ("妖梦", "魂魄妖梦", "yāo mèng", 180),
    ("幽幽子", "西行寺幽幽子", "yōu yōu zǐ", 180),
    ("辉夜", "蓬莱山辉夜", "huī yè", 160),
    ("妹红", "藤原妹红", "mèi hóng", 160),
    ("永琳", "八意永琳", "yǒng lín", 150),
    ("萃香", "伊吹萃香", "cuì xiāng", 150),
    ("天子", "比那名居天子", "tiān zǐ", 20),
    ("衣玖", "永江衣玖", "yī jiǔ", 120),
    ("小伞", "多多良小伞", "xiǎo sǎn", 130),
    ("白莲", "圣白莲", "bái lián", 120),
    ("神子", "丰聪耳神子", "shén zǐ", 120),
    ("正邪", "鬼人正邪", "zhèng xié", 110),
    ("探女", "稀神探女", "tàn nǚ", 120),
    ("隐岐奈", "摩多罗隐岐奈", "yǐn qí nài", 150),
    ("袿姬", "埴安神袿姬", "guī jī", 120),
    ("尤魔", "饕餮尤魔", "yóu mó", 120),
    ("千亦", "天弓千亦", "qiān yì", 120),
    ("残无", "日白残无", "cán wú", 120),
    ("阿求", "稗田阿求", "ā qiú", 140),
    ("华扇", "茨木华扇", "huá shàn", 140),
    ("小铃", "本居小铃", "xiǎo líng", 120),
    ("美宵", "奥野田美宵", "měi xiāo", 120),
    ("瑞灵", "宫出口瑞灵", "ruì líng", 120),
    ("莲子", "宇佐见莲子", "lián zǐ", 20),
    ("渡里妮娜", "渡里贝子", "dù lǐ nī nà", 120),
    ("阿梨夜", "磐永阿梨夜", "ā lí yè", 120),
    ("维缦", "维缦·浅间", "wéi màn", 130),
]

# Classic Alice spell cards with `人形` preserved from original touhou.dict.yaml (header note #1!)
CURATED_ALICE_RENXING_SPELLS: list[tuple[str, str]] = [
    ("苍符「博爱的法兰西人形」", "蒼符「博愛の仏蘭西人形」"),
    ("苍符「博爱的奥尔良人形」", "蒼符「博愛のオルレアン人形」"),
    ("红符「红发的荷兰人形」", "紅符「紅毛の和蘭人形」"),
    ("白符「白垩的俄罗斯人形」", "白符「白亜の露西亜人形」"),
    ("暗符「雾之伦敦人形」", "闇符「霧の倫敦人形」"),
    ("回符「轮回的西藏人形」", "廻符「輪廻の西蔵人形」"),
    ("雅符「春之京都人形」", "雅符「春の京人形」"),
    ("诅咒「魔彩光的上海人形」", "咒詛「魔彩光の上海人形」"),
    ("诅咒「上吊的蓬莱人形」", "咒詛「首吊り蓬莱人形」"),
    ("咒符「上海人形」", "咒符「上海人形」"),
    ("诅咒「蓬莱人形」", "咒詛「蓬莱人形」"),
    ("红符「荷兰人形」", "紅符「和蘭人形」"),
    ("人形「未来文乐」", "人形「未来文楽」"),
    ("人形「没有灵魂的民间舞」", "人形「魂のないフォークダンス」"),
    ("人形「Lemmings' Parade」", "人形「レミングスパレード」"),
    ("人形「Semi-Automaton」", "人形「セミオートマトン」"),
    ("试验中「歌利亚人形」", "試験中「ゴリアテ人形」"),
]

# Official canonical Touhou incidents (paired CN + JP)
CURATED_INCIDENTS: list[tuple[str, str]] = [
    ("红雾异变", "紅霧異変"),
    ("春雪异变", "春雪異変"),
    ("宴会异变", "宴会異変"),
    ("百鬼夜行异变", "百鬼夜行異変"),
    ("永夜异变", "永夜異変"),
    ("花之异变", "花の異変"),
    ("六十年周期大结界异变", "六十年周期の大結界異変"),
    ("信仰异变", "信仰異変"),
    ("风神录异变", "風神録異変"),
    ("绯想天异变", "緋想天異変"),
    ("天气异变", "天気異変"),
    ("间歇泉异变", "間欠泉異変"),
    ("地底怨灵异变", "地底怨霊異変"),
    ("宝船异变", "宝船異変"),
    ("神灵异变", "神霊異変"),
    ("宗教战争异变", "宗教戦争異変"),
    ("希望面具异变", "希望の面異変"),
    ("下克上异变", "下克上異変"),
    ("辉针城异变", "輝針城異変"),
    ("都市传说异变", "都市伝説異変"),
    ("月都迁移异变", "月の都遷都計画"),
    ("完全凭依异变", "完全憑依異変"),
    ("四季异变", "四季異変"),
    ("畜生界异变", "畜生界異変"),
    ("黑水异变", "黒い水異変"),
    ("卡牌异变", "カード異変"),
    ("黑市异变", "闇市場異変"),
    ("土地所有权异变", "土地所有権異変"),
    ("锦上京异变", "錦上京異変"),
    ("时间停止异变", "時間停止異変"),
    ("吸血鬼异变", "吸血鬼異変"),
    ("雾之异变", "霧の異変"),
    ("妖怪扩张计划", "妖怪拡張計画"),
    ("月面战争", "月面戦争"),
    ("第一次月面战争", "第一次月面戦争"),
    ("第二次月面战争", "第二次月面戦争"),
]

# Classic high-notability Touhou circles (always included in active dict!)
FAMOUS_CIRCLES: list[tuple[str, str]] = [
    ("上海爱丽丝幻乐团", "上海アリス幻樂団"),
    ("黄昏边境", "黄昏フロンティア"),
    ("幽闭星光", "幽閉サテライト"),
    ("幽闭カタルシス", "幽閉カタルシス"),
    ("少女分形", "少女フラクタル"),
    ("凋叶棕", "凋叶棕"),
    ("RD-Sounds", "RD-Sounds"),
    ("IOSYS", "IOSYS"),
    ("SOUND HOLIC", "SOUND HOLIC"),
    ("Alstroemeria Records", "Alstroemeria Records"),
    ("COOL&CREATE", "COOL&CREATE"),
    ("岸田教团", "岸田教団"),
    ("岸田教团&THE明星Rockets", "岸田教団&THE明星ロケッツ"),
    ("豚乙女", "豚乙女"),
    ("森罗万象", "森羅万象"),
    ("魂音泉", "魂音泉"),
    ("暁Records", "暁Records"),
    ("晓Records", "暁Records"),
    ("EastNewSound", "EastNewSound"),
    ("DiGiTAL WiNG", "DiGiTAL WiNG"),
    ("A-One", "A-One"),
    ("Liz Triangle", "Liz Triangle"),
    ("FELT", "FELT"),
    ("Silver Forest", "Silver Forest"),
    ("石鹸屋", "石鹸屋"),
    ("石碱屋", "石鹸屋"),
    ("满福神社", "満福神社"),
    ("舞风", "舞風"),
    ("京都幻想剧团", "京都幻想劇団"),
    ("TAMUSIC", "TAMUSIC"),
    ("Foxtail-Grass Studio", "Foxtail-Grass Studio"),
    ("ShibayanRecords", "ShibayanRecords"),
    ("Halozy", "Halozy"),
    ("ZYTOKINE", "ZYTOKINE"),
    ("Demetori", "Demetori"),
    ("Unlucky Morpheus", "Unlucky Morpheus"),
    ("GET IN THE RING", "GET IN THE RING"),
    ("Innocent Key", "Innocent Key"),
    ("C-CLAYS", "C-CLAYS"),
    ("K2 SOUND", "K2 SOUND"),
    ("TUMENECO", "TUMENECO"),
    ("Sync.Art's", "Sync.Art's"),
    ("Foreground Eclipse", "Foreground Eclipse"),
    ("Draw the Emotional", "Draw the Emotional"),
    ("dBu music", "dBu music"),
    ("Pizuya's Cell", "Pizuya's Cell"),
    ("発熱巫女〜ず", "発熱巫女〜ず"),
    ("发热情巫女", "発熱巫女〜ず"),
    ("六弦アリス", "六弦アリス"),
    ("六弦爱丽丝", "六弦アリス"),
    ("TatshMusicCircle", "TatshMusicCircle"),
    ("少女理论观测所", "少女理論観測所"),
    ("铁腕原子", "鉄腕トカゲ探検隊"),
    ("街角麻婆豆", "街角麻婆豆"),
    ("狐梦想屋", "狐夢想屋"),
    ("文鸟堂", "文鳥堂"),
    ("AQUASTYLE", "AQUASTYLE"),
    ("莓坊主", "苺坊主"),
    ("あんかけスパ", "あんかけスパ"),
    ("二色幽紫蝶", "二色幽紫蝶"),
    ("Re零同人社", "Re零同人社"),
    ("Yonder Voice", "Yonder Voice"),
    ("疯帽子茶会", "疯帽子茶会"),
    ("幻想诗篇", "幻想诗篇"),
    ("魅知幻想旅社", "魅知幻想旅社"),
    ("东方保育所", "東方保育所"),
    ("黄昏酒场", "黄昏酒場"),
    ("彩音", "彩音 〜xi-on〜"),
    ("Amateras Records", "Amateras Records"),
    ("TaNaBaTa", "TaNaBaTa"),
    ("SWING HOLIC", "SWING HOLIC"),
    ("Eurobeat Union", "Eurobeat Union"),
    ("Tokyo Active NEETs", "東京アクティブNEETs"),
    ("东京活跃NEETs", "東京アクティブNEETs"),
    ("交响活跃NEETs", "交響アクティブNEETs"),
    ("幽闭乐祭", "幽閉樂祭"),
    ("IOSYS", "イオシス"),
    ("SOUND∞HOLIC", "SOUND HOLIC"),
    ("Active NEETs", "アクティブNEETs"),
    ("ZYTOKINE", "サイコカイン"),
    ("领带社", "AQUASTYLE"),
    ("Team Shanghai Alice", "上海アリス幻樂団"),
    ("Twilight Frontier", "黄昏フロンティア"),
    ("Frontier Aja", "フロンティアチャイルド"),
    ("Team Ladybug", "Team Ladybug"),
    ("Unknown X", "Unknown X"),
    ("NextNinja", "NextNinja"),
    ("Good Smile Company", "グッドスマイルカンパニー"),
    ("Gift", "Gift"),
    ("东方Project中国社群", ""),
    ("囧仙子", "囧仙"),
    ("兔子社", "兔子社"),
    ("天秤亭", "天秤亭"),
    ("墨兰花语", "墨兰花语"),
    ("零次元", "零次元"),
    ("东方吃喝睡", "东方吃喝睡"),
    ("Crest", "Crest"),
    ("Floating Cloud", "Floating Cloud"),
    ("Halozy", "Halozy"),
    ("DDBY", "DDBY"),
    ("UI-70", "UI-70"),
    ("WAVE", "WAVE"),
    ("mintea", "mintea"),
    ("Liz Triangle", "Liz Triangle"),
    ("IOSYS", "IOSYS"),
    ("Studio “Syrup Comfiture”", "Studio “Syrup Comfiture”"),
    ("Syrup Comfiture", "Syrup Comfiture"),
    ("CYTOKINE", "CYTOKINE"),
    ("こなぐすり", "こなぐすり"),
    ("SOUND CYCLONE", "SOUND CYCLONE"),
    ("幽閉サテライト", "幽閉サテライト"),
    ("Riverside", "Riverside"),
    ("凋叶棕", "凋叶棕"),
    ("SOUND HOLIC", "SOUND HOLIC"),
    ("Stack", "Stack"),
    ("森罗万象", "森羅万象"),
    ("Butaotome", "豚乙女"),
    ("NJK Record", "NJK Record"),
    ("A-One", "A-One"),
    ("Halozy", "Halozy"),
    ("Kitsune's Workshop", "狐の工作室"),
    ("狐之工作室", "狐の工作室"),
]

# Classic high-notability Touhou doujin works (animations, games, hand-drawn, songs)
FAMOUS_DOUJIN_WORKS: list[tuple[str, str]] = [
    ("幻想万华镜", "幻想万華鏡"),
    ("梦想夏乡", "夢想夏郷"),
    ("秘封活动记录", "秘封活動記録"),
    ("东方幼灵梦", "東方幼霊夢"),
    ("东方灵灵梦", "東方霊々夢"),
    ("东方夜雀食堂", "東方夜雀食堂"),
    ("东方月神夜", "Touhou Luna Nights"),
    ("红魔城传说", "紅魔城伝説"),
    ("红魔城蕾米莉亚", "紅魔城レミリア"),
    ("东方年代记", "東方年代記"),
    ("东方人形剧", "東方人形劇"),
    ("东方自然愈", "東方自然癒"),
    ("东方幕华祭", "東方幕華祭"),
    ("不可思议的幻想乡", "不思議の幻想郷"),
    ("东方红辉心", "東方紅輝心"),
    ("东方苍神缘起", "東方蒼神縁起"),
    ("东方迷宫", "東方の迷宮"),
    ("东方梦终剧", "東方夢終劇"),
    ("东方祈华梦", "東方祈華夢"),
    ("东方夏夜祭", "東方夏夜祭"),
    ("东方天空竞技场", "東方スカイアリーナ"),
    ("东方华彩乱战", "東方華彩乱戦"),
    ("东方弹幕神乐", "東方ダンマクカグラ"),
    ("东方归言录", "東方LostWord"),
    ("东方LostWord", "東方LostWord"),
    ("东方大炮弹", "東方キャノンボール"),
    ("东方咒术泡泡", "東方スペルバブル"),
    ("东方幻想麻将", "東方幻想麻雀"),
    ("东方M-1漫才", "東方M-1ぐらんぷり"),
    ("东方杀时间", "東方殺時間"),
    ("东方幻想乡塔防", "東方幻想郷TD"),
    ("东方深秘录", "東方深秘録"),
    ("东方凭依华", "東方憑依華"),
    ("东方异文石", "東方異文石"),
    ("东方冰之勇者记", "東方氷之勇者記"),
    ("东方醉游记", "東方酔遊記"),
    ("东方星莲船", "東方星蓮船"),
    ("恋恋的心跳大冒险", "こいしのドキドキ大冒険"),
    ("古明地恋的心跳大冒险", "古明地こいしのドキドキ大冒険"),
    ("Bad Apple!!", "Bad Apple!!"),
    ("最终鬼畜妹", "最終鬼畜妹フランドール・S"),
    ("最终鬼畜全部声", "最終鬼畜全部声"),
    ("琪露诺的完美算术教室", "チルノのパーフェクトさんすう教室"),
    ("魔理沙偷走了重要的东西", "魔理沙は大変なものを盗んでいきました"),
    ("患部止步立刻融化", "患部で止まってすぐ溶ける"),
    ("色即是空", "色は匂へど散りぬるを"),
    ("华鸟风月", "華鳥風月"),
    ("月亮与伊萨贝拉", "月に叢雲華に風"),
    ("月下丛云花映风", "月に叢雲華に風"),
    ("泡沫哀之まほろば", "泡沫、哀のまほろば"),
    ("千年幻想乡", "千年幻想郷"),
    ("红魔馆爆炸", "紅魔館爆発"),
    ("铃仙的奇妙冒险", "鈴仙の奇妙な冒険"),
    ("东方华灯宴", "东方华灯宴"),
    ("东方拜年祭", "东方拜年祭"),
    ("东方新春宴", "东方新春宴"),
    ("东方大战争", "東方大戦争"),
    ("东方口袋战争", "東方ポケット戦争"),
    ("东方萃梦想", "東方萃夢想"),
    ("东方足球", "東方サッカー"),
    ("东方玉灵姬", "東方玉霊姫"),
    ("东方幻梦笺", "東方幻夢箋"),
    ("东方光耀夜", "東方光耀夜"),
    ("东方导命树", "東方導命樹"),
    ("东方桃源宫", "東方桃源宮"),
    ("东方真珠岛", "東方真珠島"),
    ("东方海惠堂", "東方海恵堂"),
    ("东方雪莲华", "東方雪蓮華"),
    ("东方鬼葬剑", "東方鬼葬剣"),
    ("东方邪星章", "東方邪星章"),
    ("东方魔宝城", "東方魔宝城"),
    ("东方白尘记", "東方白塵記"),
    ("东方弹幕风", "東方弾幕風"),
    ("连缘Project", "連縁Project"),
]

# Classic high-notability Touhou CPs (always included in active dict!)
FAMOUS_CPS: set[str] = {
    "灵魔", "魔灵", "灵梦魔理沙", "红白黑白", "咏唱组", "禁忌咏唱组", "魔爱",
    "红魔组", "结界组", "幻想的结界组", "幽冥组", "冥界组", "主仆组", "幽妖",
    "秘封组", "莲梅", "梅莲", "秘封", "竹林组", "不死组", "辉妹", "妹辉", "永辉",
    "永远亭组", "铃辉", "帝铃", "红咲", "蕾咲", "咲蕾", "蕾芙", "红魔馆姐妹",
    "斯卡蕾特姐妹", "帕魔", "魔帕", "帕咲", "红美铃十六夜咲夜", "美咲",
    "灵紫", "紫灵", "幽紫", "紫幽", "蓝紫", "紫蓝", "蓝橙", "式神组", "八云一家",
    "冰蛙", "琪露诺大妖精", "大琪", "冰精组", "光之三妖精", "三妖精",
    "风神录组", "守矢组", "守矢一家", "早灵", "灵早", "双巫女", "乾坤组",
    "神诹", "神奈子诹访子", "文椛", "荷文", "天狗组", "秋姐妹",
    "地灵殿组", "地灵殿一家", "古明地姐妹", "觉恋", "恋觉", "空燐", "燐空",
    "地底组", "勇帕", "星熊勇仪伊吹萃香", "鬼组",
    "天衣", "衣天", "天子衣玖", "紫苑天子", "紫天", "双穷神", "依神姐妹",
    "命莲寺组", "白莲神子", "莲神", "神灵庙组", "道教组", "神布", "屠布", "青芳",
    "九十九姐妹", "正针", "辉针城组", "针正", "草根妖怪网络", "蛮影若",
    "纯赫", "赫纯", "探纯", "月都组", "绵月姐妹", "清铃",
    "隐岐奈舞里乃", "里舞", "二童子", "秘神组",
    "早八", "鬼杰劲牙", "鸡狗组", "动物灵组", "饕餮早鬼", "袿磨",
    "虹龙洞组", "千典", "龙典", "百百世龙",
    "灵梦早苗", "魔理沙爱丽丝", "灵梦萃香", "灵梦华扇", "灵梦小铃",
    "灵梦阿求", "阿求小铃", "铃阿", "小町映姬", "黑白组", "黑白红白",
    "骚灵三姐妹", "普莉兹姆利巴三姐妹", "梅蒂欣铃仙", "鸟兽伎乐", "幽响米",
    "恋心", "秦心恋", "觉蕾", "芙恋", "二妹恋", "吸血鬼姐妹",
}

# Classic high-notability Touhou memes (always included in active dict!)
FAMOUS_MEMES: list[tuple[str, str, Optional[str]]] = [
    ("DA☆ZE", "", "daze"),
    ("抱头蹲防", "", "bào tóu dūn fáng"),
    ("ZUN帽", "", "zun mào"),
    ("早苗开海", "", "zǎo miáo kāi hǎi"),
    ("此生无悔入东方", "", "cǐ shēng wú huǐ rù dōng fāng"),
    ("来世愿生幻想乡", "", "lái shì yuàn shēng huàn xiǎng xiāng"),
    ("过气车万", "", "guò qì chē wàn"),
    ("东方过气了", "", "dōng fāng guò qì le"),
    ("油库里", "ゆっくり", "yóu kù lǐ"),
    ("ゆっくりしていってね", "", "yukkuri shiteitte ne"),
    ("幻想乡最强", "", "huàn xiǎng xiāng zuì qiáng"),
    ("琪露诺的算数教室", "", "qí lù nuò de suàn shù jiào shì"),
    ("威严满满", "", "wēi yán mǎn mǎn"),
    ("咲夜垫了", "", "xiào yè diàn le"),
    ("隙间警告", "", "xì jiān jǐng gào"),
    ("十七岁", "", "shí qī suì"),
    ("永远的十七岁", "", "yǒng yuǎn de shí qī suì"),
    ("博丽神社的赛钱箱", "", "bó lì shén shè de sài qián xiāng"),
    ("极限借走", "", "jí xiàn jiè zǒu"),
    ("直到死掉为止借走", "", "zhí dào sǐ diào wéi zhǐ jiè zǒu"),
    ("魔炮", "", "mó pào"),
    ("极限火花", "", "jí xiàn huǒ huā"),
    ("梦想封印", "", "mèng xiǎng fēng yìn"),
    ("砸瓦鲁多", "", "zá wǎ lǔ duō"),
    ("红魔馆爆炸", "", "hóng mó guǎn bào zhà"),
    ("红魔馆日常爆炸", "", "hóng mó guǎn rì cháng bào zhà"),
    ("姆Q", "むきゅー", "mǔ q"),
    ("帕琪哮喘", "", "pà qí xiào chuǎn"),
    ("半人半灵", "", "bàn rén bàn líng"),
    ("罪袋", "", "zuì dài"),
    ("恋恋的帽子", "", "liàn liàn de mào zi"),
    ("古明地觉的眼", "", "gǔ míng dì jué de yǎn"),
    ("阿燐推车", "", "ā lín tuī chē"),
    ("阿空核弹", "", "ā kōng hé dàn"),
    ("核融合", "", "hé róng hé"),
    ("圣白莲飙车", "", "shèng bái lián biāo chē"),
    ("嫦娥你在看吗", "", "cháng é nǐ zài kàn ma"),
    ("纯狐杀嫦娥", "", "chún hú shā cháng é"),
    ("隐岐奈轮椅", "", "yǐn qí nài lún yǐ"),
    ("一莲二幽三大八", "", "yī lián èr yōu sān dà bā"),
    ("东方三大巨头", "", "dōng fāng sān dà jù tóu"),
    ("四重存在", "", "sì chóng cún zài"),
    ("不要在幻想乡寻找常识", "", "bú yào zài huàn xiǎng xiāng xún zhǎo cháng shí"),
    ("不能被常识所束缚", "", "bù néng bèi cháng shí suǒ shù fù"),
    ("早苗的常识", "", "zǎo miáo de cháng shí"),
    ("好久不见的东方", "", "hǎo jiǔ bú jiàn de dōng fāng"),
    ("ZUN啤酒", "", "zun pí jiǔ"),
    ("ZUN颜", "", "zun yán"),
    ("画星星", "", "huà xīng xīng"),
    ("秘封贴贴", "", "mì fēng tiē tiē"),
    ("幻想乡的常识", "", "huàn xiǎng xiāng de cháng shí"),
    ("红茶红魔馆", "", "hóng chá hóng mó guǎn"),
    ("东方警察", "", "dōng fāng jǐng chá"),
    ("云东方", "", "yún dōng fāng"),
    ("东方云玩家", "", "dōng fāng yún wán jiā"),
    ("一设厨", "", "yī shè chú"),
    ("二设厨", "", "èr shè chú"),
    ("打飞机", "", "dǎ fēi jī"),
    ("避弹", "", "bì dàn"),
    ("底力", "", "dǐ lì"),
    ("背板", "", "bèi bǎn"),
    ("撞弹", "", "zhuàng dàn"),
    ("扭弹", "", "niǔ dàn"),
    ("一命通关", "", "yī mìng tōng guān"),
    ("无续关通关", "", "wú xù guān tōng guān"),
    ("连击", "", "lián jī"),
    ("Lunatic", "", "lunatic"),
    ("Extra", "", "extra"),
    ("Phantasm", "", "phantasm"),
]

# Classic high-notability Touhou events
FAMOUS_EVENTS: list[tuple[str, str]] = [
    ("博丽神社例大祭", "博麗神社例大祭"),
    ("博丽神社秋季例大祭", "博麗神社秋季例大祭"),
    ("东方红楼梦", "東方紅楼夢"),
    ("红楼梦", "紅楼夢"),
    ("Comic Market", "コミックマーケット"),
    ("春例", "春例"),
    ("秋例", "秋例"),
    ("魅知幻想博览会", "魅知幻想博览会"),
    ("上海THO", "上海THO"),
    ("北京THO", "北京THO"),
    ("广州THO", "广州THO"),
    ("成都THO", "成都THO"),
    ("武汉THO", "武汉THO"),
    ("南京THO", "南京THO"),
    ("杭州THO", "杭州THO"),
    ("深圳THO", "深圳THO"),
    ("重庆THO", "重庆THO"),
    ("西安THO", "西安THO"),
    ("天津THO", "天津THO"),
    ("苏州THO", "苏州THO"),
    ("长沙THO", "长沙THO"),
    ("合肥THO", "合肥THO"),
    ("哈尔滨THO", "哈尔滨THO"),
    ("沈阳THO", "沈阳THO"),
    ("青岛THO", "青岛THO"),
    ("厦门THO", "厦门THO"),
    ("台湾THO", "台湾THO"),
    ("香港THO", "香港THO"),
    ("东方LiveBox", "东方LiveBox"),
    ("东方LiveParty", "东方LiveParty"),
    ("东方华灯宴", "东方华灯宴"),
    ("东方永夜祭", "東方永夜祭"),
    ("东方崇敬祭", "東方崇敬祭"),
    ("东方名华祭", "東方名華祭"),
    ("东方乐祭", "東方樂祭"),
    ("大九州东方祭", "大九州東方祭"),
    ("东方星莲祭", "東方星蓮祭"),
    ("科学世纪的咖啡座", "科学世紀のカフェテラス"),
    ("大·东方Project展", "大・東方Project展"),
    ("Flowering Night", "Flowering Night"),
    ("博丽神社歌祭", "博麗神社うた祭"),
    ("东方Project人气投票", "東方Project人気投票"),
    ("中文东方人气投票", "中文东方人气投票"),
    ("日文东方人气投票", "東方Project人気投票"),
    ("THO", "THO"),
    ("COMICUP", "COMICUP"),
    ("M3", "M3"),
    ("COMIC1", "COMIC1"),
    ("VR空气例大祭", "VR空気例大祭"),
    ("东方Only", "东方Only"),
    ("秘封Only", "秘封Only"),
]

# Classic high-notability Touhou tools
FAMOUS_TOOLS: list[tuple[str, str, Optional[str]]] = [
    ("thprac", "", "thprac"),
    ("thcrap", "", "thcrap"),
    ("东方弹幕风", "東方弾幕風", "dōng fāng dàn mù fēng"),
    ("弹幕风", "弾幕風", "dàn mù fēng"),
    ("VsyncPatch", "", "vsyncpatch"),
    ("vpatch", "", "vpatch"),
    ("东方回映录", "", "dōng fāng huí yìng lù"),
    ("RPYVIEW", "", "rpyview"),
    ("thwatch", "", "thwatch"),
    ("thinput", "", "thinput"),
    ("ThScoreFileConverter", "", "thscorefileconverter"),
    ("THBTool", "", "thbtool"),
    ("SokuRoll", "", "sokuroll"),
    ("SokuLobbies", "", "sokulobbies"),
    ("Autopunch", "", "autopunch"),
    ("Giugno", "", "giugno"),
    ("Touhou Patch Center", "", "touhou patch center"),
    ("Maribel Hearn", "", "maribel hearn"),
    ("Royalflare", "", "royalflare"),
    ("Lunarcast", "", "lunarcast"),
    ("东方非想天则联机工具", "", "dōng fāng fēi xiǎng tiān zé lián jī gōng jù"),
    ("东方STG练习器", "", "dōng fāng stg liàn xí qì"),
    ("东方汉化补丁", "", "dōng fāng hàn huà bǔ dīng"),
    ("通用练习器", "", "tōng yòng liàn xí qì"),
    ("星莲船专用修改器", "", "xīng lián chuán zhuān yòng xiū gǎi qì"),
    ("东方STG游戏数据监视器", "", "dōng fāng stg yóu xì shù jù jiān shì qì"),
]

# Classic high-notability Touhou fan characters
FAMOUS_FAN_CHARS: list[tuple[str, str, Optional[str]]] = [
    ("青灵梦", "青霊夢", "qīng líng mèng"),
    ("蓝灵梦", "青霊夢", "lán líng mèng"),
    ("先代巫女", "先代巫女", "xiān dài wū nǚ"),
    ("博丽先代", "博麗先代", "bó lì xiān dài"),
    ("EX露米娅", "EXルーミア", "ex lù mǐ yà"),
    ("黑魔理沙", "黒魔理沙", "hēi mó lǐ shā"),
    ("红魔馆妖精女仆", "紅魔館の妖精メイド", "hóng mó guǎn yāo jīng nǚ pú"),
    ("毛玉", "毛玉", "máo yù"),
    ("油库里灵梦", "ゆっくり霊夢", "yóu kù lǐ líng mèng"),
    ("油库里魔理沙", "ゆっくり魔理沙", "yóu kù lǐ mó lǐ shā"),
    ("机械魔理沙", "", "jī xiè mó lǐ shā"),
    ("幼灵梦", "幼霊夢", "yòu líng mèng"),
    ("恋恋子", "", "liàn liàn zǐ"),
    ("露米娅EX", "ルーミアEX", "lù mǐ yà ex"),
    ("博丽魅魔", "", "bó lì mèi mó"),
    ("红美铃子", "", "hóng měi líng zǐ"),
    ("上海人偶", "上海人形", "shàng hǎi rén ǒu"),
    ("蓬莱人偶", "蓬莱人形", "péng lái rén ǒu"),
    ("歌利亚人偶", "ゴリアテ人形", "gē lì yà rén ǒu"),
    ("大江户人偶", "大江戸人形", "dà jiāng hù rén ǒu"),
]

# ---------------------------------------------------------------------------
# Section Scrapers (THBWiki -> list[DictItem])
# ---------------------------------------------------------------------------

def scrape_common_words(client: THBWikiClient) -> list[DictItem]:
    items: list[DictItem] = []
    for cn, jp, code, cw, jw in CURATED_COMMON_WORDS:
        items.append(DictItem(
            section="常用詞", subsection="", cn=cn, jp=jp, code=code,
            cn_weight=cw, jp_weight=jw, in_active=True, in_full=True,
        ))
    # Also fetch 简称与英文称呼 for official English abbreviations/short titles
    wt_map = client.get_pages_wikitext(["简称与英文称呼"], "abbrev")
    wt = wt_map.get("简称与英文称呼", "")
    for line in wt.splitlines():
        if not line.startswith("|") or line.startswith(("|-", "|}", "|+")):
            continue
        cells = [clean_wikitext_inline(c) for c in line[1:].split("||")]
        if len(cells) >= 6:
            cn_name = cells[0].strip()
            en_abbr = cells[5].split("\n")[0].strip()
            # Emit iconic English short codes for official games (EoSD, PoFV, MoF, UFO, LoLK, HSiFS, WBaWC, UDoALG, etc.).
            # Skip 1-2 letter acronyms (IN, MS, SA, TD, HM, UM, FW) and 3-letter pure-consonant codes (LLS, PCB, STB, SWR, DDC, SFW)
            # that hijack full-pinyin 简拼 or collide with double-pinyin codes.
            if cn_name.startswith("东方") and (
                re.fullmatch(r"[A-Za-z]{4,8}", en_abbr)
                or (re.fullmatch(r"[A-Za-z]{3}", en_abbr) and re.search(r"[aeiouAEIOU]", en_abbr))
            ):
                items.append(DictItem(
                    section="常用詞", subsection="官方簡稱", cn=cn_name, jp="",
                    code=en_abbr.lower(), cn_weight=120, jp_weight=0,
                    in_active=True, in_full=True,
                ))
    return items


def scrape_official_games(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL official games TH01-TH20 (including TH20 东方锦上京!) from 分类:官方游戏."""
    members = client.get_category_members("分类:官方游戏", with_info=False, namespaces="0")
    titles = [m["title"] for m in members if m["title"] != "东方Project旧作CD"]
    # Ensure TH20 is always included
    if "东方锦上京" not in titles:
        titles.append("东方锦上京")

    wt_map = client.get_pages_wikitext(titles, "official_games")

    parsed_games: list[tuple[str, float, str, str, str, str, str]] = []
    # (group: '整數作'|'小數作'|'旧五作', seq_num, cn_full, cn_short, jp_short, jp_full, extra_short)
    for title in titles:
        wt = wt_map.get(title, "")
        if not wt:
            continue
        info = extract_infobox_fields(wt, ["官方游戏信息"])
        if not info:
            continue
        cn_full_raw = clean_wikitext_inline(info.get("中文名", title))
        jp_full_raw = clean_wikitext_inline(info.get("日文名", ""))
        cn_short = clean_wikitext_inline(info.get("中文简称", ""))
        seq_str = clean_wikitext_inline(info.get("序号", ""))
        is_int = clean_wikitext_inline(info.get("整数作", ""))
        cat_cls = clean_wikitext_inline(info.get("分类", ""))

        try:
            seq_num = float(re.search(r"\d+(?:\.\d+)?", seq_str).group(0)) if seq_str else 99.0
        except Exception:
            seq_num = 99.0

        # Split main title before `～` or `~`
        cn_main = re.split(r"[\s　]*[～~]", cn_full_raw)[0].strip() or title
        jp_main = re.split(r"[\s　]*[～~]", jp_full_raw)[0].strip() if jp_full_raw else ""

        # Determine group
        if seq_num <= 5.0 or "旧作" in cat_cls:
            group = "旧五作"
        elif is_int == "是" or (seq_num >= 6.0 and seq_num.is_integer()):
            group = "整數作"
        else:
            group = "小數作"

        # Clean full JP title (keep fullwidth space + ～ + subtitle, matching original dict!)
        jp_full = jp_full_raw.strip()
        if jp_full and "～" in jp_full:
            left, right = jp_full.split("～", 1)
            jp_full = f"{left.strip()}　～ {right.strip()}"

        # Parse comma-separated abbreviations cleanly (e.g. "红魔乡，红" -> ["红魔乡"],
        # "DS文花帖，文花帖DS，DS" -> ["文花帖DS", "DS文花帖"])
        cn_shorts = [
            p.strip() for p in re.split(r"[，,、/／\n]", cn_short)
            if p.strip()
            and len(p.strip()) >= 2
            and not (p.strip().isascii() and len(p.strip()) <= 2)
            and p.strip() != cn_main
        ]
        # Prefer standard form (e.g. 文花帖DS before DS文花帖)
        cn_shorts.sort(key=lambda x: (1 if x.startswith("DS") else 0))

        # Derive JP short abbreviation (e.g. 東方紅魔郷 -> 紅魔郷, 東方錦上京 -> 錦上京)
        primary_short = cn_shorts[0] if cn_shorts else ""
        jp_short = ""
        if jp_main.startswith("東方") and primary_short and cn_main.startswith("东方"):
            jp_short = jp_main[2:].strip()
        elif primary_short and jp_main and jp_main != primary_short:
            if primary_short == "天邪鬼" and "アマノジャク" in jp_main:
                jp_short = "アマノジャク"
            elif primary_short == "噩梦日记" and "ナイトメアダイアリー" in jp_main:
                jp_short = "ナイトメアダイアリー"

        parsed_games.append((group, seq_num, cn_main, cn_shorts, jp_main, jp_short, jp_full))

    # Sort cleanly: 整數作 (TH06..TH20), 小數作 (TH7.5..TH18.5), 旧五作 (TH01..TH05)
    group_order = {"整數作": 0, "小數作": 1, "旧五作": 2}
    parsed_games.sort(key=lambda x: (group_order[x[0]], x[1]))

    items: list[DictItem] = []
    for group, seq_num, cn_main, cn_shorts, jp_main, jp_short, jp_full in parsed_games:
        # 1. Main title CN + JP (e.g. 东方锦上京 + 東方錦上京)
        items.append(DictItem(
            section="官方遊戲", subsection=group, cn=cn_main, jp=jp_main,
            cn_weight=W_GAME_CN, jp_weight=W_GAME_JP, in_active=True, in_full=True,
        ))
        # 2. Short title(s) CN + JP (e.g. 锦上京 + 錦上京, 文花帖DS)
        for idx_s, sh in enumerate(cn_shorts):
            if not is_usable_term(sh, max_len=20):
                continue
            items.append(DictItem(
                section="官方遊戲", subsection=group, cn=sh, jp=(jp_short if idx_s == 0 else ""),
                cn_weight=W_GAME_SHORT_CN, jp_weight=(W_GAME_JP if idx_s == 0 else 0),
                in_active=True, in_full=True,
            ))
        # 3. Full JP title with subtitle sharing cn_main's pinyin!
        if jp_full and jp_full != jp_main:
            # We pass cn=cn_main as source for code? Better: compute code from cn_main later
            # by attaching a special marker or letting main loop share code.
            items.append(DictItem(
                section="官方遊戲", subsection=group, cn=jp_full, jp="",
                code=f"__FROM_CN__:{cn_main}",
                cn_weight=W_GAME_FULL_JP, jp_weight=0, in_active=True, in_full=True,
            ))
        # Special case preserved from original dict: 妖精大战争 also maps 东方三月精 -> 妖精大戦争　～ 東方三月精
        if cn_main == "妖精大战争":
            items.append(DictItem(
                section="官方遊戲", subsection=group, cn="东方三月精", jp="東方三月精",
                cn_weight=W_GAME_SHORT_CN, jp_weight=W_GAME_JP, in_active=True, in_full=True,
            ))
            items.append(DictItem(
                section="官方遊戲", subsection=group, cn="妖精大戦争　～ 東方三月精", jp="",
                code="__FROM_CN__:东方三月精",
                cn_weight=W_GAME_FULL_JP, jp_weight=0, in_active=True, in_full=True,
            ))

    return items


def scrape_official_characters(client: THBWikiClient) -> tuple[list[DictItem], list[DictItem]]:
    """Scrape ALL Windows (TH06-TH20 + Print/CD) and PC-98 (TH01-TH05) official characters + titles."""
    # 1. Fetch & expand 官方角色列表/角色数据 (authoritative chronological master list!)
    wt_data = client.get_pages_wikitext(["官方角色列表/角色数据"], "char_data").get("官方角色列表/角色数据", "")
    expanded_data = client.expand_templates("char_data_expanded", wt_data) if wt_data else ""

    # Also fetch 分类:官方角色 and 分类:旧作角色 as completeness safety nets
    cat_win = client.get_category_members("分类:官方角色", with_info=False, namespaces="0")
    cat_pc98 = client.get_category_members("分类:旧作角色", with_info=False, namespaces="0")

    pc98_pages: set[str] = {m["title"] for m in cat_pc98 if "/" not in m["title"]}
    win_pages: set[str] = {
        m["title"] for m in cat_win
        if "/" not in m["title"] and not m["title"].startswith("官方角色")
    }

    # Parse chronological order and aliases from expanded 官方角色列表/角色数据
    ordered_chars: list[tuple[str, bool, list[str]]] = []  # (page_title, is_pc98, aliases)
    seen_char_pages: set[str] = set()
    current_work = ""
    pc98_works = {"东方灵异传", "东方封魔录", "东方梦时空", "东方幻想乡", "东方怪绮谈"}

    for line in expanded_data.splitlines():
        s = line.strip()
        if not s or s.startswith("<!--"):
            continue
        if s.startswith("==="):
            current_work = s.strip("= ").strip()
            continue
        if s.startswith("=="):
            continue
        parts = [p.strip() for p in s.split(",")]
        if len(parts) < 9:
            continue
        raw_page = clean_wikitext_inline(parts[0])
        if not raw_page or "#" in raw_page or "/" in raw_page:
            continue
        tags = parts[9] if len(parts) > 9 else ""
        is_pc98 = ("旧作" in tags) or (current_work in pc98_works) or ("旧作角色" in raw_page)
        aliases_raw = parts[7] if len(parts) > 7 else ""
        aliases = [a.strip() for a in re.split(r"[，,、/]", aliases_raw) if a.strip()]
        if raw_page not in seen_char_pages:
            seen_char_pages.add(raw_page)
            ordered_chars.append((raw_page, is_pc98, aliases))

    # Append any characters present in categories that weren't in 角色数据
    for p in sorted(win_pages):
        if p not in seen_char_pages:
            seen_char_pages.add(p)
            ordered_chars.append((p, False, []))
    for p in sorted(pc98_pages):
        if p not in seen_char_pages:
            seen_char_pages.add(p)
            ordered_chars.append((p, True, []))

    # Batch-fetch wikitext of ALL official character pages for `{{官方角色信息}}`
    all_char_titles = [c[0] for c in ordered_chars]
    char_wt_map = client.get_pages_wikitext(all_char_titles, "official_chars")

    # Fetch 称号模板目录 (HTML) -> ALL official character titles (CN + JP)!
    titles_html = client.get_parsed_html("称号模板目录")
    titles_by_char: dict[str, list[tuple[str, str]]] = {}  # char_key -> [(cn_title, jp_title)]
    if titles_html:
        soup = BeautifulSoup(titles_html, "html.parser")
        for tbl in soup.find_all("table", class_="wikitable"):
            trs = tbl.find_all("tr")
            if len(trs) < 3:
                continue
            header_text = trs[0].get_text(" ", strip=True)
            if not header_text.endswith("称号"):
                continue
            char_key = header_text[:-2].strip()
            bucket = titles_by_char.setdefault(char_key, [])
            seen_t: set[tuple[str, str]] = set()
            for tr in trs[2:]:
                cells = [td.get_text(" ", strip=True) for td in tr.find_all(["td", "th"])]
                if len(cells) >= 3:
                    jp_t = cells[1].strip()
                    cn_t = cells[2].strip()
                    # Strip trailing English gloss in parens like `乐园的可爱萨满（Shaman）`
                    cn_t = re.sub(r"[（(][A-Za-z\s\-]+[）)]\s*$", "", cn_t).strip()
                    if cn_t and cn_t != "-" and "缺少参数" not in cn_t and "缺少参数" not in jp_t and (cn_t, jp_t) not in seen_t:
                        seen_t.add((cn_t, jp_t))
                        bucket.append((cn_t, jp_t))

    # Build helper to match a character full name to its key in `titles_by_char`
    def _pop_titles_for(cn_name: str, page_title: str) -> list[tuple[str, str]]:
        candidates = [cn_name, page_title, strip_disambig(page_title)]
        if "·" in cn_name:
            candidates.append(cn_name.split("·", 1)[0])
        if cn_name == "莉莉霍瓦特":
            candidates.append("Lily")
        if cn_name == "娜兹玲":
            candidates.append("Naz")
        if cn_name == "水桥帕露西":
            candidates.append("水桥")
        if cn_name == "玛艾露贝莉·赫恩":
            candidates.extend(["赫恩", "梅莉"])
        if cn_name == "姬海棠果":
            candidates.append("姬海棠")
        if cn_name == "二岩猯藏":
            candidates.append("二岩")
        if cn_name == "维缦·浅间":
            candidates.append("维缦")
        if cn_name == "渡里贝子":
            candidates.append("渡里")
        for cand in candidates:
            if cand in titles_by_char:
                return titles_by_char.pop(cand)
        return []

    win_items: list[DictItem] = []
    pc98_items: list[DictItem] = []

    # Map curated nicknames by character
    nick_by_char: dict[str, list[tuple[str, Optional[str], int]]] = {}
    for nick, owner, code_ov, wt in CURATED_CHAR_NICKNAMES:
        nick_by_char.setdefault(owner, []).append((nick, code_ov, wt))

    for page_title, is_pc98, aliases in ordered_chars:
        wt = char_wt_map.get(page_title, "")
        info = extract_infobox_fields(wt, ["官方角色信息", "旧作角色信息"])
        cn_name = strip_disambig(page_title)
        if not is_usable_term(cn_name, max_len=30):
            continue
        # Skip duplicate old-work copies of Reimu/Marisa/Alice/Yuuka under PC-98
        # (their names are already in Windows section; keep unique PC-98 chars!)
        if is_pc98 and cn_name in ("博丽灵梦", "雾雨魔理沙", "爱丽丝"):
            continue

        # Extract Japanese original name
        jp_raw = info.get("日文名", "")
        jp_name = clean_jp_name(jp_raw)
        # Remove fullwidth space between surname & given name (博麗　霊夢 -> 博麗霊夢)
        jp_name = jp_name.replace("　", "").replace(" ", "")
        # Keep only first line if multiple variants listed
        jp_name = re.split(r"[/／、,，]", jp_name)[0].strip()

        sec = "旧作角色" if is_pc98 else "官方角色"
        target = pc98_items if is_pc98 else win_items
        w_cn = W_CHAR_PC98_CN if is_pc98 else W_CHAR_CN
        w_jp = W_CHAR_JP

        # 1. Main CN + JP name
        target.append(DictItem(
            section=sec, subsection=cn_name, cn=cn_name, jp=jp_name,
            cn_weight=w_cn, jp_weight=w_jp, in_active=True, in_full=True,
        ))

        # 2. Alternative translations from infobox `其他译名`
        alt_raw = clean_wikitext_inline(info.get("其他译名", ""))
        if alt_raw:
            for alt in re.split(r"[、，,/／\n]", alt_raw):
                alt = strip_disambig(alt.strip())
                if alt and alt != cn_name and is_usable_term(alt, max_len=24) and _CJK_RE.search(alt):
                    target.append(DictItem(
                        section=sec, subsection=cn_name, cn=alt, jp="",
                        cn_weight=110, jp_weight=0, in_active=True, in_full=True,
                    ))

        # 3. Short given-name splits for famous multi-part names (e.g. 博丽灵梦->灵梦, 爱丽丝·玛格特洛依德->爱丽丝)
        if "·" in cn_name:
            parts_cn = [p.strip() for p in cn_name.split("·") if p.strip()]
            parts_jp = [p.strip() for p in jp_name.split("・") if p.strip()] if "・" in jp_name else []
            if len(parts_cn) >= 2 and len(parts_cn[0]) >= 2 and is_usable_term(parts_cn[0]):
                jp0 = parts_jp[0] if parts_jp else ""
                target.append(DictItem(
                    section=sec, subsection=cn_name, cn=parts_cn[0], jp=jp0,
                    cn_weight=W_CHAR_SHORT_CN, jp_weight=95, in_active=True, in_full=True,
                ))
            if len(parts_cn) == 2 and len(parts_cn[1]) >= 4 and is_usable_term(parts_cn[1]):
                jp1 = parts_jp[1] if len(parts_jp) == 2 else ""
                target.append(DictItem(
                    section=sec, subsection=cn_name, cn=parts_cn[1], jp=jp1,
                    cn_weight=130, jp_weight=80, in_active=True, in_full=True,
                ))
        elif cn_name == "博丽灵梦":
            target.append(DictItem(section=sec, subsection=cn_name, cn="灵梦", jp="霊夢", cn_weight=200, jp_weight=100))
        elif cn_name == "雾雨魔理沙":
            target.append(DictItem(section=sec, subsection=cn_name, cn="魔理沙", jp="魔理沙", cn_weight=200, jp_weight=100))
        elif cn_name == "十六夜咲夜":
            target.append(DictItem(section=sec, subsection=cn_name, cn="咲夜", jp="咲夜", cn_weight=180, jp_weight=100))

        # 4. Curated nicknames (from original touhou.dict.yaml)
        for nick, code_ov, n_wt in nick_by_char.pop(cn_name, []):
            target.append(DictItem(
                section=sec, subsection=cn_name, cn=nick, jp="", code=code_ov,
                cn_weight=n_wt, jp_weight=0, in_active=True, in_full=True,
            ))

        # 5. Aliases from 官方角色列表/角色数据 (filter out generic everyday words cleanly)
        for al in aliases:
            al = strip_disambig(al)
            if al and al != cn_name and is_usable_term(al, max_len=16) and len(al) >= 2:
                target.append(DictItem(
                    section=sec, subsection=cn_name, cn=al, jp="",
                    cn_weight=W_CHAR_ALIAS, jp_weight=0, in_active=True, in_full=True,
                ))

        # 6. Official character titles from 称号模板目录 (CN + JP paired!)
        for cn_t, jp_t in _pop_titles_for(cn_name, page_title):
            if is_usable_term(cn_t, max_len=36):
                target.append(DictItem(
                    section=sec, subsection=cn_name, cn=cn_t, jp=jp_t,
                    cn_weight=W_TITLE_CN, jp_weight=W_TITLE_JP, in_active=True, in_full=True,
                ))

    # Any remaining unmatched character titles from 称号模板目录
    for char_key, tlist in sorted(titles_by_char.items()):
        for cn_t, jp_t in tlist:
            if is_usable_term(cn_t, max_len=36):
                win_items.append(DictItem(
                    section="官方角色", subsection=char_key, cn=cn_t, jp=jp_t,
                    cn_weight=W_TITLE_CN, jp_weight=W_TITLE_JP, in_active=True, in_full=True,
                ))

    # Any remaining curated nicknames whose owner wasn't matched verbatim
    for owner, nlist in nick_by_char.items():
        for nick, code_ov, n_wt in nlist:
            win_items.append(DictItem(
                section="官方角色", subsection=owner, cn=nick, jp="", code=code_ov,
                cn_weight=n_wt, jp_weight=0, in_active=True, in_full=True,
            ))

    return win_items, pc98_items


def scrape_official_music(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL official music CDs and ALL official game/CD BGM tracks (TH01-TH20 + CDs)."""
    items: list[DictItem] = []

    # 1. Official Music CDs (album titles)
    cd_members = client.get_category_members("分类:官方音乐CD", with_info=False, namespaces="0")
    cd_titles = [m["title"] for m in cd_members if "/" not in m["title"]]
    cd_wt = client.get_pages_wikitext(cd_titles, "official_music_cds")

    for title in sorted(cd_titles):
        wt = cd_wt.get(title, "")
        info = extract_infobox_fields(wt, ["官方音乐CD信息", "官方CD信息", "专辑信息", "官方作品信息"])
        cn_name = strip_disambig(title)
        jp_raw = info.get("日文名", "") or info.get("专辑原名", "") or info.get("原名", "")
        jp_name = clean_jp_name(jp_raw)
        if jp_name:
            jp_short = re.split(r"[\s　]*[～~]", jp_name)[0].strip()
        else:
            jp_short = ""
        if is_usable_term(cn_name, max_len=36):
            items.append(DictItem(
                section="官方音樂", subsection="官方音樂CD", cn=cn_name, jp=jp_short,
                cn_weight=W_MUSIC_ALBUM_CN, jp_weight=W_MUSIC_ALBUM_JP,
                in_active=True, in_full=True,
            ))
            if jp_name and jp_name != jp_short and len(jp_name) <= 64:
                items.append(DictItem(
                    section="官方音樂", subsection="官方音樂CD", cn=jp_name, jp="",
                    code=f"__FROM_CN__:{cn_name}",
                    cn_weight=W_MUSIC_ALBUM_JP, jp_weight=0,
                    in_active=True, in_full=True,
                ))

    # 2. All official game + CD music tracks from `官方音乐列表` & `官方音乐CD曲目列表`
    seen_tracks: set[tuple[str, str]] = set()
    for page_name in ("官方音乐列表", "官方音乐CD曲目列表"):
        html = client.get_parsed_html(page_name)
        if not html:
            continue
        soup = BeautifulSoup(html, "html.parser")
        for tbl in soup.find_all("table", class_="wikitable"):
            h = tbl.find_previous(["h3", "h2"])
            subsec = re.sub(r"\s*\[.*?\]\s*", "", h.get_text(" ", strip=True)) if h else page_name
            trs = tbl.find_all("tr")
            i = 0
            while i < len(trs):
                cells = [td.get_text(" ", strip=True) for td in trs[i].find_all(["td", "th"])]
                # Track CN row: col 0 is track number (digits / '-' / 'D-1' / 'N-1' / 'Ex'), col 1 is CN title
                if len(cells) >= 2 and cells[0] and re.fullmatch(r"[A-Za-z0-9\-]+", cells[0]) and cells[1]:
                    cn_title = re.sub(r"\[\d+\]", "", cells[1]).strip()
                    jp_title = ""
                    if i + 1 < len(trs):
                        next_cells = [td.get_text(" ", strip=True) for td in trs[i + 1].find_all(["td", "th"])]
                        if len(next_cells) >= 2 and not next_cells[0] and next_cells[1] not in ("位置", "原曲", "作词", "作曲", "编曲", "备注", "来源", "演唱"):
                            jp_title = re.sub(r"\[\d+\]", "", next_cells[1]).strip()
                            i += 1
                    # Normalize subtitle spacing cleanly
                    cn_title = re.sub(r"\s*～\s*", "　～ ", cn_title).strip()
                    jp_title = re.sub(r"\s*～\s*", "　～ ", jp_title).strip()

                    if is_usable_term(cn_title, max_len=56) and (cn_title, jp_title) not in seen_tracks:
                        seen_tracks.add((cn_title, jp_title))
                        items.append(DictItem(
                            section="官方音樂", subsection=subsec, cn=cn_title, jp=jp_title,
                            cn_weight=W_MUSIC_TRACK_CN, jp_weight=W_MUSIC_TRACK_JP,
                            in_active=True, in_full=True,
                        ))
                        # Also emit clean main Chinese title before `～` (e.g. `二色莲花蝶`, `少女绮想曲`, `竹取飞翔`)
                        if "～" in cn_title:
                            cn_head = cn_title.split("～", 1)[0].strip()
                            jp_head = jp_title.split("～", 1)[0].strip() if "～" in jp_title else ""
                            if len(cn_head) >= 3 and _CJK_RE.search(cn_head) and (cn_head, jp_head) not in seen_tracks:
                                seen_tracks.add((cn_head, jp_head))
                                items.append(DictItem(
                                    section="官方音樂", subsection=subsec, cn=cn_head, jp=jp_head,
                                    cn_weight=W_MUSIC_TRACK_CN + 10, jp_weight=W_MUSIC_TRACK_JP + 5,
                                    in_active=True, in_full=True,
                                ))
                i += 1

    return items


def scrape_official_books(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL official publications (setting books, manga, novels, magazines)."""
    titles_set: set[str] = set()
    for cat in ("分类:官方出版物", "分类:官方小说", "分类:官方漫画"):
        for m in client.get_category_members(cat, with_info=False, namespaces="0"):
            if "/" not in m["title"] and not m["title"].startswith("官方"):
                titles_set.add(m["title"])
    titles = sorted(titles_set)
    wt_map = client.get_pages_wikitext(titles, "official_books")

    items: list[DictItem] = []
    for title in titles:
        wt = wt_map.get(title, "")
        info = extract_infobox_fields(wt, ["官方出版物信息", "官方书籍信息", "官方漫画信息", "官方小说信息", "出版物信息"])
        cn_clean = strip_disambig(title)
        cn_full = clean_wikitext_inline(info.get("中文名", cn_clean)) or cn_clean
        jp_full = clean_jp_name(info.get("日文名", "") or info.get("原名", ""))
        cn_main = re.split(r"[\s　]*[～~]", cn_full)[0].strip() or cn_clean
        jp_main = re.split(r"[\s　]*[～~]", jp_full)[0].strip() if jp_full else ""

        if is_usable_term(cn_main, max_len=48):
            items.append(DictItem(
                section="官方書籍", subsection="", cn=cn_main, jp=jp_main,
                cn_weight=W_BOOK_CN, jp_weight=W_BOOK_JP,
                in_active=True, in_full=True,
            ))
        if cn_clean != cn_main and is_usable_term(cn_clean, max_len=48):
            items.append(DictItem(
                section="官方書籍", subsection="", cn=cn_clean, jp=jp_main,
                cn_weight=W_BOOK_CN, jp_weight=W_BOOK_JP,
                in_active=True, in_full=True,
            ))
        if jp_full and jp_full != jp_main and len(jp_full) <= 72:
            items.append(DictItem(
                section="官方書籍", subsection="", cn=jp_full, jp="",
                code=f"__FROM_CN__:{cn_main}",
                cn_weight=W_BOOK_JP, jp_weight=0,
                in_active=True, in_full=True,
            ))
        # Short names like 东方求闻史纪 -> 求闻史纪, 东方铃奈庵 -> 铃奈庵
        if cn_main.startswith("东方") and len(cn_main) >= 5 and " " not in cn_main and "Project" not in cn_main:
            short_cn = cn_main[2:]
            short_jp = jp_main[2:] if jp_main.startswith("東方") else ""
            if len(short_cn) >= 3:
                items.append(DictItem(
                    section="官方書籍", subsection="", cn=short_cn, jp=short_jp,
                    cn_weight=W_BOOK_CN - 10, jp_weight=W_BOOK_JP - 10,
                    in_active=True, in_full=True,
                ))

    # Add common Chinese book nicknames (魔理沙的魔法书, 宇佐见的魔法书, 人妖名鉴)
    for cn_b, jp_b in [
        ("魔理沙的魔法书", "The Grimoire of Marisa"),
        ("宇佐见的魔法书", "The Grimoire of Usami"),
        ("东方人妖名鉴", "東方Project人妖名鑑"),
        ("东方Project人妖名鉴 宵暗篇", "東方Project人妖名鑑 宵闇編"),
        ("东方Project人妖名鉴 常世篇", "東方Project人妖名鑑 常世編"),
        ("东方幻存神签", "東方幻存神籤"),
        ("东方醉蝶华", "東方酔蝶華"),
        ("东方智灵奇传", "東方智霊奇伝"),
        ("东方外来韦编", "東方外來韋編"),
        ("记忆幻想乡", "記憶幻想郷"),
        ("月之妖精", "月の妖精"),
    ]:
        items.append(DictItem(
            section="官方書籍", subsection="", cn=cn_b, jp=jp_b,
            cn_weight=W_BOOK_CN, jp_weight=W_BOOK_JP,
            in_active=True, in_full=True,
        ))
    return items


def scrape_spellcards_and_skills(client: THBWikiClient) -> tuple[list[DictItem], list[DictItem]]:
    """Scrape ALL official spell cards & skills (TH06-TH20 + print works) from 符卡名模板目录1/2/3."""
    spell_items: list[DictItem] = []
    skill_items: list[DictItem] = []

    # Preserve classic Alice `人形` spell cards from original touhou.dict.yaml (header note #1!)
    for cn_sc, jp_sc in CURATED_ALICE_RENXING_SPELLS:
        spell_items.append(DictItem(
            section="符卡", subsection="爱丽丝·玛格特洛依德", cn=cn_sc, jp=jp_sc,
            cn_weight=W_SPELL_CN + 5, jp_weight=W_SPELL_JP + 5,
            in_active=True, in_full=True,
        ))

    seen_sc: set[tuple[str, str]] = set()
    seen_sk: set[tuple[str, str]] = set()

    for page in ("符卡名模板目录1", "符卡名模板目录2", "符卡名模板目录3"):
        html = client.get_parsed_html(page)
        if not html:
            continue
        soup = BeautifulSoup(html, "html.parser")
        for tbl in soup.find_all("table", class_="wikitable"):
            h = tbl.find_previous(["h2", "h3"])
            work_heading = re.sub(r"\s*\[.*?\]\s*", "", h.get_text(" ", strip=True)) if h else page
            trs = tbl.find_all("tr")
            i = 1
            while i < len(trs):
                cells = [td.get_text(" ", strip=True) for td in trs[i].find_all(["td", "th"])]
                # Metadata row has 3 cells: [work-code, {{xxx符卡名|2|...}}, {{xxx符卡名|1|...}}]
                # Followed by 2-cell value row: [jp_text, cn_text]
                if len(cells) >= 3 and "{{" in cells[1] and i + 1 < len(trs):
                    key_code = cells[0].strip()
                    tmpl_str = cells[1].strip()
                    m_char = re.search(r"\{\{([^|}]+)符卡名", tmpl_str)
                    char_label = m_char.group(1).strip() if m_char else work_heading
                    val_cells = [td.get_text(" ", strip=True) for td in trs[i + 1].find_all(["td", "th"])]
                    if len(val_cells) >= 2:
                        jp_raw = val_cells[0].strip()
                        cn_raw = val_cells[1].strip()
                        if cn_raw and "缺少参数" not in cn_raw:
                            cn_clean = clean_spell_cn(cn_raw)
                            jp_clean = re.sub(r"\[\d+\]", "", jp_raw).strip()
                            if "缺少参数" in jp_clean:
                                jp_clean = ""

                            # Classify: Spell card vs Skill
                            has_quote = any(q in cn_clean or q in jp_clean for q in ("「", "『", "＊"))
                            is_skill_key = bool(re.search(r"-(?:S\d*S?|K\d+|O|T|A\d+)$", key_code))

                            if has_quote or not is_skill_key:
                                if is_usable_term(cn_clean, max_len=56) and (cn_clean, jp_clean) not in seen_sc:
                                    seen_sc.add((cn_clean, jp_clean))
                                    spell_items.append(DictItem(
                                        section="符卡", subsection=f"{work_heading} / {char_label}",
                                        cn=cn_clean, jp=jp_clean,
                                        cn_weight=W_SPELL_CN, jp_weight=W_SPELL_JP,
                                        in_active=True, in_full=True,
                                    ))
                            else:
                                if is_usable_term(cn_clean, max_len=48) and (cn_clean, jp_clean) not in seen_sk:
                                    seen_sk.add((cn_clean, jp_clean))
                                    skill_items.append(DictItem(
                                        section="技能", subsection=f"{work_heading} / {char_label}",
                                        cn=cn_clean, jp=jp_clean,
                                        cn_weight=W_SKILL_CN, jp_weight=W_SKILL_JP,
                                        in_active=True, in_full=True,
                                    ))
                    i += 2
                    continue
                i += 1

    # Preserve original Alice skills with `人形` from original touhou.dict.yaml
    for cn_sk, jp_sk in [
        ("人形操创", "人形操創"),
        ("人形无操", "人形無操"),
        ("人形置操", "人形置操"),
        ("人形振起", "人形振起"),
        ("人形归巢", "人形帰巣"),
        ("人形火葬", "人形火葬"),
        ("人形千枪", "人形千槍"),
        ("人形SP", "人形ＳＰ"),
        ("大江户炸药机关人形", "大江戸爆薬からくり人形"),
        ("Seeker Wire", "シーカーワイヤー"),
        ("人形伏兵", "人形伏兵"),
        ("人形弓兵", "人形弓兵"),
    ]:
        skill_items.append(DictItem(
            section="技能", subsection="爱丽丝·玛格特洛依德", cn=cn_sk, jp=jp_sk,
            cn_weight=W_SKILL_CN + 5, jp_weight=W_SKILL_JP + 5,
            in_active=True, in_full=True,
        ))

    return spell_items, skill_items


def scrape_incidents(client: THBWikiClient) -> list[DictItem]:
    items: list[DictItem] = []
    seen: set[str] = set()
    for cn, jp in CURATED_INCIDENTS:
        seen.add(cn)
        items.append(DictItem(
            section="異變", subsection="", cn=cn, jp=jp,
            cn_weight=W_INCIDENT_CN, jp_weight=W_INCIDENT_JP,
            in_active=True, in_full=True,
        ))
    # Also scan `世界观` and `其他概念列表` for any `*异变` terms
    wt_map = client.get_pages_wikitext(["世界观", "其他概念列表"], "incidents_src")
    for src_wt in wt_map.values():
        for m in re.finditer(r"([\u4e00-\u9fff]{2,8}异变)", src_wt):
            term = m.group(1)
            # Filter out verb phrases like 解决异变 / 引发异变 / 发生异变 / 终结异变
            if re.match(r"^(?:解决|引发|发生|终结|发动|制造|引起|导致|调查|参与|经历|应对|这场|这次|那次|此次|大的|新的|各种)", term):
                continue
            if term not in seen and len(term) <= 8:
                seen.add(term)
                items.append(DictItem(
                    section="異變", subsection="", cn=term, jp="",
                    cn_weight=W_INCIDENT_CN - 20, jp_weight=0,
                    in_active=True, in_full=True,
                ))
    return items


def scrape_locations(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL official locations from 分类:官方地点场景 + 官方场景 + 官方场景（旧作）."""
    members = client.get_category_members("分类:官方地点场景", with_info=False, namespaces="0")
    loc_titles = [
        m["title"] for m in members
        if "/" not in m["title"] and m["title"] != "官方场景"
    ]
    wt_map = client.get_pages_wikitext(loc_titles + ["官方场景", "官方场景（旧作）"], "locations")

    items: list[DictItem] = []
    seen_cn: set[str] = set()

    # Curated core locations from original touhou.dict.yaml
    for cn_l, jp_l in [
        ("博丽神社", "博麗神社"),
        ("妖怪神社", "妖怪神社"),
        ("香霖堂", "香霖堂"),
        ("魔法森林", "魔法の森"),
        ("雾雨魔法店", "霧雨魔法店"),
        ("雾雨邸", "霧雨邸"),
        ("雾雨店", "霧雨店"),
        ("铃奈庵", "鈴奈庵"),
        ("玛格特洛依德邸", "マーガトロイド邸"),
        ("雾之湖", "霧の湖"),
        ("红魔馆", "紅魔館"),
        ("大图书馆", "大図書館"),
        ("妖怪之山", "妖怪の山"),
        ("迷途之家", "マヨヒガ"),
        ("妖怪兽道", "妖怪の獣道"),
        ("人里", "人里"),
        ("人间之里", "人間の里"),
        ("人类村落", "人間の里"),
        ("博丽结界", "博麗結界"),
        ("博丽大结界", "博麗大結界"),
        ("守矢神社", "守矢神社"),
        ("命莲寺", "命蓮寺"),
        ("白玉楼", "白玉楼"),
        ("太阳花田", "太陽の畑"),
        ("永远亭", "永遠亭"),
        ("迷途竹林", "迷いの竹林"),
        ("地灵殿", "地霊殿"),
        ("旧地狱", "旧地獄"),
        ("灼热地狱迹", "灼熱地獄跡"),
        ("无缘塚", "無縁塚"),
        ("三途河", "三途の川"),
        ("月之都", "月の都"),
        ("神灵庙", "神霊廟"),
        ("辉针城", "輝針城"),
        ("后户之国", "後戸の国"),
        ("畜生界", "畜生界"),
        ("灵长园", "霊長園"),
        ("虹龙洞", "虹龍洞"),
        ("浅间净秽山", "浅間浄穢山"),
        ("鲵吞亭", "鯢呑亭"),
        ("梦幻馆", "夢幻館"),
        ("魔界", "魔界"),
        ("万魔殿", "万魔殿"),
    ]:
        seen_cn.add(cn_l)
        items.append(DictItem(
            section="地點", subsection="", cn=cn_l, jp=jp_l,
            cn_weight=W_LOCATION_CN, jp_weight=W_LOCATION_JP,
            in_active=True, in_full=True,
        ))

    for title in sorted(loc_titles):
        cn_clean = strip_disambig(title)
        if not is_usable_term(cn_clean, max_len=30):
            continue
        wt = wt_map.get(title, "")
        info = extract_infobox_fields(wt, ["官方地点信息", "官方场景信息", "地点信息", "场景信息"])
        jp_name = clean_jp_name(info.get("日文名", "") or info.get("原名", ""))
        if not jp_name:
            # Look for 日文：XXX in intro line
            m_jp = re.search(r"日文[：:]\s*([^\s）)（(，,。]+)", wt[:600])
            if m_jp:
                jp_name = clean_jp_name(m_jp.group(1))
        if cn_clean not in seen_cn:
            seen_cn.add(cn_clean)
            items.append(DictItem(
                section="地點", subsection="", cn=cn_clean, jp=jp_name,
                cn_weight=W_LOCATION_CN, jp_weight=W_LOCATION_JP,
                in_active=True, in_full=True,
            ))

    # Also extract any additional scenes listed in `官方场景` and `官方场景（旧作）`
    for pg in ("官方场景", "官方场景（旧作）"):
        pg_wt = wt_map.get(pg, "")
        for blk in parse_template_blocks(pg_wt, ["官方场景列表", "场景列表", "官方场景单项"]):
            cn_l = strip_disambig(clean_wikitext_inline(blk.get("名称", "") or blk.get("中文名", "")))
            jp_l = clean_jp_name(blk.get("日文名", "") or blk.get("原文", ""))
            if cn_l and cn_l not in seen_cn and is_usable_term(cn_l, max_len=28):
                seen_cn.add(cn_l)
                items.append(DictItem(
                    section="地點", subsection="", cn=cn_l, jp=jp_l,
                    cn_weight=W_LOCATION_CN - 10, jp_weight=W_LOCATION_JP - 10,
                    in_active=True, in_full=True,
                ))
    return items


def scrape_items(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL official items from 原作物品列表 + preserved curated items."""
    items: list[DictItem] = []
    seen_cn: set[str] = set()

    # Preserve curated iconic Touhou items
    for cn_i, jp_i in [
        ("阴阳玉", "陰陽玉"),
        ("驱魔针", "お祓い針"),
        ("驱魔棒", "お祓い棒"),
        ("祓杖", "祓杖"),
        ("御币", "御幣"),
        ("魔法之帚", "魔法の箒"),
        ("八卦炉", "八卦炉"),
        ("迷你八卦炉", "ミニ八卦炉"),
        ("魔导书", "魔導書"),
        ("楼观剑", "楼観剣"),
        ("白楼剑", "白楼剣"),
        ("莱瓦汀", "レーヴァテイン"),
        ("冈格尼尔", "グングニル"),
        ("万宝槌", "打ち出の小槌"),
        ("绯想之剑", "緋想の剣"),
        ("蓬莱之药", "蓬莱の薬"),
        ("伊吹瓢", "伊吹瓢"),
        ("天狗团扇", "天狗の団扇"),
        ("异变石", "異変石"),
        ("能力卡牌", "アビリティカード"),
        ("绯绯色金", "緋々色金"),
    ]:
        seen_cn.add(cn_i)
        items.append(DictItem(
            section="道具", subsection="", cn=cn_i, jp=jp_i,
            cn_weight=W_ITEM_CN, jp_weight=W_ITEM_JP,
            in_active=True, in_full=True,
        ))

    wt = client.get_pages_wikitext(["原作物品列表"], "official_items").get("原作物品列表", "")
    for blk in parse_template_blocks(wt, ["原作物品列表"]):
        cn_name = clean_wikitext_inline(blk.get("物品通用名", ""))
        jp_name = clean_jp_name(blk.get("物品原名", ""))
        cn_name = strip_disambig(cn_name)
        if not is_usable_term(cn_name, max_len=28):
            continue
        if cn_name in seen_cn:
            continue
        seen_cn.add(cn_name)
        items.append(DictItem(
            section="道具", subsection="", cn=cn_name, jp=jp_name,
            cn_weight=W_ITEM_CN - 10, jp_weight=W_ITEM_JP - 10,
            in_active=True, in_full=True,
        ))
    return items


def scrape_species(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL official species from 分类:种族 + 种族 page."""
    members = client.get_category_members("分类:种族", with_info=False, namespaces="0")
    sp_titles = [m["title"] for m in members if m["title"] != "种族" and "/" not in m["title"]]
    wt_map = client.get_pages_wikitext(sp_titles + ["种族"], "species")

    items: list[DictItem] = []
    seen: set[str] = set()

    # Curated canonical species + sub-species (everyday words auto-guarded!)
    for cn_s, jp_s in [
        ("人类", "人間"), ("魔法使", "魔法使い"), ("妖怪", "妖怪"), ("恶魔", "悪魔"),
        ("魔女", "魔女"), ("吸血鬼", "吸血鬼"), ("妖兽", "妖獣"), ("骚灵", "騒霊"),
        ("幽灵", "幽霊"), ("河童", "河童"), ("天狗", "天狗"), ("妖精", "妖精"),
        ("鬼", "鬼"), ("神明", "神様"), ("神灵", "神霊"), ("仙人", "仙人"),
        ("天人", "天人"), ("亡灵", "亡霊"), ("怨灵", "怨霊"), ("死神", "死神"),
        ("阎魔", "閻魔"), ("付丧神", "付喪神"), ("座敷童子", "座敷童子"),
        ("八百万之神", "八百万の神"), ("外来人", "外来人"), ("兽人", "獣人"),
        ("月兔", "月の兎"), ("月人", "月人"), ("月之民", "月の民"),
        ("鸦天狗", "鴉天狗"), ("白狼天狗", "白狼天狗"), ("大天狗", "大天狗"),
        ("妖怪兔", "妖怪兎"), ("白泽", "白沢"), ("半人半灵", "半人半霊"),
        ("半兽", "半獣"), ("土蜘蛛", "土蜘蛛"), ("桥姬", "橋姫"), ("觉妖怪", "さとり"),
        ("火焰猫", "火車"), ("地狱鸦", "地獄鴉"), ("化狸", "化け狸"), ("化狐", "化け狐"),
        ("妖狐", "妖狐"), ("化猫", "化け猫"), ("天邪鬼", "天邪鬼"), ("小人族", "小人"),
        ("山姥", "山姥"), ("山童", "山童"), ("埴轮", "埴輪"), ("秘神", "秘神"),
        ("道祖神", "道祖神"), ("人鱼", "人魚"), ("辘轳首", "ろくろ首"), ("狼人", "狼男"),
        ("僵尸", "キョンシー"), ("尸解仙", "屍解仙"), ("鬼神", "鬼神"), ("邪仙", "邪仙"),
        ("贫乏神", "貧乏神"), ("疫病神", "疫病神"), ("龟", "亀"),
    ]:
        seen.add(cn_s)
        items.append(DictItem(
            section="種族", subsection="", cn=cn_s, jp=jp_s,
            cn_weight=W_SPECIES_CN, jp_weight=W_SPECIES_JP,
            in_active=True, in_full=True,
        ))

    for title in sorted(sp_titles):
        cn_clean = strip_disambig(title)
        if cn_clean in seen or not is_usable_term(cn_clean, max_len=20):
            continue
        wt = wt_map.get(title, "")
        m_jp = re.search(r"日文[：:]\s*([^\s）)（(，,。]+)", wt[:600])
        jp_s = clean_jp_name(m_jp.group(1)) if m_jp else ""
        seen.add(cn_clean)
        items.append(DictItem(
            section="種族", subsection="", cn=cn_clean, jp=jp_s,
            cn_weight=W_SPECIES_CN, jp_weight=W_SPECIES_JP,
            in_active=True, in_full=True,
        ))
    return items


def scrape_terms(client: THBWikiClient) -> list[DictItem]:
    """Scrape official & gameplay terms from 名词列表 + 其他概念列表 + STG/FTG术语."""
    pages = ["名词列表", "其他概念列表", "游戏攻略/STG术语", "游戏攻略/FTG术语"]
    wt_map = client.get_pages_wikitext(pages, "terms")

    items: list[DictItem] = []
    seen: set[str] = set()

    # High-signal core Touhou & STG/FTG terms
    for cn_t, jp_t in [
        ("符卡规则", "スペルカードルール"),
        ("弹幕游戏", "弾幕シューティング"),
        ("竖版弹幕", ""),
        ("异变", "異変"),
        ("式神", "式神"),
        ("擦弹", "グレイズ"),
        ("决死", "喰らいボム"),
        ("收点", "上部回収"),
        ("收点线", "アイテム回収ライン"),
        ("收卡", "スペルカード取得"),
        ("自机狙", "自機狙い"),
        ("自机外", "自機外し"),
        ("固定弹", "固定弾"),
        ("随机弹", "ランダム弾"),
        ("奇数弹", "奇数弾"),
        ("偶数弹", "偶数弾"),
        ("米弹", "米弾"),
        ("鳞弹", "鱗弾"),
        ("星弹", "星弾"),
        ("大玉", "大玉"),
        ("中玉", "中玉"),
        ("小玉", "小玉"),
        ("刀弹", "ナイフ弾"),
        ("残机", "残機"),
        ("灵击", "霊撃"),
        ("疮痂", ""),
        ("满P", ""),
        ("点道具", "点アイテム"),
        ("道中", "道中"),
        ("关底", "ボス"),
        ("初见杀", "初見殺し"),
        ("安定避", ""),
        ("全避", ""),
        ("底力避", ""),
        ("扭弹", ""),
        ("引弹", "誘導"),
        ("一命通关", "ノーミス"),
        ("无伤通关", "ノーミスノーボム"),
        ("禁B", "ノーボム"),
        ("都市传说", "都市伝説"),
        ("完全凭依", "完全憑依"),
        ("异变石", "異変石"),
        ("御神酒", "御神酒"),
        ("信仰心", "信仰心"),
        ("污秽", "穢れ"),
        ("幻想入", "幻想入り"),
        ("神隐", "神隠し"),
        ("幻想乡缘起", "幻想郷縁起"),
        ("龙神像", "龍神像"),
        ("大结界", "大結界"),
        ("弹幕结界", "弾幕結界"),
        ("博丽巫女", "博麗の巫女"),
        ("月之疯狂", "月の狂気"),
    ]:
        seen.add(cn_t)
        items.append(DictItem(
            section="術語", subsection="", cn=cn_t, jp=jp_t,
            cn_weight=W_TERM_CN, jp_weight=W_TERM_JP,
            in_active=True, in_full=True,
        ))

    # Parse 其他概念列表 (`{{模板:其他概念列表| |名称=... |原文=...}}`)
    for blk in parse_template_blocks(wt_map.get("其他概念列表", ""), ["模板:其他概念列表", "其他概念列表"]):
        cn_name = strip_disambig(clean_wikitext_inline(blk.get("名称", "")))
        jp_name = clean_jp_name(blk.get("原文", ""))
        if is_usable_term(cn_name, max_len=24) and cn_name not in seen:
            seen.add(cn_name)
            items.append(DictItem(
                section="術語", subsection="世界觀概念", cn=cn_name, jp=jp_name,
                cn_weight=W_TERM_CN - 10, jp_weight=W_TERM_JP - 10,
                in_active=True, in_full=True,
            ))

    # Parse 名词列表 (`{{名词列表| |名称 = ...}}`)
    for blk in parse_template_blocks(wt_map.get("名词列表", ""), ["名词列表"]):
        cn_name = strip_disambig(clean_wikitext_inline(blk.get("名称", "")))
        if is_usable_term(cn_name, max_len=24) and cn_name not in seen:
            seen.add(cn_name)
            items.append(DictItem(
                section="術語", subsection="常用名詞", cn=cn_name, jp="",
                cn_weight=W_TERM_CN - 15, jp_weight=0,
                in_active=True, in_full=True,
            ))

    # Parse section headings from STG/FTG术语
    for pg in ("游戏攻略/STG术语", "游戏攻略/FTG术语"):
        pg_wt = wt_map.get(pg, "")
        for m in re.finditer(r"^={3,4}\s*([^=\n]+?)\s*={3,4}$", pg_wt, re.M):
            raw_h = clean_wikitext_inline(m.group(1))
            for part in re.split(r"[/／、，,]", raw_h):
                term = strip_disambig(part.strip())
                if is_usable_term(term, max_len=16) and len(term) >= 2 and term not in seen:
                    seen.add(term)
                    items.append(DictItem(
                        section="術語", subsection="遊戲術語", cn=term, jp="",
                        cn_weight=W_TERM_CN - 20, jp_weight=0,
                        in_active=True, in_full=True,
                    ))
    return items


# ---------------------------------------------------------------------------
# Remaining Sections (Dual-Edition: High-Notability Active vs Complete Full)
# ---------------------------------------------------------------------------

def scrape_cps(client: THBWikiClient) -> list[DictItem]:
    """Scrape `东方CP列表`: curated/high-notability in active, COMPLETE in full."""
    wt = client.get_pages_wikitext(["东方CP列表"], "cp_list").get("东方CP列表", "")
    blocks = parse_template_blocks(wt, ["CP列表"])

    raw_cps: list[tuple[str, str, float]] = []  # (cn, jp, score)
    seen_names: set[str] = set()

    for blk in blocks:
        names_raw = blk.get("名称", "")
        src_len = len(blk.get("来源", ""))
        desc_len = len(blk.get("简介", ""))
        chars_raw = blk.get("角色", "")
        has_tag = 1 if ("tag" in blk.get("简介", "").lower()) else 0
        # Score CP notability objectively by wiki documentation depth + iconic characters
        iconic_boost = sum(
            20 for ch in ("博丽灵梦", "雾雨魔理沙", "蕾米莉亚", "芙兰朵露", "十六夜咲夜",
                          "帕秋莉", "爱丽丝", "魂魄妖梦", "西行寺幽幽子", "八云紫",
                          "古明地觉", "古明地恋", "蓬莱山辉夜", "藤原妹红", "东风谷早苗",
                          "宇佐见莲子", "赫恩", "铃仙", "琪露诺", "射命丸文", "风见幽香")
            if ch in chars_raw
        )
        base_score = src_len * 0.4 + desc_len * 0.6 + has_tag * 60 + iconic_boost

        # Names separated by <br/> or newline
        lines = re.split(r"<br\s*/?>|\n", names_raw, flags=re.I)
        for idx_l, ln in enumerate(lines):
            ln = clean_wikitext_inline(ln).strip()
            if not ln:
                continue
            # Extract optional JP reading in parens: `灵魔（レイマリ）`
            jp_tag = ""
            m_p = re.search(r"[（(]([^（）()]+)[）)]", ln)
            if m_p:
                cand_jp = re.split(r"[/／、,，]", m_p.group(1).strip())[0].strip()
                if cand_jp and (any(is_kana_char(c) for c in cand_jp) or _CJK_RE.search(cand_jp)):
                    jp_tag = cand_jp
                cn_clean = ln[:m_p.start()].strip()
            else:
                cn_clean = ln
            cn_clean = strip_disambig(cn_clean)
            if not is_usable_term(cn_clean, max_len=16) or len(cn_clean) < 2:
                continue
            if cn_clean in seen_names:
                continue
            seen_names.add(cn_clean)
            # First name listed for a CP pair is primary
            sc = base_score + (30 if idx_l == 0 else 0)
            if cn_clean in FAMOUS_CPS:
                sc += 1000
            raw_cps.append((cn_clean, jp_tag, sc))

    # Ensure every famous CP is present
    for fcp in sorted(FAMOUS_CPS):
        if fcp not in seen_names:
            seen_names.add(fcp)
            raw_cps.append((fcp, "", 1200.0))

    raw_cps.sort(key=lambda x: x[2], reverse=True)

    items: list[DictItem] = []
    active_budget = 160
    for idx, (cn, jp, sc) in enumerate(raw_cps):
        is_hot = (cn in FAMOUS_CPS) or (idx < active_budget and sc >= 160)
        items.append(DictItem(
            section="CP", subsection="", cn=cn, jp=jp,
            cn_weight=W_DOUJIN_HOT_CN if is_hot else W_DOUJIN_FULL_CN,
            jp_weight=W_DOUJIN_HOT_JP if is_hot else W_DOUJIN_FULL_JP,
            in_active=is_hot, in_full=True, notability=sc,
        ))
    return items


def scrape_fan_characters(client: THBWikiClient) -> list[DictItem]:
    """Scrape `分类:二次角色`: curated/high-notability in active, COMPLETE in full."""
    members = client.get_category_members("分类:二次角色", with_info=True, namespaces="0")
    members.sort(key=lambda m: m.get("length", 0), reverse=True)

    items: list[DictItem] = []
    seen: set[str] = set()

    # Curated iconic fan chars first (active + full)
    for cn_c, jp_c, code_ov in FAMOUS_FAN_CHARS:
        seen.add(cn_c)
        items.append(DictItem(
            section="二創角色", subsection="", cn=cn_c, jp=jp_c, code=code_ov,
            cn_weight=W_DOUJIN_HOT_CN + 10, jp_weight=W_DOUJIN_HOT_JP + 5,
            in_active=True, in_full=True, notability=10000.0,
        ))

    # Fetch wikitext for top 60 longest fan character pages to get JP names
    top_titles = [m["title"] for m in members[:60] if "/" not in m["title"]]
    top_wt = client.get_pages_wikitext(top_titles, "fan_chars_top")

    active_added = 0
    for m in members:
        title = m["title"]
        if "/" in title or title.endswith("列表"):
            continue
        cn_clean = strip_disambig(title)
        if not is_usable_term(cn_clean, max_len=24) or cn_clean in seen:
            continue
        seen.add(cn_clean)
        length = m.get("length", 0)
        jp_name = ""
        if title in top_wt:
            info = extract_infobox_fields(top_wt[title], ["二次角色信息", "同人角色信息", "角色信息"])
            jp_name = clean_jp_name(info.get("日文名", "") or info.get("原名", ""))
        is_hot = active_added < 45 and length >= 2500 and bool(_CJK_RE.search(cn_clean))
        if is_hot:
            active_added += 1
        items.append(DictItem(
            section="二創角色", subsection="", cn=cn_clean, jp=jp_name,
            cn_weight=W_DOUJIN_HOT_CN if is_hot else W_DOUJIN_FULL_CN,
            jp_weight=W_DOUJIN_HOT_JP if is_hot else W_DOUJIN_FULL_JP,
            in_active=is_hot, in_full=True, notability=float(length),
        ))
    return items


def scrape_doujin_circles(client: THBWikiClient) -> list[DictItem]:
    """Scrape ALL `分类:同人社团` (~6500): top high-notability in active, ALL in full."""
    members = client.get_category_members("分类:同人社团", with_info=True, namespaces="0")
    members.sort(key=lambda m: m.get("length", 0), reverse=True)

    # Fetch wikitext for top 200 longest circle pages to extract JP `社团名称`
    top_titles = [m["title"] for m in members[:200] if "/" not in m["title"]]
    top_wt = client.get_pages_wikitext(top_titles, "circles_top")

    items: list[DictItem] = []
    seen_cn: set[str] = set()
    famous_cn_set: set[str] = set()

    # 1. Curated classic famous Touhou circles (always in active!)
    for cn_c, jp_c in FAMOUS_CIRCLES:
        famous_cn_set.add(cn_c)
        if cn_c in seen_cn:
            continue
        seen_cn.add(cn_c)
        items.append(DictItem(
            section="同人社團", subsection="", cn=cn_c, jp=jp_c,
            cn_weight=W_DOUJIN_HOT_CN + 10, jp_weight=W_DOUJIN_HOT_JP + 5,
            in_active=True, in_full=True, notability=50000.0,
        ))

    # 2. All scraped circles from THBWiki ranked by page byte length
    active_extra = 0
    for m in members:
        title = m["title"]
        if "/" in title or title.endswith("列表"):
            continue
        cn_clean = strip_disambig(title)
        if not is_usable_term(cn_clean, max_len=36) or cn_clean in seen_cn:
            continue
        seen_cn.add(cn_clean)
        length = m.get("length", 0)
        jp_name = ""
        if title in top_wt:
            info = extract_infobox_fields(top_wt[title], ["同人社团信息", "社团信息"])
            jp_name = clean_jp_name(info.get("社团名称", "") or info.get("日文名", "") or info.get("名称", ""))
            if jp_name == cn_clean:
                jp_name = ""
        # Top objective THBWiki circles by page length (richer wiki pages = major active circles)
        is_hot = active_extra < 110 and length >= 3500
        if is_hot:
            active_extra += 1
        items.append(DictItem(
            section="同人社團", subsection="", cn=cn_clean, jp=jp_name,
            cn_weight=W_DOUJIN_HOT_CN if is_hot else W_DOUJIN_FULL_CN,
            jp_weight=W_DOUJIN_HOT_JP if is_hot else W_DOUJIN_FULL_JP,
            in_active=is_hot, in_full=True, notability=float(length),
        ))
    return items


def scrape_doujin_works(client: THBWikiClient) -> list[DictItem]:
    """Scrape doujin animations, games, videos, software, articles: top in active, ALL in full."""
    games = client.get_category_members("分类:同人游戏", with_info=True, namespaces="0")
    videos = client.get_category_members("分类:同人视频", with_info=True, namespaces="0")
    software = client.get_category_members("分类:同人软件", with_info=True, namespaces="0")
    articles = client.get_category_members("分类:同人文章", with_info=True, namespaces="0")
    anime = client.get_category_members("分类:传统动画视频", with_info=True, namespaces="0")

    anime_titles = {m["title"] for m in anime}
    # Merge all with source tags
    combined: list[tuple[str, str, int]] = []  # (title, kind, length)
    seen_raw: set[str] = set()
    for kind, lst in [
        ("同人動畫", anime),
        ("同人遊戲", games),
        ("同人視頻", videos),
        ("同人文章", articles),
        ("同人軟件", software),
    ]:
        for m in lst:
            t = m["title"]
            if "/" in t or t in seen_raw:
                continue
            seen_raw.add(t)
            combined.append((t, kind, m.get("length", 0)))

    combined.sort(key=lambda x: (1 if x[0] in anime_titles else 0, x[2]), reverse=True)

    # Fetch wikitext for top 150 doujin works to capture JP original titles
    top_titles = [t for t, _, _ in combined[:150]]
    top_wt = client.get_pages_wikitext(top_titles, "doujin_works_top")

    items: list[DictItem] = []
    seen_cn: set[str] = set()

    # 1. Curated classic famous Touhou doujin works (always in active!)
    for cn_w, jp_w in FAMOUS_DOUJIN_WORKS:
        if cn_w in seen_cn:
            continue
        seen_cn.add(cn_w)
        items.append(DictItem(
            section="同人作品", subsection="精選同人", cn=cn_w, jp=jp_w,
            cn_weight=W_DOUJIN_HOT_CN + 10, jp_weight=W_DOUJIN_HOT_JP + 5,
            in_active=True, in_full=True, notability=50000.0,
        ))

    # 2. All scraped doujin works ranked objectively by category & page length
    active_extra = 0
    for title, kind, length in combined:
        cn_clean = strip_disambig(title)
        # Clean common ` - English Subtitle` on Chinese game titles? Keep main CN if huge
        if not is_usable_term(cn_clean, max_len=44) or cn_clean in seen_cn:
            continue
        seen_cn.add(cn_clean)

        jp_name = ""
        if title in top_wt:
            info = extract_infobox_fields(
                top_wt[title],
                ["同人游戏信息", "同人视频信息", "同人软件信息", "软件信息", "视频信息"],
            )
            jp_name = clean_jp_name(
                info.get("视频名称", "") or info.get("软件名称", "") or info.get("日文名", "") or info.get("原名", "")
            )
            if jp_name == cn_clean:
                jp_name = ""

        # Keep active doujin works crisp: skip individual episode/DVD pages in active (keep in full!)
        is_episode_page = bool(re.search(r"第\d+話|第\d+话|\bDVD\b|（[前中後后]編|（[前中后]编|\([前中後后]編|Preview|體驗版|体验版|（视频）|（同人", cn_clean))
        is_hot = (not is_episode_page) and (
            (title in anime_titles and length >= 1200)
            or (active_extra < 110 and length >= 4500 and bool(_CJK_RE.search(cn_clean)))
        )
        if is_hot and title not in anime_titles:
            active_extra += 1

        items.append(DictItem(
            section="同人作品", subsection=kind, cn=cn_clean, jp=jp_name,
            cn_weight=W_DOUJIN_HOT_CN if is_hot else W_DOUJIN_FULL_CN,
            jp_weight=W_DOUJIN_HOT_JP if is_hot else W_DOUJIN_FULL_JP,
            in_active=is_hot, in_full=True, notability=float(length),
        ))
    return items


def scrape_groups(client: THBWikiClient) -> list[DictItem]:
    """Scrape `群落团体列表` + curated iconic Touhou groups/organizations."""
    items: list[DictItem] = []
    seen: set[str] = set()

    # Curated canonical groups (preserving original touhou.dict.yaml entries + key canon factions)
    for cn_g, jp_g, code_ov in [
        ("普莉兹姆利巴乐团", "プリズムリバー楽団", None),
        ("堀莉兹姆利巴乐团", "", "jué lì zī mǔ lì bā yuè tuán"),
        ("骚灵三姐妹", "騒霊三姉妹", None),
        ("光之三妖精", "光の三妖精", None),
        ("三妖精", "三妖精", None),
        ("秋姐妹", "秋姉妹", None),
        ("九十九姐妹", "九十九姉妹", None),
        ("依神姐妹", "依神姉妹", None),
        ("绵月姐妹", "綿月姉妹", None),
        ("古明地姐妹", "古明地姉妹", None),
        ("斯卡蕾特姐妹", "スカーレット姉妹", None),
        ("鸟兽伎乐", "鳥獣伎楽", None),
        ("鬼杰组", "鬼傑組", None),
        ("劲牙组", "勁牙組", None),
        ("刚欲同盟", "剛欲同盟", None),
        ("草根妖怪网络", "草の根妖怪ネットワーク", None),
        ("天狗社会", "天狗社会", None),
        ("秘封俱乐部", "秘封倶楽部", None),
        ("八云一家", "八雲一家", None),
        ("红魔馆组", "紅魔館組", None),
        ("守矢一家", "守矢一家", None),
        ("命莲寺组", "命蓮寺組", None),
        ("神灵庙组", "神霊廟組", None),
        ("地灵殿一家", "地霊殿一家", None),
        ("永远亭组", "永遠亭組", None),
        ("鬼之四天王", "山の四天王", None),
        ("山之四天王", "山の四天王", None),
        ("月面防卫队", "月面防衛隊", None),
    ]:
        seen.add(cn_g)
        items.append(DictItem(
            section="團軆", subsection="", cn=cn_g, jp=jp_g, code=code_ov,
            cn_weight=W_GROUP_CN, jp_weight=W_GROUP_JP,
            in_active=True, in_full=True,
        ))

    wt = client.get_pages_wikitext(["群落团体列表"], "groups").get("群落团体列表", "")
    for blk in parse_template_blocks(wt, ["团体角色列表"]):
        cn_name = strip_disambig(clean_wikitext_inline(blk.get("角色中文名", "")))
        jp_raw = blk.get("角色日文名&英文名", "")
        jp_name = clean_jp_name(jp_raw.split("<br")[0]) if jp_raw else ""
        if jp_name in ("人間", "妖怪", "妖精", "幽霊", "神様") and len(cn_name) >= 3:
            jp_name = ""
        if is_usable_term(cn_name, max_len=24) and cn_name not in seen:
            seen.add(cn_name)
            items.append(DictItem(
                section="團軆", subsection="", cn=cn_name, jp=jp_name,
                cn_weight=W_GROUP_CN - 10, jp_weight=W_GROUP_JP - 10,
                in_active=True, in_full=True,
            ))
    return items


def scrape_memes(client: THBWikiClient) -> list[DictItem]:
    """Scrape `捏他列表`: curated/high-notability in active, COMPLETE in full."""
    wt = client.get_pages_wikitext(["捏他列表"], "memes").get("捏他列表", "")
    blocks = parse_template_blocks(wt, ["捏他列表"])

    items: list[DictItem] = []
    seen: set[str] = set()

    # 1. Curated iconic Touhou memes (always in active!)
    for cn_m, jp_m, code_ov in FAMOUS_MEMES:
        seen.add(cn_m)
        items.append(DictItem(
            section="梗", subsection="", cn=cn_m, jp=jp_m, code=code_ov,
            cn_weight=W_DOUJIN_HOT_CN, jp_weight=W_DOUJIN_HOT_JP,
            in_active=True, in_full=True, notability=10000.0,
        ))

    # 2. All scraped memes ranked by wiki description richness
    scraped: list[tuple[str, float]] = []
    for blk in blocks:
        raw_name = clean_wikitext_inline(blk.get("名称", ""))
        desc = blk.get("介绍", "")
        tags = blk.get("其他tag", "")
        score = len(desc) + (150 if "原作" in tags else 0) + (80 if "外号" in tags else 0)
        for part in re.split(r"[/／、\n]", raw_name):
            name = strip_disambig(part.strip())
            # Strip trailing parenthetical disambiguator like `摩托车（圣白莲）` / `纯狐（摩多罗隐岐奈）`
            name = re.sub(r"[（(][^（）()]{1,12}[）)]\s*$", "", name).strip()
            if is_usable_term(name, max_len=24) and len(name) >= 2 and name not in seen:
                seen.add(name)
                scraped.append((name, float(score)))

    scraped.sort(key=lambda x: x[1], reverse=True)
    active_extra = 0
    for name, sc in scraped:
        is_hot = active_extra < 110 and sc >= 260 and bool(_CJK_RE.search(name))
        if is_hot:
            active_extra += 1
        items.append(DictItem(
            section="梗", subsection="", cn=name, jp="",
            cn_weight=W_DOUJIN_HOT_CN if is_hot else W_DOUJIN_FULL_CN,
            jp_weight=0, in_active=is_hot, in_full=True, notability=sc,
        ))
    return items


def scrape_events(client: THBWikiClient) -> list[DictItem]:
    """Scrape `分类:活动` + `活动导航`: major Touhou events in active, ALL in full."""
    members = client.get_category_members("分类:活动", with_info=True, namespaces="0")
    members.sort(key=lambda m: m.get("length", 0), reverse=True)
    nav_links = set(client.get_parsed_links("活动导航"))

    items: list[DictItem] = []
    seen: set[str] = set()

    # 1. Curated major events (always in active!)
    for cn_e, jp_e in FAMOUS_EVENTS:
        if cn_e in seen:
            continue
        seen.add(cn_e)
        items.append(DictItem(
            section="活動", subsection="", cn=cn_e, jp=jp_e,
            cn_weight=W_DOUJIN_HOT_CN + 10, jp_weight=W_DOUJIN_HOT_JP + 5,
            in_active=True, in_full=True, notability=50000.0,
        ))

    # 2. All scraped events ranked objectively by page length + navigation presence
    active_extra = 0
    for m in members:
        title = m["title"]
        if "/" in title:
            continue
        cn_clean = strip_disambig(title)
        if not is_usable_term(cn_clean, max_len=36) or cn_clean in seen:
            continue
        seen.add(cn_clean)
        length = m.get("length", 0)
        in_nav = title in nav_links
        # Active: major Touhou-specific events (containing 东方/幻想/博丽/例大祭/秘封/THO/Touhou) with high length
        is_touhou_named = bool(re.search(r"东方|東方|幻想|博丽|博麗|例大祭|秘封|THO|Touhou|红魔|紅魔|灵梦|魔理沙|妖妖|永夜|花映|风神|地灵|星莲|神灵|辉针|绀珠|天空|鬼形|虹龙|兽王|锦上|守矢|白玉|命莲|红楼梦", cn_clean, re.I))
        is_hot = active_extra < 75 and is_touhou_named and ((in_nav and length >= 2000) or length >= 5000)
        if is_hot:
            active_extra += 1
        items.append(DictItem(
            section="活動", subsection="", cn=cn_clean, jp="",
            cn_weight=W_DOUJIN_HOT_CN if is_hot else W_DOUJIN_FULL_CN,
            jp_weight=0, in_active=is_hot, in_full=True, notability=float(length),
        ))
    return items


def scrape_tools(client: THBWikiClient) -> list[DictItem]:
    """Scrape `游戏攻略/STG常用工具` + curated core Touhou utilities."""
    items: list[DictItem] = []
    seen: set[str] = set()

    for cn_t, jp_t, code_ov in FAMOUS_TOOLS:
        seen.add(cn_t)
        items.append(DictItem(
            section="常用工具", subsection="", cn=cn_t, jp=jp_t, code=code_ov,
            cn_weight=W_DOUJIN_HOT_CN + 5, jp_weight=W_DOUJIN_HOT_JP,
            in_active=True, in_full=True,
        ))

    wt = client.get_pages_wikitext(["游戏攻略/STG常用工具"], "tools").get("游戏攻略/STG常用工具", "")
    # Definition lines `; [url Title]` or `; Title`
    for line in wt.splitlines():
        if not line.startswith(";"):
            continue
        raw = line[1:].strip()
        # Extract external link label `[https://... Label]`
        m_ext = re.search(r"\[https?://\S+\s+([^\]]+)\]", raw)
        label = m_ext.group(1) if m_ext else clean_wikitext_inline(raw)
        label = re.sub(r"（提取码[^）]*）", "", label).strip()
        for part in re.split(r"\s+-\s+", label):
            part = strip_disambig(part.strip())
            # Skip descriptive/site blurbs or long sentence-like labels
            if any(bad in part for bad in ("的工具站", "相关工具", "，但是", "的解包", "Game Tools")):
                # Keep leading short tool identifier if present (e.g. `thdat-nc ...` -> `thdat-nc`)
                m_id = re.match(r"^([A-Za-z0-9_\-]{3,20})\s+", part)
                part = m_id.group(1) if m_id else ""
            # Strip short parenthetical acronym (e.g. `星莲船专用修改器(UFOassist)` -> `星莲船专用修改器`)
            part = re.sub(r"[（(][A-Za-z0-9]{2,14}[）)]\s*$", "", part).strip()
            if is_usable_term(part, max_len=22) and part not in seen:
                seen.add(part)
                items.append(DictItem(
                    section="常用工具", subsection="", cn=part, jp="",
                    cn_weight=W_DOUJIN_HOT_CN, jp_weight=0,
                    in_active=True, in_full=True,
                ))
    return items


def scrape_misc(client: THBWikiClient) -> list[DictItem]:
    """Curated misc entries from original touhou.dict.yaml + 西方Project + 东方关联人物列表."""
    items: list[DictItem] = []
    seen: set[str] = set()

    # Preserved entries from original touhou.dict.yaml `# 其他`
    for cn_m, jp_m, code_ov, cw, jw in [
        ("弹幕", "", "dàn mù", 15, 0),
        ("弹幕狂", "", "dàn mù kuáng", 60, 0),
        ("是——这样吗——", "そーなのかー", "shì zhè yàng ma", 55, 45),
        ("神道教", "", "shén dào jiào", 15, 0),
        ("道教", "", "dào jiào", 15, 0),
        ("佛教", "", "fó jiào", 15, 0),
        ("海螺小姐时空", "", "hǎi luó xiǎo jiě shí kōng", 60, 0),
        ("上海人形", "", "shàng hǎi rén xíng", 85, 0),
        ("蓬莱人形", "", "péng lái rén xíng", 95, 0),
        # 西方Project (ZUN music contributions)
        ("秋霜玉", "秋霜玉", "qiū shuāng yù", 100, 0),
        ("稀翁玉", "稀翁玉", "xī wēng yù", 100, 0),
        ("幡紫龙", "幡紫龍", "fān zǐ lóng", 90, 60),
        ("黄昏酒场", "黄昏酒場", "huáng hūn jiǔ chǎng", 95, 65),
        ("神魔讨绮传", "神魔討綺伝", "shén mó tǎo qǐ zhuàn", 80, 55),
        ("东方同人音乐", "", "dōng fāng tóng rén yīn yuè", 50, 0),
        ("东方手书", "", "dōng fāng shǒu shū", 60, 0),
        ("东方MMD", "", "dōng fāng mmd", 60, 0),
        ("东方厨", "", "dōng fāng chú", 50, 0),
        ("东方向", "", "dōng fāng xiàng", 40, 0),
    ]:
        seen.add(cn_m)
        items.append(DictItem(
            section="其他", subsection="", cn=cn_m, jp=jp_m, code=code_ov,
            cn_weight=cw, jp_weight=jw, in_active=True, in_full=True,
        ))

    # Add notable official illustrators/collaborators from 东方关联人物列表 (full edition + top in active)
    wt = client.get_pages_wikitext(["东方关联人物列表"], "related_people").get("东方关联人物列表", "")
    # Curated official illustrators/composers
    for cn_p, jp_p in [
        ("春河萌", "春河もえ"),
        ("比良坂真琴", "比良坂真琴"),
        ("哑采弦二", "唖采弦二"),
        ("秋枝", "秋★枝"),
        ("水炊き", "水炊き"),
        ("银木犀", "銀木犀"),
        ("秋卷优", "秋巻ゆう"),
        ("海原海豚", "海原海豚"),
        ("黄瓜", "あきやまうに"),
        ("あきやまうに", "あきやまうに"),
        ("东山绫", "あずまあや"),
    ]:
        if cn_p not in seen:
            seen.add(cn_p)
            items.append(DictItem(
                section="其他", subsection="官方關聯人物", cn=cn_p, jp=jp_p,
                cn_weight=45, jp_weight=30, in_active=True, in_full=True,
            ))

    for m in re.finditer(r"^\*\s*\[\[([^|\]]+)(?:\|([^\]]+))?\]\]", wt, re.M):
        name = strip_disambig((m.group(2) or m.group(1)).strip())
        if is_usable_term(name, max_len=24) and name not in seen:
            seen.add(name)
            items.append(DictItem(
                section="其他", subsection="關聯人物", cn=name, jp="",
                cn_weight=W_DOUJIN_FULL_CN, jp_weight=0, in_active=False, in_full=True,
            ))
    return items


# ---------------------------------------------------------------------------
# Dictionary Emitter & Verifier
# ---------------------------------------------------------------------------
SECTION_ORDER: list[str] = [
    "常用詞",
    "官方遊戲",
    "官方角色",
    "旧作角色",
    "官方音樂",
    "官方書籍",
    "符卡",
    "技能",
    "異變",
    "地點",
    "道具",
    "種族",
    "術語",
    "CP",
    "二創角色",
    "同人社團",
    "同人作品",
    "團軆",
    "梗",
    "活動",
    "常用工具",
    "其他",
]


def _build_header(dict_name: str, is_full: bool, version: str) -> str:
    if not is_full:
        comment = (
            "# Rime dictionary\n"
            "# encoding: utf-8\n"
            "#\n"
            "# 爲方便東方眾交流而作的詞庫.\n"
            "#\n"
            "# Created by MessQAQ2333\n"
            "# Auto-updated by scripts/scrape_touhou.py\n"
            "#\n"
            "# 詞條來源: THBWiki (https://thwiki.cc), Touhou Wiki, 萌娘百科\n"
            "#\n"
            "# 註:\n"
            "# 1. 某些詞條或許和 THBWiki 上的略有出入. 如 人偶 -> 人形 (原因是人形其實更常用)\n"
            "# 2. 英文名統一使用英文書寫, 輸入譯名的拼音將無灋輸入. 如不能輸入 \"xi sheng zi sha xie yi\" 得到 \"犠牲「スーサイドパクト」\", 而需要輸入 \"xi sheng suicide pact\".\n"
            "# 3. 本詞庫收錄完整官方內容 (TH01-TH20 含《東方錦上京》) 及精選高人氣二創/同人詞條; 未篩選完整版請見 dicts/touhou_full.dict.yaml.\n"
        )
    else:
        comment = (
            "# Rime dictionary\n"
            "# encoding: utf-8\n"
            "#\n"
            "# 東方 Project 完整未篩選詞庫 (僅供手動挑選, 不被 rime_sleet.dict.yaml 引用).\n"
            "# Full unfiltered Touhou Project dictionary archive for manual curation.\n"
            "#\n"
            "# Created by MessQAQ2333\n"
            "# Auto-generated by scripts/scrape_touhou.py\n"
            "#\n"
            "# 詞條來源: THBWiki (https://thwiki.cc)\n"
            "#\n"
            "# 註:\n"
            "# 1. 完整收錄所有官方內容 (TH01-TH20) 及全部未篩選之二創/同人社團/同人作品/CP/梗/活動詞條.\n"
            "# 2. 英文名統一使用英文書寫, 保留原文拼寫於編碼中.\n"
        )
    return (
        f"{comment}\n"
        f"---\n"
        f"name: {dict_name}\n"
        f"version: \"{version}\"\n"
        f"sort: by_weight\n"
        f"...\n"
    )


def render_dictionary(
    all_items: list[DictItem],
    engine: TouhouPinyinEngine,
    *,
    is_full: bool,
    version: str,
) -> tuple[str, dict[str, int], dict[str, Any]]:
    """Resolve codes, pair CN+JP with auto-dedup, guard weights, and render `.dict.yaml`."""
    # Group resolved rows by section & subsection, deduplicating globally on (text, code)
    # First pass: collect best weight per (text, code) and remember earliest section placement
    best_weight: dict[tuple[str, str], int] = {}
    placement: dict[tuple[str, str], tuple[str, str, int]] = {}  # (section, subsec, order_idx)
    order_counter = 0
    skipped_unconvertible = 0
    dedup_cn_jp_same = 0
    dedup_global = 0

    def _register(sec: str, subsec: str, text: str, code: str, raw_weight: int, *, max_weight: Optional[int] = None) -> int:
        nonlocal order_counter, dedup_global
        t = text.strip()
        c = code.strip()
        if not t or not c or "\t" in t or "\n" in t or "\r" in t:
            return 0
        if not engine.validate_code(c):
            return 0
        # Never emit standalone 1-2 letter pure-ASCII codes (e.g. in/td/ds/ms/fw/az/un) that hijack 简拼 or double-pinyin
        if re.fullmatch(r"[a-z]{1,2}", c):
            return 0
        w = engine.guard_weight(t, max(1, int(raw_weight)))
        if max_weight is not None:
            w = min(w, max(1, max_weight))
        key = (t, c)
        if key in best_weight:
            dedup_global += 1
            if w > best_weight[key]:
                best_weight[key] = w
        else:
            best_weight[key] = w
            placement[key] = (sec, subsec, order_counter)
            order_counter += 1
        return w

    for it in all_items:
        if is_full and not it.in_full:
            continue
        if not is_full and not it.in_active:
            continue

        # Resolve pinyin code
        if it.code and it.code.startswith("__FROM_CN__:"):
            src_cn = it.code[len("__FROM_CN__:"):]
            code = engine.text_to_code(src_cn)
        elif it.code:
            code = it.code.strip()
            if not engine.validate_code(code):
                code = engine.text_to_code(it.cn)
        else:
            code = engine.text_to_code(it.cn)

        if not code:
            skipped_unconvertible += 1
            continue

        cn_w_eff = _register(it.section, it.subsection, it.cn, code, it.cn_weight)

        # Pair Japanese original sharing the Chinese pinyin code, auto-dedup if identical!
        # Also cap JP weight <= CN guarded weight so a JP variant NEVER outranks a guarded CN word!
        jp_clean = it.jp.strip()
        if jp_clean:
            if jp_clean == it.cn.strip():
                dedup_cn_jp_same += 1
            elif "\t" not in jp_clean and "\n" not in jp_clean and "\r" not in jp_clean:
                jp_raw = it.jp_weight or max(10, it.cn_weight // 2)
                jp_cap = max(5, cn_w_eff - 2) if cn_w_eff > 0 and cn_w_eff < it.cn_weight else None
                _register(it.section, it.subsection, jp_clean, code, jp_raw, max_weight=jp_cap)

    # Organize entries by SECTION_ORDER -> insertion order
    by_section: dict[str, list[tuple[str, str, str, int]]] = {s: [] for s in SECTION_ORDER}
    for (text, code), (sec, subsec, ord_idx) in sorted(placement.items(), key=lambda kv: kv[1][2]):
        by_section.setdefault(sec, []).append((subsec, text, code, best_weight[(text, code)]))

    dict_name = "touhou_full" if is_full else "touhou"
    lines: list[str] = [_build_header(dict_name, is_full, version)]
    section_counts: dict[str, int] = {}

    for sec in SECTION_ORDER:
        rows = by_section.get(sec, [])
        section_counts[sec] = len(rows)
        lines.append(f"\n# {sec}")
        last_sub = ""
        # Show subsection comments for official games (整數作/小數作/旧五作)
        show_sub = sec in ("官方遊戲",)
        for subsec, text, code, weight in rows:
            if show_sub and subsec and subsec != last_sub:
                if last_sub:
                    lines.append("")
                lines.append(f"# {subsec}")
                last_sub = subsec
            lines.append(f"{text}\t{code}\t{weight}")
        lines.append("")

    content = "\n".join(lines).rstrip("\n") + "\n"
    meta = {
        "total_entries": sum(section_counts.values()),
        "skipped_unconvertible": skipped_unconvertible,
        "dedup_cn_jp_same": dedup_cn_jp_same,
        "dedup_global": dedup_global,
    }
    return content, section_counts, meta


def verify_dict_content(content: str, expected_name: str) -> dict[str, Any]:
    """Strict self-verification: PyYAML header, 0 BOM, 0 CRLF, 0 dupes, 0 bad weights, 0 tone errors."""
    raw = content.encode("utf-8")
    assert not raw.startswith(b"\xef\xbb\xbf"), "BOM detected!"
    assert b"\r" not in raw, "CRLF detected!"

    # Parse YAML header strictly
    m_hdr = re.search(r"^---\n(.*?)\n\.\.\.\n", content, re.S | re.M)
    assert m_hdr is not None, "Missing YAML --- ... header!"
    hdr = yaml.safe_load(m_hdr.group(1))
    assert isinstance(hdr, dict), "Header is not a YAML mapping!"
    assert hdr.get("name") == expected_name, f"Expected name={expected_name}, got {hdr.get('name')}"
    assert hdr.get("sort") == "by_weight", f"Expected sort=by_weight, got {hdr.get('sort')}"

    body = content[m_hdr.end():]
    seen: set[tuple[str, str]] = set()
    entries = 0
    dupes = 0
    bad_weights = 0
    rt_errors = 0

    for ln in body.splitlines():
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = ln.split("\t")
        assert len(parts) == 3, f"Malformed row (expected 3 cols): {ln!r}"
        text, code, w_str = parts
        entries += 1
        key = (text, code)
        if key in seen:
            dupes += 1
        seen.add(key)
        try:
            w = int(w_str)
            if w < 0 or w > 10000:
                bad_weights += 1
        except ValueError:
            bad_weights += 1
        if not verify_roundtrip(strip_tones(code), code):
            rt_errors += 1

    assert dupes == 0, f"Found {dupes} duplicate (text, code) pairs!"
    assert bad_weights == 0, f"Found {bad_weights} bad weights!"
    assert rt_errors == 0, f"Found {rt_errors} tone round-trip errors!"

    return {
        "name": expected_name,
        "entries": entries,
        "dupes": dupes,
        "bad_weights": bad_weights,
        "rt_errors": rt_errors,
    }


def _atomic_write_utf8(path: Path, text: str) -> bool:
    new_bytes = text.encode("utf-8")
    if path.exists() and path.read_bytes() == new_bytes:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.write_bytes(new_bytes)
        os.replace(tmp, path)
    except Exception:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise
    return True


# ---------------------------------------------------------------------------
# Public Entrypoint (invoked by `scripts/update_rime.py` and CLI)
# ---------------------------------------------------------------------------
def run_scrape(
    rime_dir: Path,
    dry_run: bool = False,
    force: bool = False,
    cache_dir: Optional[Path] = None,
    offline: bool = False,
) -> dict[str, Any]:
    """Run the full THBWiki scrape and generate `touhou.dict.yaml` & `touhou_full.dict.yaml`."""
    rime_path = Path(rime_dir).resolve()
    c_dir = Path(cache_dir).resolve() if cache_dir else (rime_path / "scripts" / ".cache" / "scrape_touhou")

    LOG.info("Initializing THBWiki scraper (rime_dir=%s, cache_dir=%s, dry_run=%s, force=%s)",
             rime_path, c_dir, dry_run, force)
    client = THBWikiClient(c_dir, force=force, offline=offline)
    engine = TouhouPinyinEngine(rime_path)

    all_items: list[DictItem] = []

    LOG.info("Scraping # 常用詞 ...")
    all_items.extend(scrape_common_words(client))

    LOG.info("Scraping # 官方遊戲 (TH01-TH20 incl. TH20 东方锦上京) ...")
    all_items.extend(scrape_official_games(client))

    LOG.info("Scraping # 官方角色 & # 旧作角色 (with 称号模板目录) ...")
    win_chars, pc98_chars = scrape_official_characters(client)
    all_items.extend(win_chars)
    all_items.extend(pc98_chars)

    LOG.info("Scraping # 官方音樂 (CDs + all game/CD tracks) ...")
    all_items.extend(scrape_official_music(client))

    LOG.info("Scraping # 官方書籍 ...")
    all_items.extend(scrape_official_books(client))

    LOG.info("Scraping # 符卡 & # 技能 (符卡名模板目录1-3) ...")
    spells, skills = scrape_spellcards_and_skills(client)
    all_items.extend(spells)
    all_items.extend(skills)

    LOG.info("Scraping # 異變 ...")
    all_items.extend(scrape_incidents(client))

    LOG.info("Scraping # 地點 ...")
    all_items.extend(scrape_locations(client))

    LOG.info("Scraping # 道具 ...")
    all_items.extend(scrape_items(client))

    LOG.info("Scraping # 種族 ...")
    all_items.extend(scrape_species(client))

    LOG.info("Scraping # 術語 ...")
    all_items.extend(scrape_terms(client))

    LOG.info("Scraping # CP ...")
    all_items.extend(scrape_cps(client))

    LOG.info("Scraping # 二創角色 ...")
    all_items.extend(scrape_fan_characters(client))

    LOG.info("Scraping # 同人社團 ...")
    all_items.extend(scrape_doujin_circles(client))

    LOG.info("Scraping # 同人作品 ...")
    all_items.extend(scrape_doujin_works(client))

    LOG.info("Scraping # 團軆 ...")
    all_items.extend(scrape_groups(client))

    LOG.info("Scraping # 梗 ...")
    all_items.extend(scrape_memes(client))

    LOG.info("Scraping # 活動 ...")
    all_items.extend(scrape_events(client))

    LOG.info("Scraping # 常用工具 ...")
    all_items.extend(scrape_tools(client))

    LOG.info("Scraping # 其他 ...")
    all_items.extend(scrape_misc(client))

    version = datetime.date.today().strftime("%Y.%m.%d")

    LOG.info("Rendering active edition (dicts/touhou.dict.yaml) ...")
    active_text, active_counts, active_meta = render_dictionary(
        all_items, engine, is_full=False, version=version
    )
    active_verify = verify_dict_content(active_text, "touhou")

    LOG.info("Rendering full unfiltered edition (dicts/touhou_full.dict.yaml) ...")
    full_text, full_counts, full_meta = render_dictionary(
        all_items, engine, is_full=True, version=version
    )
    full_verify = verify_dict_content(full_text, "touhou_full")

    active_path = rime_path / "dicts" / "touhou.dict.yaml"
    full_path = rime_path / "dicts" / "touhou_full.dict.yaml"

    active_changed = False
    full_changed = False
    if not dry_run:
        active_changed = _atomic_write_utf8(active_path, active_text)
        full_changed = _atomic_write_utf8(full_path, full_text)
        LOG.info("Wrote %s (%d entries, changed=%s)", active_path, active_meta["total_entries"], active_changed)
        LOG.info("Wrote %s (%d entries, changed=%s)", full_path, full_meta["total_entries"], full_changed)
    else:
        LOG.info("[DRY-RUN] Would write %s (%d entries) and %s (%d entries)",
                 active_path, active_meta["total_entries"],
                 full_path, full_meta["total_entries"])

    return {
        "status": "ok",
        "dry_run": dry_run,
        "network_calls": client.network_calls,
        "cache_hits": client.cache_hits,
        "active": {
            "path": str(active_path),
            "changed": active_changed,
            "total": active_meta["total_entries"],
            "sections": active_counts,
            "meta": active_meta,
            "verify": active_verify,
        },
        "full": {
            "path": str(full_path),
            "changed": full_changed,
            "total": full_meta["total_entries"],
            "sections": full_counts,
            "meta": full_meta,
            "verify": full_verify,
        },
    }


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    default_rime = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Scrape THBWiki to generate dicts/touhou.dict.yaml and dicts/touhou_full.dict.yaml.",
    )
    parser.add_argument(
        "--rime-dir",
        type=Path,
        default=default_rime,
        help="Path to the Rime user directory (default: repo root)",
    )
    parser.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="Directory for cached THBWiki API JSON responses (default: <rime-dir>/scripts/.cache/scrape_touhou)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run scraping, rendering, and verification without modifying output files",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore cached THBWiki API responses and re-fetch live from thwiki.cc",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Refuse all network requests and build strictly from existing disk cache",
    )
    parser.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Enable verbose debug logging",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    res = run_scrape(
        rime_dir=args.rime_dir,
        dry_run=args.dry_run,
        force=args.force,
        cache_dir=args.cache_dir,
        offline=args.offline,
    )
    print("\n=== Touhou Dictionary Scrape Summary ===")
    print(f"Network calls: {res['network_calls']} | Cache hits: {res['cache_hits']}")
    print(f"{'Section':<12} {'Active':>8} {'Full':>8}")
    print("-" * 32)
    for sec in SECTION_ORDER:
        ac = res["active"]["sections"].get(sec, 0)
        fc = res["full"]["sections"].get(sec, 0)
        print(f"{sec:<12} {ac:>8} {fc:>8}")
    print("-" * 32)
    print(f"{'TOTAL':<12} {res['active']['total']:>8} {res['full']['total']:>8}")
    print(f"Active verify: {res['active']['verify']}")
    print(f"Full verify:   {res['full']['verify']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
