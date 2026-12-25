#!/usr/bin/env python3
"""Scrape Simplified Chinese Minecraft terminology from zh.minecraft.wiki.

Generates `dicts/minecraft.dict.yaml` cleanly from scratch (no legacy custom or
meme entries), normalized to canonical Simplified Chinese (`zh-cn`), weighted
to boost distinctive Minecraft compounds without polluting everyday typing, and
annotated with Unicode tone diacritics via `scripts/tone_annotator.py`.

Standalone usage:
    ./scripts/scrape_minecraft.py
    ./scripts/scrape_minecraft.py --dry-run
    ./scripts/scrape_minecraft.py --force
    ./scripts/scrape_minecraft.py --offline

Module API (used by `scripts/update_rime.py`):
    run_scrape(rime_dir: Path, dry_run: bool = False, force: bool = False) -> dict
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import html as html_mod
import json
import logging
import os
import re
import sys
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable, Optional

import requests
import yaml

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from tone_annotator import (
    JQXY_UMLAUT_RE,
    STRICT_TONE_VOWEL_RE,
    ToneAnnotator,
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

LOG = logging.getLogger("scrape_minecraft")

API_URL = "https://zh.minecraft.wiki/api.php"
USER_AGENT = "RimeSleetDictBot/1.0 (https://github.com/MessQAQ2333/rime-sleet)"
MIN_REQUEST_INTERVAL_S = 0.55

# Explicitly forbidden legacy kimiblock custom / meme terms (must NEVER appear)
FORBIDDEN_LEGACY_TERMS: frozenset[str] = frozenset({
    "别人的世界",
    "雷石东直放站",
    "大火杆",
    "黑沉沉泪",
    "香草实验",
    "雷霆之杖",
    "光速船",
    "蓝冰船",
    "Bugjump",
    "bugjump",
})

# April Fools / joke / non-vanilla noise pages on zh.minecraft.wiki
SKIP_EXACT_TITLES: frozenset[str] = frozenset({
    "The Sift",
    "Shazboots!",
    "马铃薯维度",
    "废弃马铃薯传送门",
    "时髦的传送门",
    "矿境",
    "矿境出口",
    "天域",
    "月球",
    "月球基地",
    "混沌立方",
    "2027年第1次小更新",
    "Chromebook更新",
    "Library更新",
    "代码学习更新",
    "代码构建器更新",
    "学习有方更新",
    "返校更新",
    "一只蚂蚁",
    "USB充电块",
    "Etho台阶",
    "煎炸台",
    "切毒马铃薯机",
    "蝙薯",
    "薯化",
    "船间",
    "钻石鸡",
    "AI生物",
    "Indev MD3格式生物",
    "Creeper生成蛋",
    "NPC生成蛋",
    "模板展示实体",
    "冰弹",
    "漂白剂",
    "荧光棒",
    "方块",
    "物品",
    "实体",
    "生物",
    "结构",
    "维度",
    "主题更新",
    "版本记录",
    "命令",
    "不兼容魔咒",
    "没有方块物品的方块",
    "可再生资源",
    "不可再生资源",
    "快乐",
    "愉悦",
    "关爱",
    "慷慨",
    "变大",
    "变小",
    "初始房子",
    "大厅",
    "异界传送门",
    "废弃营地",
    "下界反应器",
    "长久平凡药水",
    "不可合成的药水",
    "叛徒",
})

# Disambiguator suffixes stripped cleanly from wiki titles
STRIP_DISAMBIG_RE = re.compile(
    r"[（(](?:"
    r"Java版|基岩版|原版|携带版|教育版|主机版|原主机版|中国版|"
    r"方块|物品|实体|生物|魔咒|附魔|状态效果|效果|药水|结构|生成结构|"
    r"机制|红石|生物群系|维度|命令|工具|武器|盔甲|食物|音乐唱片|唱片|"
    r"自然|常规|通用|地形|地物|植物|液体|花|矿石|装饰|功能|载具|"
    r"颜色|染色|物品形式|方块形式|致命|游戏"
    r")[）)]$"
)

# Titles matching any of these patterns are skipped outright
SKIP_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/"),
    re.compile(r":"),
    re.compile(r"[（(](?:消歧义|历史|旧版|未使用|已移除|愚人节|教育版|故事模式|地下城|传奇|地球|测试版|快照|开发版|重制|译名)[）)]"),
    re.compile(r"(?:Java版|基岩版|携带版|原主机版|教育版|中国版|New Nintendo|Alpha|Beta|Classic|Indev|Infdev|pre-Classic)\s*[\d.]"),
    re.compile(r"^\d+\.\d+"),
    re.compile(r"\b\d{2}w\d{2}[a-z]\b", re.IGNORECASE),
    re.compile(r"(?:版本记录|更新日志|未使用特性|独有特性|已移除的|未使用的|列表$|小作品$|模板$|截图$|宣传图$|教程$|指南$)"),
    re.compile(r"^(?:Minecraft\s+)", re.IGNORECASE),
)

# Section specifications: ordered so earlier sections win primary placement
SECTION_SPECS: list[dict[str, Any]] = [
    {
        "key": "blocks",
        "comment": "方块",
        "categories": [
            "Category:方块",
            "Category:储物",
            "Category:功能方块",
            "Category:台阶",
            "Category:墙",
            "Category:末地方块",
            "Category:机械",
            "Category:楼梯",
            "Category:液体",
            "Category:矿石",
            "Category:花",
            "Category:植物",
        ],
        "redirect_targets": [
            "木板",
            "原木",
            "木头",
            "树苗",
            "树叶",
            "深板岩",
            "黑石",
            "铜块",
            "潜影盒",
            "砂岩",
            "玄武岩",
            "凝灰岩",
            "紫水晶",
            "红树林",
            "樱花木",
            "苍白橡木",
            "矿石",
        ],
    },
    {
        "key": "items",
        "comment": "物品",
        "categories": [
            "Category:物品",
            "Category:工具",
            "Category:武器",
            "Category:盔甲",
            "Category:食物",
            "Category:旗帜图案",
            "Category:染料",
            "Category:锻造模板",
            "Category:陶片",
            "Category:音乐唱片",
        ],
        "redirect_targets": [
            "镐",
            "剑",
            "斧",
            "锹",
            "锄",
            "头盔",
            "胸甲",
            "护腿",
            "靴子",
            "马铠",
            "金苹果",
            "刷怪蛋",
            "船",
            "运输船",
            "矿车",
            "箭",
            "音乐唱片",
        ],
    },
    {
        "key": "mobs",
        "comment": "生物与实体",
        "categories": [
            "Category:实体",
            "Category:生物",
            "Category:载具",
            "Category:Boss生物",
            "Category:下界生物",
            "Category:亡灵生物",
            "Category:友好生物",
            "Category:可驯服生物",
            "Category:敌对生物",
            "Category:末地生物",
            "Category:村民职业",
            "Category:水生生物",
            "Category:生物组合",
            "Category:节肢生物",
        ],
    },
    {
        "key": "dimensions",
        "comment": "维度",
        "categories": [
            "Category:维度",
        ],
        "extra_terms": [
            "主世界",
            "下界",
            "末地",
            "下界传送门",
            "末地传送门",
            "末地折跃门",
        ],
    },
    {
        "key": "biomes",
        "comment": "生物群系",
        "categories": [
            "Category:生物群系",
            "Category:下界生物群系",
            "Category:末地生物群系",
        ],
        "extra_terms": [
            "生物群系",
        ],
    },
    {
        "key": "enchantments",
        "comment": "魔咒与附魔",
        "categories": [
            "Category:魔咒",
        ],
        "extra_terms": [
            "魔咒",
            "附魔",
            "附魔台",
            "附魔书",
            "附魔之瓶",
            "附魔金苹果",
            "祛魔",
        ],
    },
    {
        "key": "effects",
        "comment": "状态效果",
        "categories": [
            "Category:状态效果",
        ],
        "extra_terms": [
            "状态效果",
        ],
    },
    {
        "key": "potions",
        "comment": "药水",
        "parse_links_pages": [
            "药水",
        ],
        "extra_terms": [
            "药水",
            "喷溅药水",
            "滞留药水",
            "药箭",
            "光灵箭",
            "不祥之瓶",
            "龙息",
            "酿造台",
            "粗制的药水",
            "平凡的药水",
            "浓稠的药水",
        ],
    },
    {
        "key": "structures",
        "comment": "结构",
        "categories": [
            "Category:生成结构",
            "Category:结构",
            "Category:地形特征",
            "Category:地物",
        ],
        "extra_terms": [
            "生成结构",
            "古代城市",
            "试炼密室",
            "下界要塞",
            "堡垒遗迹",
            "林地府邸",
            "海底神殿",
            "沙漠神殿",
            "丛林神庙",
            "末地城",
            "末地船",
            "掠夺者前哨站",
            "雪屋",
            "沉船",
            "废弃矿井",
            "古迹废墟",
            "沼泽小屋",
        ],
    },
    {
        "key": "advancements",
        "comment": "进度与成就",
        "parse_advancement_pages": [
            "进度",
        ],
    },
    {
        "key": "redstone_mechanics",
        "comment": "红石与机制命令",
        "categories": [
            "Category:红石",
            "Category:红石电路",
            "Category:红石机制",
            "Category:机制",
            "Category:命令",
        ],
        "extra_terms": [
            "红石比较器",
            "红石中继器",
            "红石火把",
            "红石粉",
            "红石块",
            "红石灯",
            "红石电路",
            "命令方块",
            "循环型命令方块",
            "连锁型命令方块",
            "脉冲型命令方块",
            "生物群系",
            "游戏规则",
            "记分板",
            "数据包",
            "资源包",
            "行为包",
            "战利品表",
            "强充能",
            "弱充能",
            "预算更新",
            "红石刻",
            "游戏刻",
            "随机刻",
            "方块更新",
            "区块加载",
            "出生点区块",
            "刷怪笼",
            "试炼刷怪笼",
        ],
    },
    {
        "key": "updates",
        "comment": "版本与更新",
        "categories": [
            "Category:主题更新",
        ],
        "extra_terms": [
            "我的世界",
            "Java版",
            "基岩版",
            "教育版",
            "中国版",
            "原主机版",
            "携带版",
            "生存模式",
            "创造模式",
            "冒险模式",
            "旁观模式",
            "极限模式",
            "和平模式",
            "超平坦",
            "巨型生物群系",
            "放大化",
            "调试模式",
        ],
    },
]

# High-value iconic Minecraft terms guaranteed strong weight (150-200)
ICONIC_MC_TERMS: dict[str, int] = {
    "我的世界": 200,
    "下界合金镐": 200,
    "下界合金剑": 180,
    "下界合金斧": 180,
    "下界合金锹": 180,
    "下界合金锄": 180,
    "下界合金锭": 180,
    "下界合金碎片": 180,
    "下界合金块": 180,
    "下界合金头盔": 180,
    "下界合金胸甲": 180,
    "下界合金护腿": 180,
    "下界合金靴子": 180,
    "钻石镐": 180,
    "钻石剑": 180,
    "红石比较器": 200,
    "红石中继器": 200,
    "红石火把": 180,
    "红石粉": 180,
    "红石块": 180,
    "红石电路": 180,
    "红石灯": 160,
    "命令方块": 200,
    "苦力怕": 200,
    "末影人": 200,
    "末影龙": 200,
    "末影珍珠": 200,
    "末影之眼": 200,
    "末影箱": 180,
    "潜影盒": 200,
    "潜影贝": 180,
    "潜影壳": 160,
    "凋灵": 180,
    "凋灵骷髅": 200,
    "凋灵玫瑰": 160,
    "附魔台": 200,
    "附魔书": 180,
    "附魔金苹果": 180,
    "不死图腾": 200,
    "生物群系": 180,
    "工作台": 150,
    "主世界": 160,
    "下界": 120,
    "末地": 150,
    "下界传送门": 180,
    "末地传送门": 180,
    "末地折跃门": 160,
    "下界要塞": 180,
    "堡垒遗迹": 180,
    "古代城市": 180,
    "试炼密室": 180,
    "林地府邸": 180,
    "海底神殿": 180,
    "沙漠神殿": 180,
    "丛林神庙": 180,
    "末地城": 180,
    "掠夺者前哨站": 180,
    "监守者": 180,
    "监守者刷怪蛋": 140,
    "远古守卫者": 180,
    "劫掠兽": 180,
    "铁傀儡": 180,
    "雪傀儡": 180,
    "烈焰人": 180,
    "烈焰棒": 180,
    "恶魂": 160,
    "恶魂之泪": 180,
    "猪灵": 180,
    "猪灵蛮兵": 180,
    "僵尸猪灵": 180,
    "疣猪兽": 180,
    "炽足兽": 180,
    "溺尸": 180,
    "尸壳": 180,
    "流浪者": 140,
    "沼骸": 180,
    "旋风人": 180,
    "嘎枝": 180,
    "悦灵": 180,
    "恼鬼": 180,
    "嗅探兽": 180,
    "美西螈": 160,
    "蠹虫": 160,
    "末影螨": 160,
    "黏液块": 180,
    "黏性活塞": 180,
    "侦测器": 160,
    "发射器": 150,
    "投掷器": 150,
    "炼药锅": 160,
    "酿造台": 180,
    "锻造台": 180,
    "切石机": 180,
    "制图台": 160,
    "制箭台": 160,
    "堆肥桶": 160,
    "烟熏炉": 160,
    "潮涌核心": 180,
    "重生锚": 180,
    "哭泣的黑曜石": 180,
    "远古残骸": 180,
    "幽匿感测体": 180,
    "幽匿尖啸体": 180,
    "幽匿催发体": 180,
    "校频幽匿感测体": 180,
    "经验修补": 200,
    "精准采集": 180,
    "时运": 160,
    "横扫之刃": 180,
    "冰霜行者": 180,
    "深海探索者": 180,
    "灵魂疾行": 180,
    "迅捷潜行": 180,
    "水下速掘": 180,
    "摔落缓冲": 180,
    "亡灵杀手": 180,
    "节肢杀手": 180,
    "火焰附加": 180,
    "爆炸保护": 160,
    "弹射物保护": 160,
    "火焰保护": 160,
    "绑定诅咒": 180,
    "消失诅咒": 180,
    "三叉戟": 160,
    "鞘翅": 180,
    "重锤": 160,
    "紫颂果": 180,
    "下界之星": 180,
    "下界疣": 180,
    "灵魂沙": 180,
    "灵魂土": 160,
    "黑曜石": 160,
    "基岩": 160,
    "基岩版": 180,
    "Java版": 180,
    "刷怪笼": 180,
    "试炼刷怪笼": 180,
    "刷怪蛋": 180,
    "不祥之兆": 180,
    "洞穴与山崖": 180,
    "荒野更新": 160,
    "足迹与故事": 160,
    "棘巧试炼": 180,
    "苍园觉醒": 180,
    "村庄与掠夺": 180,
    "水域更新": 160,
    "下界更新": 160,
    "苍白花园": 180,
    "繁茂洞穴": 180,
    "深暗之域": 180,
    "蘑菇岛": 180,
    "绯红森林": 160,
    "诡异森林": 160,
    "玄武岩三角洲": 160,
    "灵魂沙峡谷": 160,
    "行商羊驼": 160,
    "流浪商人": 160,
}

# Curated Minecraft-specific pronunciation overrides (applied before general tables)
MC_PHRASE_OVERRIDES: dict[str, str] = {
    "末影": "mò yǐng",
    "末影人": "mò yǐng rén",
    "末影龙": "mò yǐng lóng",
    "末影珍珠": "mò yǐng zhēn zhū",
    "末影之眼": "mò yǐng zhī yǎn",
    "末影箱": "mò yǐng xiāng",
    "末影螨": "mò yǐng mǎn",
    "末影烛": "mò yǐng zhú",
    "末影更新": "mò yǐng gēng xīn",
    "潜影盒": "qián yǐng hé",
    "潜影贝": "qián yǐng bèi",
    "潜影壳": "qián yǐng ké",
    "红石": "hóng shí",
    "红石比较器": "hóng shí bǐ jiào qì",
    "红石中继器": "hóng shí zhōng jì qì",
    "附魔": "fù mó",
    "附魔台": "fù mó tái",
    "祛魔": "qū mó",
    "魔咒": "mó zhòu",
    "生物群系": "shēng wù qún xì",
    "群系": "qún xì",
    "下界": "xià jiè",
    "下界合金": "xià jiè hé jīn",
    "下界合金镐": "xià jiè hé jīn gǎo",
    "下界要塞": "xià jiè yào sài",
    "钻石": "zuàn shí",
    "钻石块": "zuàn shí kuài",
    "切制": "qiē zhì",
    "外露": "wài lù",
    "模板": "mó bǎn",
    "末地": "mò dì",
    "末地折跃门": "mò dì zhé yuè mén",
    "凋灵": "diāo líng",
    "凋灵骷髅": "diāo líng kū lóu",
    "凋零": "diāo líng",
    "苦力怕": "kǔ lì pà",
    "尸壳": "shī ké",
    "溺尸": "nì shī",
    "沼骸": "zhǎo hái",
    "嘎枝": "gā zhī",
    "嘎枝之心": "gā zhī zhī xīn",
    "旋风人": "xuàn fēng rén",
    "旋风棒": "xuàn fēng bàng",
    "悦灵": "yuè líng",
    "恼鬼": "nǎo guǐ",
    "监守者": "jiān shǒu zhě",
    "劫掠兽": "jié lüè shòu",
    "嗅探兽": "xiù tàn shòu",
    "美西螈": "měi xī yuán",
    "犰狳": "qiú yú",
    "犰狳鳞甲": "qiú yú lín jiǎ",
    "犰甲狼兵": "qiú jiǎ láng bīng",
    "蠹虫": "dù chóng",
    "黏液": "nián yè",
    "黏液块": "nián yè kuài",
    "黏液球": "nián yè qiú",
    "黏性活塞": "nián xìng huó sāi",
    "黏土": "nián tǔ",
    "黏土块": "nián tǔ kuài",
    "黏土球": "nián tǔ qiú",
    "重生锚": "chóng shēng máo",
    "重锤": "zhòng chuí",
    "测重压力板": "cè zhòng yā lì bǎn",
    "轻质测重压力板": "qīng zhì cè zhòng yā lì bǎn",
    "重质测重压力板": "zhòng zhì cè zhòng yā lì bǎn",
    "重型核心": "zhòng xíng hé xīn",
    "校频幽匿感测体": "jiào pín yōu nì gǎn cè tǐ",
    "幽匿": "yōu nì",
    "幽匿感测体": "yōu nì gǎn cè tǐ",
    "幽匿尖啸体": "yōu nì jiān xiào tǐ",
    "幽匿催发体": "yōu nì cuī fā tǐ",
    "幽匿脉络": "yōu nì mài luò",
    "行商羊驼": "xíng shāng yáng tuó",
    "流浪商人": "liú làng shāng rén",
    "菌丝": "jūn sī",
    "菌柄": "jūn bǐng",
    "菌核": "jūn hé",
    "菌岩": "jūn yán",
    "菌光体": "jūn guāng tǐ",
    "菌索": "jūn suǒ",
    "绯红菌": "fēi hóng jūn",
    "诡异菌": "guǐ yì jūn",
    "蕈": "xùn",
    "切石机": "qiē shí jī",
    "刷怪笼": "shuā guài lóng",
    "刷怪蛋": "shuā guài dàn",
    "强充能": "qiáng chōng néng",
    "弱充能": "ruò chōng néng",
    "充能": "chōng néng",
    "铁砧": "tiě zhēn",
    "铁砧机制": "tiě zhēn jī zhì",
    "鞘翅": "qiào chì",
    "海龟壳": "hǎi guī ké",
    "鹦鹉螺壳": "yīng wǔ luó ké",
    "弹射物保护": "dàn shè wù bǎo hù",
    "弹射物": "dàn shè wù",
    "着火": "zháo huǒ",
    "蓄风": "xù fēng",
    "蓄风药水": "xù fēng yào shuǐ",
    "盘丝": "pán sī",
    "渗浆": "shèn jiāng",
    "虫蚀": "chóng shí",
    "潮涌核心": "cháo yǒng hé xīn",
    "潮涌能量": "cháo yǒng néng liàng",
    "紫颂果": "zǐ sòng guǒ",
    "紫颂花": "zǐ sòng huā",
    "紫颂植物": "zǐ sòng zhí wù",
    "紫珀块": "zǐ pò kuài",
    "紫珀柱": "zǐ pò zhù",
    "紫珀楼梯": "zǐ pò lóu tī",
    "紫珀台阶": "zǐ pò tái jiē",
    "恶魂": "è hún",
    "恶魂之泪": "è hún zhī lèi",
    "不祥之兆": "bù xiáng zhī zhào",
    "不祥之瓶": "bù xiáng zhī píng",
    "不祥试炼": "bù xiáng shì liàn",
    "棘巧试炼": "jí qiǎo shì liàn",
    "试炼密室": "shì liàn mì shì",
    "试炼钥匙": "shì liàn yào shi",
    "不祥试炼钥匙": "bù xiáng shì liàn yào shi",
    "长草": "cháng cǎo",
    "高草丛": "gāo cǎo cóng",
    "矮草丛": "ǎi cǎo cóng",
    "海草": "hǎi cǎo",
    "垂泪藤": "chuí lèi téng",
    "缠怨藤": "chán yuàn téng",
    "洞穴藤蔓": "dòng xué téng màn",
    "发光地衣": "fā guāng dì yī",
    "大型垂滴叶": "dà xíng chuí dī yè",
    "小型垂滴叶": "xiǎo xíng chuí dī yè",
    "孢子花": "bāo zǐ huā",
    "杜鹃花丛": "dù juān huā cóng",
    "盛开的杜鹃花丛": "shèng kāi de dù juān huā cóng",
    "瓶子草": "píng zǐ cǎo",
    "火把花": "huǒ bǎ huā",
    "火把花籽": "huǒ bǎ huā zǐ",
    "眼眸花": "yǎn móu huā",
    "闭合的眼眸花": "bì hé de yǎn móu huā",
    "张开的眼眸花": "zhāng kāi de yǎn móu huā",
    "苍白苔藓": "cāng bái tái xiǎn",
    "苍白垂藤": "cāng bái chuí téng",
    "苔藓块": "tái xiǎn kuài",
    "苔藓地毯": "tái xiǎn dì tǎn",
    "绿宝石": "lǜ bǎo shí",
    "绿宝石矿石": "lǜ bǎo shí kuàng shí",
    "绿宝石块": "lǜ bǎo shí kuài",
    "青金石": "qīng jīn shí",
    "粗铜": "cū tóng",
    "粗铁": "cū tiě",
    "粗金": "cū jīn",
    "露铜": "lù tóng",
    "斑驳": "bān bó",
    "氧化": "yǎng huà",
    "涂蜡": "tú là",
    "涂蜡的": "tú là de",
    "雕纹": "diāo wén",
    "磨制": "mó zhì",
    "平滑": "píng huá",
    "裂纹": "liè wén",
    "去皮": "qù pí",
    "带釉陶瓦": "dài yòu táo wǎ",
    "陶片": "táo piàn",
    "纹样陶片": "wén yàng táo piàn",
    "盔甲纹饰": "kuī jiǎ wén shì",
    "锻造模板": "duàn zào mó bǎn",
    "镶铆": "xiāng mǎo",
    "音乐唱片": "yīn yuè chàng piàn",
    "唱片机": "chàng piàn jī",
    "音符盒": "yīn fú hé",
    "避雷针": "bì léi zhēn",
    "标靶": "biāo bǎ",
    "活板门": "huó bǎn mén",
    "绊线钩": "bàn xiàn gōu",
    "脚手架": "jiǎo shǒu jià",
    "铁傀儡": "tiě kuǐ lěi",
    "雪傀儡": "xuě kuǐ lěi",
    "铜傀儡": "tóng kuǐ lěi",
    "炽足兽": "chì zú shòu",
    "疣猪兽": "yóu zhū shòu",
    "僵尸疣猪兽": "jiāng shī yóu zhū shòu",
    "猪灵蛮兵": "zhū líng mán bīng",
    "唤魔者": "huàn mó zhě",
    "卫道士": "wèi dào shì",
    "掠夺者": "lüè duó zhě",
    "幻术师": "huàn shù shī",
    "灾厄村民": "zāi è cūn mín",
    "灾厄旗帜": "zāi è qí zhì",
    "袭击": "xí jī",
    "村庄英雄": "cūn zhuāng yīng xióng",
    "繁茂洞穴": "fán mào dòng xué",
    "溶洞": "róng dòng",
    "滴水石锥": "dī shuǐ shí zhuī",
    "钟乳石": "zhōng rǔ shí",
    "石笋": "shí sǔn",
    "积雪": "jī xuě",
    "细雪": "xì xuě",
    "细雪桶": "xì xuě tǒng",
    "霜冰": "shuāng bīng",
    "浮冰": "fú bīng",
    "蓝冰": "lán bīng",
    "岩浆块": "yán jiāng kuài",
    "熔岩": "róng yán",
    "熔岩桶": "róng yán tǒng",
    "黑曜石": "hēi yào shí",
    "哭泣的黑曜石": "kū qì de hēi yào shí",
    "萤石": "yíng shí",
    "萤石粉": "yíng shí fěn",
    "海晶灯": "hǎi jīng dēng",
    "海晶砂粒": "hǎi jīng shā lì",
    "海晶碎片": "hǎi jīng suì piàn",
    "海晶石": "hǎi jīng shí",
    "暗海晶石": "àn hǎi jīng shí",
    "砂砾": "shā lì",
    "砂岩": "shā yán",
    "灰化土": "huī huà tǔ",
    "砂土": "shā tǔ",
    "缠根泥土": "chán gēn ní tǔ",
    "泥坯": "ní pī",
    "泥砖": "ní zhuān",
    "土径": "tǔ jìng",
    "耕地": "gēng dì",
    "干草捆": "gān cǎo kǔn",
    "干海带块": "gān hǎi dài kuài",
    "甜浆果": "tián jiāng guǒ",
    "发光浆果": "fā guāng jiāng guǒ",
    "甜菜汤": "tián cài tāng",
    "谜之炖菜": "mí zhī dùn cài",
    "兔肉煲": "tù ròu bāo",
    "蘑菇煲": "mó gu bāo",
    "熟猪排": "shú zhū pái",
    "熟牛排": "shú niú pái",
    "熟鸡肉": "shú jī ròu",
    "熟羊肉": "shú yáng ròu",
    "熟兔肉": "shú tù ròu",
    "熟鳕鱼": "shú xuě yú",
    "熟鲑鱼": "shú guī yú",
    "生鲑鱼": "shēng guī yú",
    "生鳕鱼": "shēng xuě yú",
    "河豚": "hé tún",
    "热带鱼": "rè dài yú",
    "烤马铃薯": "kǎo mǎ líng shǔ",
    "毒马铃薯": "dú mǎ líng shǔ",
    "闪烁的西瓜片": "shǎn shuò de xī guā piàn",
    "发光墨囊": "fā guāng mò náng",
    "发酵蛛眼": "fā jiào zhū yǎn",
    "兔子脚": "tù zi jiǎo",
    "幻翼膜": "huàn yì mó",
    "幻翼": "huàn yì",
    "经验修补": "jīng yàn xiū bǔ",
    "横扫之刃": "héng sǎo zhī rèn",
    "水下速掘": "shuǐ xià sù jué",
    "穿刺": "chuān cì",
    "激流": "jī liú",
    "引雷": "yǐn léi",
    "多重射击": "duō chóng shè jī",
    "快速装填": "kuài sù zhuāng tián",
    "穿透": "chuān tòu",
    "冲击": "chōng jī",
    "火矢": "huǒ shǐ",
    "无限": "wú xiàn",
    "风爆": "fēng bào",
    "致密": "zhì mì",
    "破甲": "pò jiǎ",
    "绑定诅咒": "bǎng dìng zǔ zhòu",
    "消失诅咒": "xiāo shī zǔ zhòu",
    "抢夺": "qiǎng duó",
    "时运": "shí yùn",
    "精准采集": "jīng zhǔn cǎi jí",
    "耐久": "nài jiǔ",
    "海之眷顾": "hǎi zhī juàn gù",
    "饵钓": "ěr diào",
    "灵魂疾行": "líng hún jí xíng",
    "迅捷潜行": "xùn jié qián xíng",
    "深海探索者": "shēn hǎi tàn suǒ zhě",
    "冰霜行者": "bīng shuāng xíng zhě",
    "摔落缓冲": "shuāi luò huǎn chōng",
    "火焰附加": "huǒ yàn fù jiā",
    "节肢杀手": "jié zhī shā shǒu",
    "亡灵杀手": "wáng líng shā shǒu",
    "锋利": "fēng lì",
    "荆棘": "jīng jí",
    "水下呼吸": "shuǐ xià hū xī",
    "忠诚": "zhōng chéng",
    "击退": "jī tuì",
    "效率": "xiào lǜ",
    "保护": "bǎo hù",
    "火焰保护": "huǒ yàn bǎo hù",
    "爆炸保护": "bào zhà bǎo hù",
    "马匹更新": "mǎ pǐ gēng xīn",
    "嗡嗡蜂群": "wēng wēng fēng qún",
    "群骑纷争": "qún qí fēn zhēng",
    "霜炙更新": "shuāng zhì gēng xīn",
    "独乐不如众乐更新": "dú lè bù rú zhòng lè gēng xīn",
    "苍园觉醒": "cāng yuán jué xǐng",
    "追逐天空": "zhuī zhú tiān kōng",
    "铜器时代": "tóng qì shí dài",
    "与铜携手": "yǔ tóng xié shǒu",
    "弹跳": "tán tiào",
    "记分板": "jì fēn bǎn",
    "数据包": "shù jù bāo",
    "资源包": "zī yuán bāo",
    "超平坦": "chāo píng tǎn",
    "Java版": "java bǎn",
    "基岩版": "jī yán bǎn",
    "矿车": "kuàng chē",
    "动力矿车": "dòng lì kuàng chē",
    "运输矿车": "yùn shū kuàng chē",
    "漏斗矿车": "lòu dǒu kuàng chē",
    "命令方块矿车": "mìng lìng fāng kuài kuàng chē",
    "TNT矿车": "tnt kuàng chē",
    "TNT": "tnt",
    "刷怪笼矿车": "shuā guài lóng kuàng chē",
}

MC_CHAR_OVERRIDES: dict[str, str] = {
    "露": "lù",
    "镐": "gǎo",
    "锹": "qiāo",
    "黏": "nián",
    "蠹": "dù",
    "犰": "qiú",
    "狳": "yú",
    "铠": "kǎi",
    "砧": "zhēn",
    "鞘": "qiào",
    "螈": "yuán",
    "嘎": "gā",
    "蕈": "xùn",
    "釉": "yòu",
    "珀": "pò",
    "铆": "mǎo",
    "鲑": "guī",
    "鳕": "xuě",
    "豚": "tún",
    "煲": "bāo",
    "炖": "dùn",
    "淬": "cuì",
    "灸": "jiǔ",
    "炙": "zhì",
    "砾": "lì",
    "笋": "sǔn",
    "苔": "tái",
    "藓": "xiǎn",
    "孢": "bāo",
    "蕨": "jué",
    "蒲": "pú",
    "荚": "jiá",
    "蔓": "màn",
    "菌": "jūn",
}


# ---------------------------------------------------------------------------
# Polite cached MediaWiki API client
# ---------------------------------------------------------------------------
class CachedWikiClient:
    def __init__(
        self,
        api_url: str,
        cache_dir: Path,
        *,
        min_interval: float = MIN_REQUEST_INTERVAL_S,
        force: bool = False,
        offline: bool = False,
    ) -> None:
        self.api_url = api_url
        self.cache_dir = Path(cache_dir)
        self.min_interval = min_interval
        self.force = force
        self.offline = offline
        self._last_req_ts = 0.0
        self.network_calls = 0
        self.cache_hits = 0

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
        })

    def _cache_path(self, tag: str, params: dict[str, Any]) -> Path:
        canonical = json.dumps(sorted(params.items()), ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        safe_tag = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", tag)[:48].strip("_")
        return self.cache_dir / f"{safe_tag}_{digest}.json"

    def request_json(self, tag: str, params: dict[str, Any]) -> dict[str, Any]:
        full_params = dict(params)
        full_params["format"] = "json"
        cpath = self._cache_path(tag, full_params)

        if not self.force and cpath.exists() and cpath.stat().st_size > 0:
            self.cache_hits += 1
            return json.loads(cpath.read_text(encoding="utf-8"))

        if self.offline:
            raise RuntimeError(f"Offline mode: cache miss for {tag} ({cpath.name})")

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        backoff = 1.5
        last_err: Optional[Exception] = None
        for attempt in range(1, 6):
            elapsed = time.monotonic() - self._last_req_ts
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            try:
                self._last_req_ts = time.monotonic()
                resp = self.session.get(self.api_url, params=full_params, timeout=30)
                if resp.status_code in (429, 500, 502, 503, 504):
                    retry_after = resp.headers.get("Retry-After")
                    wait_s = float(retry_after) if (retry_after and retry_after.isdigit()) else backoff
                    LOG.warning(
                        "HTTP %d on %s (attempt %d/5); backing off %.1fs",
                        resp.status_code, tag, attempt, wait_s,
                    )
                    time.sleep(min(wait_s, 30.0))
                    backoff *= 2.0
                    continue
                resp.raise_for_status()
                data = resp.json()
                self.network_calls += 1
                tmp = cpath.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, cpath)
                return data
            except Exception as exc:
                last_err = exc
                LOG.warning("Request error on %s (attempt %d/5): %s", tag, attempt, exc)
                time.sleep(min(backoff, 20.0))
                backoff *= 2.0
        raise RuntimeError(f"Failed to fetch {tag} from {self.api_url}: {last_err}")

    def get_category_members(self, category: str) -> list[str]:
        titles: list[str] = []
        cont: dict[str, Any] = {}
        page_num = 0
        while True:
            page_num += 1
            params: dict[str, Any] = {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": category,
                "cmtype": "page",
                "cmnamespace": "0",
                "cmlimit": "500",
                "uselang": "zh-cn",
                "variant": "zh-cn",
            }
            params.update(cont)
            data = self.request_json(f"cat_{category}_p{page_num}", params)
            for item in data.get("query", {}).get("categorymembers", []):
                if item.get("ns") == 0 and isinstance(item.get("title"), str):
                    titles.append(item["title"])
            if "continue" in data:
                cont = dict(data["continue"])
            else:
                break
        return titles

    def get_redirects(self, targets: list[str]) -> list[str]:
        titles: list[str] = []
        # Batch up to 20 targets per request
        for i in range(0, len(targets), 20):
            batch = targets[i : i + 20]
            cont: dict[str, Any] = {}
            page_num = 0
            while True:
                page_num += 1
                params: dict[str, Any] = {
                    "action": "query",
                    "titles": "|".join(batch),
                    "prop": "redirects",
                    "rdnamespace": "0",
                    "rdlimit": "500",
                    "uselang": "zh-cn",
                    "variant": "zh-cn",
                }
                params.update(cont)
                data = self.request_json(f"redir_b{i}_p{page_num}", params)
                for p in data.get("query", {}).get("pages", {}).values():
                    for rd in p.get("redirects", []):
                        if rd.get("ns") == 0 and isinstance(rd.get("title"), str):
                            titles.append(rd["title"])
                if "continue" in data:
                    cont = dict(data["continue"])
                else:
                    break
        return titles

    def get_parse_links(self, page: str) -> list[str]:
        data = self.request_json(
            f"links_{page}",
            {
                "action": "parse",
                "page": page,
                "prop": "links",
                "uselang": "zh-cn",
                "variant": "zh-cn",
            },
        )
        links = data.get("parse", {}).get("links", [])
        return [
            item["*"]
            for item in links
            if item.get("ns") == 0 and isinstance(item.get("*"), str)
        ]

    def get_parse_html(self, page: str) -> str:
        data = self.request_json(
            f"html_{page}",
            {
                "action": "parse",
                "page": page,
                "prop": "text",
                "uselang": "zh-cn",
                "variant": "zh-cn",
            },
        )
        return str(data.get("parse", {}).get("text", {}).get("*", ""))

    def convert_titles_zh_cn(self, titles: list[str]) -> dict[str, str]:
        mapping: dict[str, str] = {}
        unique = sorted(set(titles))
        for i in range(0, len(unique), 50):
            batch = unique[i : i + 50]
            data = self.request_json(
                f"vtitle_b{i}",
                {
                    "action": "query",
                    "titles": "|".join(batch),
                    "prop": "info",
                    "inprop": "varianttitles",
                    "converttitles": "1",
                    "variant": "zh-cn",
                },
            )
            conv_map = {
                c["from"]: c["to"]
                for c in data.get("query", {}).get("converted", [])
                if "from" in c and "to" in c
            }
            norm_map = {
                c["from"]: c["to"]
                for c in data.get("query", {}).get("normalized", [])
                if "from" in c and "to" in c
            }
            vt_by_title: dict[str, str] = {}
            for p in data.get("query", {}).get("pages", {}).values():
                t = p.get("title")
                vt = p.get("varianttitles", {}).get("zh-cn")
                if t and vt:
                    vt_by_title[t] = vt
            for orig in batch:
                cur = norm_map.get(orig, orig)
                cur = conv_map.get(cur, cur)
                mapping[orig] = vt_by_title.get(cur, cur)
        return mapping


# ---------------------------------------------------------------------------
# Zero-dependency Chinese -> Unicode-toned Pinyin engine (backed by ToneAnnotator)
# ---------------------------------------------------------------------------
class DomainPinyinConverter:
    """Generates strict Unicode-toned pinyin using ToneAnnotator + local dicts + overrides."""

    MAX_PHRASE_LEN = 8

    def __init__(
        self,
        rime_dir: Path,
        *,
        phrase_overrides: dict[str, str],
        char_overrides: dict[str, str],
        offline: bool = True,
    ) -> None:
        self.rime_dir = Path(rime_dir)
        self.dicts_dir = self.rime_dir / "dicts"
        self.cache_dir = self.rime_dir / "scripts" / ".cache" / "tone_refs"

        self.annotator = ToneAnnotator(cache_dir=self.cache_dir, local_dicts_dir=self.dicts_dir)
        self.annotator.load(offline=offline)

        self.override_phrases: dict[str, str] = {}
        for w, py in phrase_overrides.items():
            toks = [sanitize_toned_syllable(t) or t.lower() for t in py.split()]
            self.override_phrases[w] = " ".join(toks)

        self.char_overrides: dict[str, str] = {}
        for ch, py in char_overrides.items():
            st = sanitize_toned_syllable(py)
            if st:
                self.char_overrides[ch] = st

        # Build unconstrained phrase lookup: word -> toned_pinyin
        # Priority: local duoyin > local base (max weight) > tier1 > tier2
        self.phrase_map: dict[str, str] = {}
        self._load_weighted_rime_phrases(self.dicts_dir / "duoyin.dict.yaml")
        self._load_weighted_rime_phrases(self.dicts_dir / "base.dict.yaml")

        for (word, _base), toned in self.annotator.tier1_phrases.items():
            if word not in self.phrase_map:
                self.phrase_map[word] = toned
        for (word, _base), toned in self.annotator.tier2_phrases.items():
            if word not in self.phrase_map:
                self.phrase_map[word] = toned

        # Build unconstrained best single-character reading (by max Wanxiang weight)
        self.char_map: dict[str, str] = {}
        wx_best: dict[str, tuple[str, int]] = {}
        for (ch, _base), bucket in self.annotator.wx_char.items():
            if not bucket:
                continue
            # Prefer highest-weight toned reading
            chosen: Optional[tuple[str, int]] = None
            for t, w in bucket:
                if has_tone_mark(t) or w > 10:
                    chosen = (t, w)
                    break
            if chosen is None:
                chosen = bucket[0]
            prev = wx_best.get(ch)
            if prev is None or chosen[1] > prev[1]:
                wx_best[ch] = chosen
        for ch, (t, _w) in wx_best.items():
            self.char_map[ch] = t

        for (ch, _base), cands in self.annotator.std_char.items():
            if ch not in self.char_map and cands:
                self.char_map[ch] = next((t for t in cands if has_tone_mark(t)), cands[0])
        for (ch, _base), cands in self.annotator.fallback_char.items():
            if ch not in self.char_map and cands:
                self.char_map[ch] = next((t for t in cands if has_tone_mark(t)), cands[0])

        # Load everyday words (for anti-pollution weight calibration)
        self.single_chars_8105: set[str] = self._load_8105_chars()
        self.base_word_weights: dict[str, int] = self._load_base_weights()

    def _load_weighted_rime_phrases(self, path: Path) -> None:
        if not path.exists():
            return
        best: dict[str, tuple[str, int]] = {}
        in_body = False
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not in_body:
                    if line.strip() == "...":
                        in_body = True
                    continue
                if not line or line[0] in ("#", "\n"):
                    continue
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) < 2:
                    continue
                word = parts[0].strip()
                if len(word) < 2 or word in self.phrase_map:
                    continue
                if not all(is_han_char(c) for c in word):
                    continue
                raw_py = parts[1].strip()
                toks = raw_py.split()
                if len(toks) != len(word):
                    continue
                if not has_tone_mark(raw_py):
                    continue
                cleaned = [sanitize_toned_syllable(t) for t in toks]
                if any(c is None for c in cleaned):
                    continue
                try:
                    w = int(parts[2].strip()) if len(parts) >= 3 and parts[2].strip() else 1
                except ValueError:
                    w = 1
                prev = best.get(word)
                if prev is None or w > prev[1]:
                    best[word] = (" ".join(cleaned), w)  # type: ignore[arg-type]
        for word, (py, _w) in best.items():
            if word not in self.phrase_map:
                self.phrase_map[word] = py

    def _load_8105_chars(self) -> set[str]:
        chars: set[str] = set()
        path = self.dicts_dir / "8105.dict.yaml"
        if not path.exists():
            return chars
        in_body = False
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not in_body:
                    if line.strip() == "...":
                        in_body = True
                    continue
                if not line or line[0] in ("#", "\n"):
                    continue
                ch = line.split("\t", 1)[0].strip()
                if len(ch) == 1:
                    chars.add(ch)
        return chars

    def _load_base_weights(self) -> dict[str, int]:
        weights: dict[str, int] = {}
        path = self.dicts_dir / "base.dict.yaml"
        if not path.exists():
            return weights
        in_body = False
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for line in f:
                if not in_body:
                    if line.strip() == "...":
                        in_body = True
                    continue
                if not line or line[0] in ("#", "\n"):
                    continue
                parts = line.rstrip("\r\n").split("\t")
                if len(parts) < 2:
                    continue
                word = parts[0].strip()
                try:
                    w = int(parts[2].strip()) if len(parts) >= 3 and parts[2].strip() else 10
                except ValueError:
                    w = 10
                if w > weights.get(word, 0):
                    weights[word] = w
        return weights

    def _convert_han_span(self, span: str) -> Optional[list[str]]:
        if not span:
            return []
        if span in self.override_phrases:
            toks = self.override_phrases[span].split()
            if len(toks) == len(span):
                return toks
        n = len(span)
        if n == 1:
            t = self.char_overrides.get(span) or self.char_map.get(span)
            return [t] if t else None
        if span in self.phrase_map:
            toks = self.phrase_map[span].split()
            if len(toks) == n:
                return toks

        # DP segmentation over domain overrides (highest bonus) + phrase_map
        dp_score = [-1] * (n + 1)
        dp_prev: list[tuple[int, Optional[list[str]]]] = [(0, None)] * (n + 1)
        dp_score[0] = 0
        max_len = min(self.MAX_PHRASE_LEN, n)

        for i in range(n):
            base_sc = dp_score[i]
            if base_sc > dp_score[i + 1]:
                dp_score[i + 1] = base_sc
                dp_prev[i + 1] = (i, None)
            limit = min(max_len, n - i)
            for L in range(2, limit + 1):
                j = i + L
                sub = span[i:j]
                ov = self.override_phrases.get(sub)
                if ov is not None:
                    toks = ov.split()
                    if len(toks) == L:
                        cand_sc = base_sc + L * 120 + 40
                        if cand_sc > dp_score[j]:
                            dp_score[j] = cand_sc
                            dp_prev[j] = (i, toks)
                        continue
                pm = self.phrase_map.get(sub)
                if pm is not None:
                    toks = pm.split()
                    if len(toks) == L:
                        cand_sc = base_sc + L * 100 - 10
                        if cand_sc > dp_score[j]:
                            dp_score[j] = cand_sc
                            dp_prev[j] = (i, toks)

        out: list[str] = [""] * n
        idx = n
        while idx > 0:
            prev_i, matched = dp_prev[idx]
            if matched is not None:
                out[prev_i:idx] = matched
            else:
                ch = span[prev_i]
                t = self.char_overrides.get(ch) or self.char_map.get(ch)
                if not t:
                    return None
                out[prev_i] = t
            idx = prev_i
        return out

    def convert(self, text: str) -> Optional[str]:
        """Convert Chinese (or mixed ASCII+Chinese) term to verified Unicode-toned pinyin."""
        if text in self.override_phrases:
            code = self.override_phrases[text]
            if verify_roundtrip(strip_tones(code), code):
                return code

        # Tokenize into contiguous Han spans and ASCII alphanumeric tokens
        tokens: list[tuple[str, str]] = []
        i = 0
        n = len(text)
        while i < n:
            ch = text[i]
            if is_han_char(ch):
                j = i + 1
                while j < n and is_han_char(text[j]):
                    j += 1
                tokens.append(("han", text[i:j]))
                i = j
            elif ch.isascii() and ch.isalnum():
                j = i + 1
                while j < n and text[j].isascii() and text[j].isalnum():
                    j += 1
                tokens.append(("ascii", text[i:j].lower()))
                i = j
            else:
                i += 1

        if not tokens:
            return None

        out_syls: list[str] = []
        for kind, val in tokens:
            if kind == "ascii":
                out_syls.append(val)
            else:
                han_syls = self._convert_han_span(val)
                if han_syls is None:
                    return None
                out_syls.extend(han_syls)

        code = " ".join(out_syls)
        # Strict validation via tone_annotator invariants
        if JQXY_UMLAUT_RE.search(code):
            return None
        toneless = strip_tones(code)
        if not verify_roundtrip(toneless, code):
            return None
        # Ensure every Han-derived syllable has valid characters & <=1 tone mark
        for tok in out_syls:
            if len(STRICT_TONE_VOWEL_RE.findall(tok)) > 1:
                return None
        return code


# ---------------------------------------------------------------------------
# Cleaning, HTML parsing & weighting
# ---------------------------------------------------------------------------
def extract_advancements_from_html(raw_html: str) -> list[str]:
    """Extract official Simplified Chinese advancement names from `进度` HTML."""
    names: list[str] = []
    seen: set[str] = set()
    # Advancement rows on zh.minecraft.wiki render the advancement name in
    # column 1 as `中文名<br><span ...>English Name</span>`.
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", raw_html, flags=re.DOTALL):
        cells = re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", tr, flags=re.DOTALL)
        if len(cells) < 3:
            continue
        cell = cells[1]
        # Take only the Chinese line before <br>, <span lang="en">, or <small>
        zh_part = re.split(r"<br\b|<small\b|<span[^>]*\blang=[\"']en", cell, maxsplit=1, flags=re.IGNORECASE)[0]
        txt = re.sub(r"<[^>]+>", "", zh_part)
        txt = html_mod.unescape(txt).strip()
        txt = re.sub(r"\s+", " ", txt)
        # Strip trailing English subtitle if inline without <br>
        txt = re.sub(r"[A-Za-z][A-Za-z0-9\s'’\-!?,.:]*$", "", txt).strip()
        txt = txt.strip("“”\"'‘’")
        if not txt:
            continue
        cleaned = txt.rstrip("？！?!。…")
        if not cleaned or re.search(r"[A-Za-z]", cleaned):
            continue
        han_cnt = sum(1 for c in cleaned if is_han_char(c))
        if 2 <= han_cnt <= 10 and len(cleaned) <= 12:
            if cleaned in (
                "名称", "图标", "游戏内描述", "上游进度", "实际需求", "资源位置",
                "奖励", "进度", "类型", "条件", "目标", "分类", "描述", "未完成", "已完成",
                "普通进度", "目标进度", "挑战进度", "冒险", "农牧业", "下界", "末地",
            ):
                continue
            if any(p in cleaned for p in ("。", "，", "：", "；", "（", "）", "(", ")", "、", "[", "]", "！", "？")):
                continue
            if cleaned not in seen:
                seen.add(cleaned)
                names.append(cleaned)
    return names


def clean_mc_title(raw_title: str, t2s_conv: Any) -> Optional[str]:
    """Clean and filter a Minecraft Wiki title to canonical Simplified Chinese."""
    title = raw_title.strip()
    if not title:
        return None
    for pat in SKIP_TITLE_PATTERNS:
        if pat.search(title):
            return None

    # Strip disambiguation suffix
    title = STRIP_DISAMBIG_RE.sub("", title).strip()
    if not title:
        return None

    # Reject remaining parenthetical suffixes (usually edition/obsolete/disambig junk)
    if "（" in title or "）" in title or "(" in title or ")" in title:
        return None

    # Normalize Traditional -> Simplified if any slipped through
    if t2s_conv is not None:
        title = t2s_conv.convert(title)

    # Normalize punctuation & whitespace
    title = title.replace("・", "·").strip()
    title = re.sub(r"\s+", "", title) if not re.search(r"[A-Za-z]\s+[A-Za-z]", title) else title.strip()

    if title in SKIP_EXACT_TITLES or title in FORBIDDEN_LEGACY_TERMS:
        return None

    # Filter 24w14potato April Fools clutter (preserve only the 3 real vanilla potato items)
    if ("马铃薯" in title or "马铃钻" in title) and title not in ("马铃薯", "烤马铃薯", "毒马铃薯"):
        return None
    # Filter noisy Bedrock duplicate spawn eggs, "+" biome variants, and English-suffixed music disc sub-items
    if title.endswith(("生成蛋", "+")) or (title.startswith("音乐唱片") and len(title) > 4):
        return None

    # Must contain at least one Han character (skip pure English titles)
    han_chars = [c for c in title if is_han_char(c)]
    if not han_chars:
        return None

    # Skip overly long descriptive titles or titles with noisy punctuation
    if len(han_chars) > 12 or len(title) > 16:
        return None
    if any(ch in title for ch in ("？", "！", "?", "!", "，", "。", "；", "：", "“", "”", "\"", "'", "…", "—", "~")):
        return None

    # Filter out 16-color dyed boilerplate permutations on redirects (keep base & iconic ones)
    # Only skip if it's a long dyed variant >= 6 chars like "淡灰色带釉陶瓦" / "品红色染色玻璃板"
    if len(title) >= 7 and re.match(
        r"^(?:白色|橙色|品红色|淡蓝色|黄色|黄绿色|粉红色|灰色|淡灰色|青色|紫色|蓝色|棕色|绿色|红色|黑色)",
        title,
    ):
        return None

    # Skip overly verbose oxidized/waxed copper block permutations (>= 7 chars)
    if len(title) >= 7 and title.startswith(("涂蜡的", "斑驳的", "氧化的", "露铜")):
        return None

    return title


def compute_mc_weight(
    term: str,
    section_key: str,
    base_word_weights: dict[str, int],
) -> int:
    """Assign thoughtful weight: iconic MC compounds 100-200, everyday words 5-20."""
    if term in ICONIC_MC_TERMS:
        return ICONIC_MC_TERMS[term]

    base_w = base_word_weights.get(term, 0)
    han_len = sum(1 for c in term if is_han_char(c))

    # Generic everyday Chinese words already common in dicts/base.dict.yaml -> low weight
    if base_w >= 500:
        return 8 if han_len <= 2 else 15
    if base_w >= 50:
        return 12 if han_len <= 2 else 20
    if base_w > 0:
        return 20 if han_len <= 2 else 40

    # Distinctive Minecraft terms not in everyday base dict
    if section_key in ("enchantments", "dimensions", "mobs", "biomes", "structures"):
        return 140 if han_len >= 3 else 110
    if section_key in ("blocks", "items", "potions", "effects"):
        if han_len >= 3:
            return 130
        return 90
    if section_key in ("redstone_mechanics", "updates"):
        return 120 if han_len >= 3 else 80
    if section_key == "advancements":
        return 60
    return 100


def render_dict_yaml(
    sections: OrderedDict[str, list[tuple[str, str, int]]],
    version: str,
) -> str:
    lines: list[str] = [
        "# Rime dictionary",
        "# encoding: utf-8",
        "#",
        "# Minecraft Simplified Chinese dictionary scraped from zh.minecraft.wiki",
        "#",
        "# Author: MessQAQ2333",
        "# Source: https://zh.minecraft.wiki/api.php (variant=zh-cn)",
        "# Tone-annotated: Unicode diacritics via scripts/tone_annotator.py",
        "",
        "---",
        "name: minecraft",
        f'version: "{version}"',
        "sort: by_weight",
        "...",
        "",
    ]
    for sec_title, entries in sections.items():
        if not entries:
            continue
        lines.append(f"# {sec_title}")
        for text, code, weight in entries:
            lines.append(f"{text}\t{code}\t{weight}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_scrape(
    rime_dir: Path,
    dry_run: bool = False,
    force: bool = False,
    *,
    cache_dir: Optional[Path] = None,
    offline: bool = False,
) -> dict[str, Any]:
    """Run Minecraft wiki scrape and generate `dicts/minecraft.dict.yaml`."""
    t0 = time.monotonic()
    rime_dir = Path(rime_dir).resolve()
    cdir = Path(cache_dir).resolve() if cache_dir else (SCRIPT_DIR / ".cache" / "scrape_minecraft")
    dest_path = rime_dir / "dicts" / "minecraft.dict.yaml"

    client = CachedWikiClient(API_URL, cdir, force=force, offline=offline)
    t2s = _opencc.OpenCC("t2s") if _opencc is not None else None

    raw_by_section: OrderedDict[str, list[str]] = OrderedDict()
    raw_total = 0

    for spec in SECTION_SPECS:
        sec_label = spec["comment"]
        collected: list[str] = []

        for cat in spec.get("categories", []):
            LOG.info("[minecraft] Fetching %s ...", cat)
            members = client.get_category_members(cat)
            collected.extend(members)

        rd_targets = spec.get("redirect_targets", [])
        if rd_targets:
            LOG.info("[minecraft] Fetching redirects for %d %s targets ...", len(rd_targets), sec_label)
            collected.extend(client.get_redirects(rd_targets))

        for page in spec.get("parse_links_pages", []):
            LOG.info("[minecraft] Parsing links from %s ...", page)
            links = client.get_parse_links(page)
            # Keep potion/bottle/arrow related links on 药水 page
            collected.extend(
                l for l in links
                if any(kw in l for kw in ("药水", "药箭", "瓶", "箭", "龙息"))
            )

        for page in spec.get("parse_advancement_pages", []):
            LOG.info("[minecraft] Parsing advancements from %s ...", page)
            html_str = client.get_parse_html(page)
            collected.extend(extract_advancements_from_html(html_str))

        collected.extend(spec.get("extra_terms", []))
        raw_by_section[sec_label] = collected
        raw_total += len(collected)

    # Check if any candidate titles differ under t2s and confirm canonical zh-cn via MediaWiki API
    suspicious_trad: list[str] = []
    if t2s is not None:
        for titles in raw_by_section.values():
            for t in titles:
                base_t = STRIP_DISAMBIG_RE.sub("", t.strip())
                if base_t and t2s.convert(base_t) != base_t and "/" not in base_t and ":" not in base_t:
                    suspicious_trad.append(base_t)
    zh_cn_map: dict[str, str] = {}
    if suspicious_trad:
        LOG.info("[minecraft] Verifying %d variant titles via MediaWiki zh-cn ...", len(set(suspicious_trad)))
        zh_cn_map = client.convert_titles_zh_cn(suspicious_trad)

    # Initialize zero-dependency Unicode tone converter
    converter = DomainPinyinConverter(
        rime_dir,
        phrase_overrides=MC_PHRASE_OVERRIDES,
        char_overrides=MC_CHAR_OVERRIDES,
        offline=True,
    )

    sections_out: OrderedDict[str, list[tuple[str, str, int]]] = OrderedDict()
    seen_pairs: set[tuple[str, str]] = set()
    seen_terms: set[str] = set()
    skipped_1char = 0
    skipped_unconverted = 0
    per_section_counts: dict[str, int] = {}

    sec_key_by_label = {s["comment"]: s["key"] for s in SECTION_SPECS}

    for sec_label, raw_titles in raw_by_section.items():
        sec_key = sec_key_by_label[sec_label]
        entries: list[tuple[str, str, int]] = []
        for raw_t in raw_titles:
            base_t = STRIP_DISAMBIG_RE.sub("", raw_t.strip())
            resolved_t = zh_cn_map.get(base_t, raw_t)
            cleaned = clean_mc_title(resolved_t, t2s)
            if not cleaned or cleaned in seen_terms:
                continue
            # Skip pure 1-char everyday Chinese words already in 8105
            if len(cleaned) == 1 and cleaned in converter.single_chars_8105:
                skipped_1char += 1
                continue
            if cleaned in FORBIDDEN_LEGACY_TERMS:
                continue

            code = converter.convert(cleaned)
            if not code:
                skipped_unconverted += 1
                LOG.debug("[minecraft] Could not convert pinyin for: %s", cleaned)
                continue

            pair = (cleaned, code)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            seen_terms.add(cleaned)

            weight = compute_mc_weight(cleaned, sec_key, converter.base_word_weights)
            entries.append((cleaned, code, weight))

        # Sort each section descending by weight, then alphabetically for determinism
        entries.sort(key=lambda item: (-item[2], item[0]))
        sections_out[sec_label] = entries
        per_section_counts[sec_label] = len(entries)

    version = datetime.date.today().strftime("%Y.%m.%d")
    rendered = render_dict_yaml(sections_out, version=version)

    # Strict pre-write self-validation (YAML header + round-trip + forbidden legacy check)
    header_part = rendered.split("---", 1)[1].split("...", 1)[0]
    parsed_hdr = yaml.safe_load(header_part)
    assert isinstance(parsed_hdr, dict) and parsed_hdr.get("name") == "minecraft", "Invalid YAML header"
    assert "\r" not in rendered, "CRLF detected"
    for bad in FORBIDDEN_LEGACY_TERMS:
        assert f"\n{bad}\t" not in rendered, f"Forbidden legacy term leaked: {bad}"

    total_entries = sum(per_section_counts.values())
    if not dry_run:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest_path.with_name(dest_path.name + ".tmp")
        with open(tmp, "wb") as f:
            f.write(rendered.encode("utf-8"))
        os.replace(tmp, dest_path)

    elapsed = round(time.monotonic() - t0, 2)
    result = {
        "status": "dry_run" if dry_run else "updated",
        "output": str(dest_path),
        "version": version,
        "total_entries": total_entries,
        "raw_collected": raw_total,
        "skipped_1char_8105": skipped_1char,
        "skipped_unconverted": skipped_unconverted,
        "per_section": per_section_counts,
        "network_calls": client.network_calls,
        "cache_hits": client.cache_hits,
        "elapsed_s": elapsed,
    }
    LOG.info(
        "[minecraft] %s: %d entries across %d sections (net=%d, cache=%d, %.2fs)",
        result["status"], total_entries, len(per_section_counts),
        client.network_calls, client.cache_hits, elapsed,
    )
    return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scrape_minecraft.py",
        description="Scrape Simplified Chinese Minecraft dictionary from zh.minecraft.wiki.",
    )
    p.add_argument("--dry-run", action="store_true", help="Preview scrape without writing dicts/minecraft.dict.yaml")
    p.add_argument("--force", action="store_true", help="Bypass raw API cache and re-fetch from zh.minecraft.wiki")
    p.add_argument("--offline", action="store_true", help="Use cached API responses only (no network calls)")
    p.add_argument("--rime-dir", type=Path, default=SCRIPT_DIR.parent, help="Path to Rime user directory")
    p.add_argument(
        "--cache-dir",
        type=Path,
        default=SCRIPT_DIR / ".cache" / "scrape_minecraft",
        help="Directory for cached MediaWiki API responses",
    )
    p.add_argument("-v", "--verbose", action="store_true", help="Enable verbose logging")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    res = run_scrape(
        args.rime_dir,
        dry_run=args.dry_run,
        force=args.force,
        cache_dir=args.cache_dir,
        offline=args.offline,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
