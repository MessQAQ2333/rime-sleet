#!/usr/bin/env python3
"""Scrape Simplified Chinese Pokémon terminology from wiki.52poke.com.

Generates `dicts/pokemon.dict.yaml` covering Gen 1–9 Pokémon species (plus
Mega, Gigantamax, regional & notable forms), Moves, Abilities, Items, Regions
& Locations, Characters, and Terms & Works in canonical Simplified Chinese
(`zh-cn`), weighted to boost distinctive Pokémon terms without polluting
everyday typing, and annotated with Unicode tone diacritics via
`scripts/tone_annotator.py`.

Standalone usage:
    ./scripts/scrape_pokemon.py
    ./scripts/scrape_pokemon.py --dry-run
    ./scripts/scrape_pokemon.py --force
    ./scripts/scrape_pokemon.py --offline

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
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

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
    sanitize_toned_syllable,
    strip_tones,
    verify_roundtrip,
)

try:
    import opencc as _opencc  # type: ignore
except ImportError:
    _opencc = None

LOG = logging.getLogger("scrape_pokemon")

API_URL = "https://wiki.52poke.com/api.php"
USER_AGENT = "RimeSleetDictBot/1.0 (https://github.com/MessQAQ2333/rime-sleet)"
MIN_REQUEST_INTERVAL_S = 1.1  # Polite 1–1.5s throttling for 52Poké Wiki

# Fullwidth ASCII / punctuation normalization table
_FW_TABLE = str.maketrans(
    "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
    "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ・／",
    "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "abcdefghijklmnopqrstuvwxyz·/",
)

# Disambiguator suffixes cleanly stripped from 52Poké titles
STRIP_DISAMBIG_RE = re.compile(
    r"[（(](?:"
    r"宝可梦|寶可夢|招式|特性|道具|地区|地區|地点|地點|城镇|城鎮|城市|"
    r"属性|屬性|人物|游戏|遊戲|状态|狀態|天气|天氣|地形|能力|设施|設施|"
    r"组织|組織|角色|训练家|訓練家|动画|動畫|特别篇|特別篇|漫画|漫畫|"
    r"关都|關都|城都|丰缘|豐緣|神奥|神奧|合众|合眾|卡洛斯|阿罗拉|阿羅拉|"
    r"伽勒尔|伽勒爾|洗翠|帕底亚|帕底亞|核心系列|第一世代|第二世代|第三世代|"
    r"第四世代|第五世代|第六世代|第七世代|第八世代|第九世代"
    r")[）)]$"
)

# Titles matching any of these patterns are skipped outright
SKIP_TITLE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/"),
    re.compile(r":"),
    re.compile(
        r"[（(](?:TCG|TCGP|Pokémon\s*GO|Pokémon\s*Sleep|Pokémon\s*Masters|"
        r"大集结|大集結|旁支系列|不可思议迷宫|不可思議迷宮|探险寻宝|探險尋寶|"
        r"消歧义|消歧義|卡组|卡組|卡牌|训练家类型|訓練家類型|三只组对战|菜单|菜單|"
        r"信长的野望|信長的野望|随乐拍|隨樂拍|咖啡馆|咖啡館|绘本|繪本)[）)]",
        re.IGNORECASE,
    ),
    re.compile(r"^\d+号(?:道路|水路|公路|航道)$"),
    re.compile(r"^第?\d+号(?:道路|水路)$"),
    re.compile(r"^招式学习器\d+"),
    re.compile(r"^秘传学习器\d+"),
    re.compile(r"^技术机器\d+"),
    re.compile(r"^\d+号客房的钥匙$"),
    re.compile(r"^(?:不动台座|元气糖果|力量糖果|敏捷糖果|智慧糖果|勇气糖果|健壮糖果|心灵糖果|神奇糖果)(?:XS|XL|[SML])$"),
    re.compile(r"^(?:传说笔记|健康护符|兑换券|安全护符|幸运护符|探险护符|招财护符|治愈护符|耐力护符|经验护符|防御护符|秘密文件)\d+$"),
    re.compile(r"(?:列表$|小作品$|模板$|附录$|消歧义$|一览$|目录$|指南$|攻略$|图鉴$|投票$|分集$|片头曲$|片尾曲$)"),
    re.compile(r"^[A-Za-z0-9\s\-_.'!?,]+$"),
)

SKIP_EXACT_TITLES: frozenset[str] = frozenset({
    "招式",
    "特性",
    "道具",
    "树果",
    "精灵球",
    "地区",
    "地点",
    "城镇",
    "主角",
    "四天王",
    "冠军",
    "劲敌",
    "道馆馆主",
    "宝可梦博士",
    "对战设施",
    "属性",
    "世代",
    "术语",
    "首页",
    "主页",
    "未知",
    "无",
    "其他",
    "宝酷方",
    "玩具宝可梦",
    "游戏人物列表",
    "可能被永久错过的宝可梦",
    "带着一起走的宝可梦",
    "“大器晚成”的宝可梦",
})

# Generation categories on wiki.52poke.com (note Traditional 寶可夢 in cat titles)
POKEMON_GEN_CATEGORIES: list[str] = [
    "Category:第一世代寶可夢",
    "Category:第二世代寶可夢",
    "Category:第三世代寶可夢",
    "Category:第四世代寶可夢",
    "Category:第五世代寶可夢",
    "Category:第六世代寶可夢",
    "Category:第七世代寶可夢",
    "Category:第八世代寶可夢",
    "Category:第九世代寶可夢",
]

SPECIAL_POKEMON_CATEGORIES: dict[str, str] = {
    "legendary": "Category:传说的宝可梦",
    "mythical": "Category:幻之宝可梦",
    "paradox": "Category:悖谬宝可梦",
    "ultra_beast": "Category:究極異獸",
    "mega": "Category:可以超级进化的宝可梦",
    "gmax": "Category:可以超极巨化的宝可梦",
}

# Notable official regional & special forms (canonical Simplified Chinese)
NOTABLE_POKEMON_FORMS: list[str] = [
    # Mega X/Y & Primal & Ultra
    "超级喷火龙X", "超级喷火龙Y", "超级超梦X", "超级超梦Y",
    "原始固拉多", "原始盖欧卡", "究极奈克洛兹玛", "无极巨化无极汰那",
    "黄昏之鬃", "拂晓之翼", "小智版甲贺忍蛙", "羁绊变身",
    "焰白酋雷姆", "暗黑酋雷姆", "胡帕解放",
    "清洗洛托姆", "加热洛托姆", "结冰洛托姆", "旋转洛托姆", "切割洛托姆",
    "赫月月月熊", "苍响剑之王", "藏玛然特盾之王",
    "碧草面具", "水井面具", "火灶面具", "础石面具",
    "一击流武道熊师", "连击流武道熊师", "黑马蕾冠王", "白马蕾冠王",
    # Alola regional forms
    "阿罗拉雷丘", "阿罗拉穿山鼠", "阿罗拉穿山王", "阿罗拉六尾", "阿罗拉九尾",
    "阿罗拉地鼠", "阿罗拉三地鼠", "阿罗拉喵喵", "阿罗拉猫老大",
    "阿罗拉小拳石", "阿罗拉隆隆石", "阿罗拉隆隆岩",
    "阿罗拉臭泥", "阿罗拉臭臭泥", "阿罗拉椰蛋树", "阿罗拉嘎啦嘎啦",
    "阿罗拉小拉达", "阿罗拉拉达",
    # Galar regional forms
    "伽勒尔喵喵", "伽勒尔小火马", "伽勒尔烈焰马", "伽勒尔呆呆兽",
    "伽勒尔呆壳兽", "伽勒尔呆呆王", "伽勒尔大葱鸭", "伽勒尔双弹瓦斯",
    "伽勒尔魔墙人偶", "伽勒尔太阳珊瑚", "伽勒尔蛇纹熊", "伽勒尔直冲熊",
    "伽勒尔火红不倒翁", "伽勒尔达摩狒狒", "伽勒尔哭哭面具", "伽勒尔泥巴鱼",
    "伽勒尔急冻鸟", "伽勒尔闪电鸟", "伽勒尔火焰鸟",
    # Hisui regional forms
    "洗翠卡蒂狗", "洗翠风速狗", "洗翠霹雳电球", "洗翠顽皮雷弹",
    "洗翠火暴兽", "洗翠千针鱼", "洗翠狃拉", "洗翠大剑鬼",
    "洗翠裙儿小姐", "洗翠索罗亚", "洗翠索罗亚克", "洗翠勇士雄鹰",
    "洗翠黏美儿", "洗翠黏美龙", "洗翠冰岩怪", "洗翠狙射树枭",
    # Paldea regional forms
    "帕底亚肯泰罗", "帕底亚乌波",
]

MOVE_CATEGORIES: list[str] = [
    "Category:招式",
]

ABILITY_CATEGORIES: list[str] = [
    "Category:特性",
]

ITEM_CATEGORIES: list[str] = [
    "Category:道具",
    "Category:精灵球",
    "Category:树果",
    "Category:回复道具",
    "Category:战斗道具",
    "Category:普通道具",
    "Category:宝物",
    "Category:重要物品",
    "Category:Ｚ純晶",
    "Category:掉落物",
    "Category:食材",
]

LOCATION_CATEGORIES: list[str] = [
    "Category:地区",
    "Category:城镇",
    "Category:关都地区地点",
    "Category:城都地区地点",
    "Category:丰缘地区地点",
    "Category:神奥地区地点",
    "Category:合众地区地点",
    "Category:卡洛斯地区地点",
    "Category:阿羅拉地區地點",
    "Category:伽勒爾地區地點",
    "Category:洗翠地区地点",
    "Category:帕底亞地區地點",
    "Category:北上乡地点",
    "Category:蓝莓学园地点",
]

EXTRA_REGIONS: list[str] = [
    "关都", "城都", "丰缘", "神奥", "合众", "卡洛斯", "阿罗拉", "伽勒尔", "洗翠", "帕底亚",
    "北上乡", "蓝莓学园", "关都地区", "城都地区", "丰缘地区", "神奥地区", "合众地区",
    "卡洛斯地区", "阿罗拉地区", "伽勒尔地区", "洗翠地区", "帕底亚地区", "帕底亚巨坑",
    "第零区", "生态巨蛋", "石英高原", "白银山", "天冠山", "枪之柱", "冠军之路",
    "真新镇", "常磐市", "尼比市", "华蓝市", "枯叶市", "紫苑镇", "玉虹市", "浅红市", "红莲镇",
    "密阿雷市", "宫门市", "桌台市", "酿光市", "祝庆村",
]

CHARACTER_CATEGORIES: list[str] = [
    "Category:主角",
    "Category:宝可梦博士",
    "Category:四天王",
    "Category:冠军",
    "Category:勁敵",
    "Category:道馆馆主",
    "Category:關都地區道館館主",
    "Category:城都地區道館館主",
    "Category:豐緣地區道館館主",
    "Category:神奧地區道館館主",
    "Category:合眾地區道館館主",
    "Category:卡洛斯地區道館館主",
    "Category:伽勒爾地區道館館主",
    "Category:帕底亞地區道館館主",
    "Category:隊長",
]

EXTRA_CHARACTERS: list[str] = [
    # Iconic protagonists, professors, champions, rivals, villains & teams
    "大木博士", "空木博士", "小田卷博士", "山梨博士", "红豆杉博士", "布拉塔诺博士",
    "库库伊博士", "木兰博士", "索妮亚", "拉苯博士", "奥琳博士", "弗图博士",
    "小智", "小茂", "小刚", "小霞", "赤红", "青绿", "碧蓝", "竹兰", "希罗娜",
    "大吾", "米可利", "阿戴克", "艾莉丝", "卡露妮", "丹帝", "也慈",
    "莉莉艾", "格拉吉欧", "玛俐", "赫普", "彼特", "妮莫", "派帕", "牡丹", "奇树",
    "青木", "辛俐", "乌栗", "丹瑜", "克拉韦尔", "吉尼亚",
    "火箭队", "坂木", "武藏", "小次郎", "熔岩队", "赤焰松", "海洋队", "水梧桐",
    "银河队", "赤日", "等离子队", "魁奇思", "闪焰队", "弗拉达利",
    "骷髅队", "古兹马", "以太基金会", "露莎米奈", "呐喊队", "洛兹", "天星队",
]

TERM_CATEGORIES: list[str] = [
    "Category:术语",
    "Category:宝可梦相关术语",
    "Category:属性",
    "Category:对战设施",
    "Category:世代",
]

EXTRA_TERMS_AND_WORKS: list[str] = [
    # Brand & core titles
    "宝可梦", "精灵宝可梦", "神奇宝贝", "口袋妖怪",
    "宝可梦红绿", "宝可梦金银", "宝可梦水晶", "宝可梦红宝石", "宝可梦蓝宝石",
    "宝可梦绿宝石", "宝可梦火红叶绿", "宝可梦钻石珍珠", "宝可梦白金",
    "宝可梦心金魂银", "宝可梦黑白", "宝可梦黑2白2", "宝可梦XY",
    "宝可梦终极红宝石", "宝可梦始源蓝宝石", "宝可梦太阳月亮", "宝可梦究极之日",
    "宝可梦究极之月", "宝可梦剑盾", "宝可梦晶灿钻石", "宝可梦明亮珍珠",
    "宝可梦传说阿尔宙斯", "宝可梦朱紫", "宝可梦传说ZA",
    "宝可梦大集结", "宝可梦不可思议迷宫", "名侦探皮卡丘", "宝可梦随乐拍",
    # Core mechanics & competitive terms
    "太晶化", "星晶化", "太晶爆发", "太晶团体战", "太晶珠", "太晶属性", "太晶碎块",
    "极巨化", "超极巨化", "极巨团体战", "极巨腕带", "极巨招式", "超极巨招式",
    "超级进化", "超级石", "钥石", "原始回归", "Z招式", "Z纯晶", "Z手环", "Z强力手环",
    "对战塔", "对战开拓区", "对战树", "对战设施", "大师球级", "级别对战",
    "单打对战", "双打对战", "轮盘对战", "三打对战", "双打", "单打",
    "宝可梦中心", "宝可梦图鉴", "全国图鉴", "地区图鉴", "宝可梦联盟", "宝可梦道馆",
    "宝可梦训练家", "训练家", "道馆馆主", "四天王", "宝可梦冠军", "宝可梦博士",
    "传说的宝可梦", "幻之宝可梦", "悖谬宝可梦", "究极异兽", "地区形态", "地区鸟",
    "异色宝可梦", "闪光宝可梦", "准神", "御三家", "最初的伙伴",
    "种族值", "个体值", "努力值", "基础点数", "性格修正", "梦特性", "隐藏特性",
    "遗传招式", "蛋招式", "蛋群", "亲密度", "牵绊进化", "通讯进化", "进化石",
    "招式学习器", "秘传学习器", "特性膏药", "特性胶囊", "金色王冠", "银色王冠",
    "极限训练", "宝可病毒", "宝可梦培育", "宝可梦蛋", "野外露营", "宝可梦露营",
    "宝可梦华丽大赛", "华丽大赛", "属性相克", "本系加成", "效果绝佳", "效果不好",
    "要害", "先制招式", "优先度", "变化招式", "物理招式", "特殊招式",
    "晴天队", "雨天队", "沙暴队", "雪天队", "空间队", "戏法空间", "顺风队",
    "一般属性", "火属性", "水属性", "草属性", "电属性", "冰属性", "格斗属性",
    "毒属性", "地面属性", "飞行属性", "超能力属性", "虫属性", "岩石属性",
    "幽灵属性", "龙属性", "恶属性", "钢属性", "妖精属性", "星晶属性",
]

# High-value iconic Pokémon terms guaranteed 150-200 weight
ICONIC_POKEMON_TERMS: dict[str, int] = {
    "宝可梦": 200,
    "皮卡丘": 200,
    "伊布": 190,
    "妙蛙种子": 200,
    "妙蛙草": 160,
    "妙蛙花": 180,
    "小火龙": 190,
    "火恐龙": 160,
    "喷火龙": 200,
    "杰尼龟": 190,
    "卡咪龟": 160,
    "水箭龟": 180,
    "超梦": 200,
    "梦幻": 180,
    "耿鬼": 200,
    "快龙": 190,
    "卡比兽": 190,
    "暴鲤龙": 180,
    "拉普拉斯": 180,
    "可达鸭": 190,
    "胖丁": 180,
    "喵喵": 150,
    "百变怪": 190,
    "急冻鸟": 180,
    "闪电鸟": 180,
    "火焰鸟": 180,
    "洛奇亚": 190,
    "凤王": 180,
    "班基拉斯": 190,
    "巨钳螳螂": 190,
    "月精灵": 180,
    "太阳精灵": 180,
    "水君": 180,
    "雷公": 170,
    "炎帝": 170,
    "时拉比": 180,
    "固拉多": 200,
    "盖欧卡": 200,
    "烈空坐": 200,
    "裂空座": 120,
    "多边兽": 160,
    "沙奈朵": 200,
    "巨金怪": 190,
    "暴飞龙": 190,
    "火焰鸡": 190,
    "蜥蜴王": 180,
    "巨沼怪": 180,
    "美纳斯": 180,
    "基拉祈": 180,
    "代欧奇希斯": 180,
    "路卡利欧": 200,
    "烈咬陆鲨": 200,
    "阿尔宙斯": 200,
    "帝牙卢卡": 190,
    "帕路奇亚": 190,
    "骑拉帝纳": 190,
    "达克莱伊": 190,
    "波加曼": 180,
    "洛托姆": 190,
    "索罗亚克": 190,
    "火神蛾": 190,
    "三首恶龙": 190,
    "莱希拉姆": 180,
    "捷克罗姆": 180,
    "酋雷姆": 180,
    "甲贺忍蛙": 200,
    "仙子伊布": 190,
    "黏美龙": 190,
    "坚盾剑怪": 190,
    "哲尔尼亚斯": 180,
    "伊裴尔塔尔": 180,
    "基格尔德": 180,
    "谜拟丘": 200,
    "炽焰咆哮虎": 200,
    "木木枭": 190,
    "狙射树枭": 180,
    "索尔迦雷欧": 180,
    "露奈雅拉": 180,
    "奈克洛兹玛": 190,
    "多龙巴鲁托": 200,
    "苍响": 190,
    "藏玛然特": 190,
    "无极汰那": 190,
    "武道熊师": 190,
    "蕾冠王": 190,
    "颤弦蝾螈": 190,
    "闪焰王牌": 190,
    "轰擂金刚猩": 190,
    "钢铠鸦": 190,
    "新叶喵": 190,
    "呆火鳄": 190,
    "润水鸭": 190,
    "魔幻假面喵": 190,
    "骨纹巨声鳄": 190,
    "狂欢浪舞鸭": 180,
    "故勒顿": 200,
    "密勒顿": 200,
    "厄鬼椪": 200,
    "太乐巴戈斯": 200,
    "桃歹郎": 190,
    "古剑豹": 190,
    "古简蜗": 180,
    "古鼎鹿": 180,
    "古玉鱼": 190,
    "振翼发": 190,
    "铁包袱": 190,
    "轰鸣月": 190,
    "铁武者": 190,
    "铁臂膀": 190,
    "雄伟牙": 190,
    "赛富豪": 190,
    "巨锻匠": 190,
    "仆斩将军": 190,
    "弃世猴": 190,
    "十万伏特": 200,
    "流星群": 190,
    "龙星群": 180,
    "暗影球": 180,
    "冰冻光束": 180,
    "急冻光线": 120,
    "近身战": 180,
    "月亮之力": 180,
    "恶之波动": 180,
    "太晶爆发": 180,
    "巨兽斩": 180,
    "戏法空间": 190,
    "唱反调": 190,
    "威吓": 140,
    "大力士": 140,
    "多重鳞片": 180,
    "魔法防守": 180,
    "恶作剧之心": 180,
    "变幻自如": 180,
    "大师球": 200,
    "精灵球": 190,
    "超级球": 180,
    "高级球": 180,
    "究极球": 180,
    "讲究围巾": 200,
    "讲究眼镜": 190,
    "讲究头带": 190,
    "特性膏药": 200,
    "特性胶囊": 180,
    "生命宝珠": 190,
    "气势披带": 190,
    "进化奇石": 190,
    "突击背心": 190,
    "凸凸头盔": 190,
    "厚底靴": 180,
    "吃剩的东西": 180,
    "弱点保险": 180,
    "太晶化": 200,
    "极巨化": 200,
    "超极巨化": 200,
    "超级进化": 200,
    "Z招式": 190,
    "对战塔": 180,
    "大木博士": 200,
    "竹兰": 190,
    "希罗娜": 190,
    "关都": 180,
    "城都": 170,
    "丰缘": 180,
    "神奥": 180,
    "合众": 160,
    "卡洛斯": 180,
    "阿罗拉": 190,
    "伽勒尔": 190,
    "洗翠": 180,
    "帕底亚": 200,
}

# Curated Pokémon-specific pronunciation overrides
POKEMON_PHRASE_OVERRIDES: dict[str, str] = {
    "宝可梦": "bǎo kě mèng",
    "阿尔宙斯": "ā ěr zhòu sī",
    "耿鬼": "gěng guǐ",
    "多龙巴鲁托": "duō lóng bā lǔ tuō",
    "多龙梅西亚": "duō lóng méi xī yà",
    "多龙奇": "duō lóng qí",
    "固拉多": "gù lā duō",
    "盖欧卡": "gài ōu kǎ",
    "烈空坐": "liè kōng zuò",
    "快龙": "kuài lóng",
    "甲贺忍蛙": "jiǎ hè rěn wā",
    "沙奈朵": "shā nài duǒ",
    "路卡利欧": "lù kǎ lì ōu",
    "黏美龙": "nián měi lóng",
    "黏美儿": "nián měi ér",
    "黏黏宝": "nián nián bǎo",
    "颤弦蝾螈": "chàn xián róng yuán",
    "太晶化": "tài jīng huà",
    "太晶": "tài jīng",
    "太乐巴戈斯": "tài lè bā gē sī",
    "极巨化": "jí jù huà",
    "超极巨化": "chāo jí jù huà",
    "超级进化": "chāo jí jìn huà",
    "阿罗拉": "ā luó lā",
    "伽勒尔": "jiā lè ěr",
    "洗翠": "xǐ cuì",
    "帕底亚": "pà dǐ yà",
    "关都": "guān dū",
    "城都": "chéng dū",
    "丰缘": "fēng yuán",
    "神奥": "shén ào",
    "合众": "hé zhòng",
    "卡洛斯": "kǎ luò sī",
    "大木博士": "dà mù bó shì",
    "竹兰": "zhú lán",
    "皮卡丘": "pí kǎ qiū",
    "妙蛙种子": "miào wā zhǒng zǐ",
    "喷火龙": "pēn huǒ lóng",
    "苍响": "cāng xiǎng",
    "藏玛然特": "zàng mǎ rán tè",
    "无极汰那": "wú jí tài nà",
    "故勒顿": "gù lè dùn",
    "密勒顿": "mì lè dùn",
    "厄鬼椪": "è guǐ pèng",
    "桃歹郎": "táo dǎi láng",
    "蕾冠王": "lěi guān wáng",
    "小碎钻": "xiǎo suì zuàn",
    "晃晃斑": "huàng huàng bān",
    "防晃护符": "fáng huàng hù fú",
    "泥泥鳅": "ní ní qiū",
    "缝影": "féng yǐng",
    "长嚎": "cháng háo",
    "血月": "xuè yuè",
    "多重": "duō chóng",
    "恶之": "è zhī",
    "大都会": "dà dū huì",
    "姜荷博士": "jiāng hé bó shì",
    "武藏": "wǔ cáng",
    "港泊镇": "gǎng bó zhèn",
    "联系": "lián xì",
    "联系绳": "lián xì shéng",
    "大王": "dà wáng",
    "大王铜象": "dà wáng tóng xiàng",
    "薄荷": "bò he",
    "裂空座": "liè kōng zuò",
    "流星群": "liú xīng qún",
    "冰冻光束": "bīng dòng guāng shù",
    "急冻光线": "jí dòng guāng xiàn",
    "古剑豹": "gǔ jiàn bào",
    "古简蜗": "gǔ jiǎn wō",
    "古鼎鹿": "gǔ dǐng lù",
    "古玉鱼": "gǔ yù yú",
    "仆斩将军": "pū zhǎn jiāng jūn",
    "振翼发": "zhèn yì fà",
    "铁包袱": "tiě bāo fu",
    "铁臂膀": "tiě bì bǎng",
    "铁头壳": "tiě tóu ké",
    "重泥挽马": "zhòng ní wǎn mǎ",
    "泥驴仔": "ní lǘ zǎi",
    "长毛巨魔": "cháng máo jù mó",
    "长尾怪手": "cháng wěi guài shǒu",
    "长耳兔": "cháng ěr tù",
    "长翅鸥": "cháng chì ōu",
    "长鼻叶": "cháng bí yè",
    "长毛猪": "cháng máo zhū",
    "长毛狗": "cháng máo gǒu",
    "奇麒麟": "qí qí lín",
    "奇鲁莉安": "qí lǔ lì ān",
    "奇诺栗鼠": "qí nuò lì shǔ",
    "奇树": "qí shù",
    "威吓": "wēi hè",
    "唱反调": "chàng fǎn diào",
    "讲究围巾": "jiǎng jiū wéi jīn",
    "讲究眼镜": "jiǎng jiū yǎn jìng",
    "讲究头带": "jiǎng jiū tóu dài",
    "特性膏药": "tè xìng gāo yào",
    "十万伏特": "shí wàn fú tè",
    "龙星群": "lóng xīng qún",
    "悖谬宝可梦": "bèi miù bǎo kě mèng",
    "悖谬": "bèi miù",
    "呆壳兽": "dāi ké shòu",
    "甲壳茧": "jiǎ ké jiǎn",
    "甲壳龙": "jiǎ ké lóng",
    "大舌贝": "dà shé bèi",
    "刺甲贝": "cì jiǎ bèi",
    "铁甲贝": "tiě jiǎ bèi",
    "铁壳蛹": "tiě ké yǒng",
    "岩殿居蟹": "yán diàn jū xiè",
    "石居蟹": "shí jū xiè",
    "龟足巨铠": "guī zú jù kǎi",
    "龟脚脚": "guī jiǎo jiǎo",
    "多边兽Ⅱ": "duō biān shòu èr",
    "多边兽2": "duō biān shòu èr",
    "多边兽Z": "duō biān shòu z",
    "属性：空": "shǔ xìng kōng",
    "卡璞·鸣鸣": "kǎ pú míng míng",
    "卡璞·蝶蝶": "kǎ pú dié dié",
    "卡璞·哞哞": "kǎ pú mōu mōu",
    "卡璞·鳍鳍": "kǎ pú qí qí",
    "谜拟丘": "mí nǐ qiū",
    "谜拟Q": "mí nǐ q",
    "好胜": "hào shèng",
    "好胜蟹": "hào shèng xiè",
    "好胜毛蟹": "hào shèng máo xiè",
    "好坏星": "hǎo huài xīng",
    "超坏星": "chāo huài xīng",
    "大竺葵": "dà zhú kuí",
    "月桂叶": "yuè guì yè",
    "菊草叶": "jú cǎo yè",
    "火暴兽": "huǒ bào shòu",
    "大剑鬼": "dà jiàn guǐ",
    "狙射树枭": "jū shè shù xiāo",
    "西狮海壬": "xī shī hǎi rén",
    "炽焰咆哮虎": "chì yàn páo xiào hǔ",
    "轰擂金刚猩": "hōng léi jīn gāng xīng",
    "千面避役": "qiān miàn bì yì",
    "闪焰王牌": "shǎn yàn wáng pái",
    "钢铠鸦": "gāng kǎi yā",
    "坚盾剑怪": "jiān dùn jiàn guài",
    "魔幻假面喵": "mó huàn jiǎ miàn miāo",
    "骨纹巨声鳄": "gǔ wén jù shēng è",
    "狂欢浪舞鸭": "kuáng huān làng wǔ yā",
    "吃吼霸": "chī hǒu bà",
    "米立龙": "mǐ lì lóng",
    "盐石巨灵": "yán shí jù líng",
    "晶光花": "jīng guāng huā",
    "红莲铠骑": "hóng lián kǎi qí",
    "苍炎刃鬼": "cāng yán rèn guǐ",
    "土王": "tǔ wáng",
    "沼王": "zhǎo wáng",
    "巨锻匠": "jù duàn jiàng",
    "赛富豪": "sài fù háo",
    "弃世猴": "qì shì hóu",
    "故勒顿": "gù lè dùn",
    "密勒顿": "mì lè dùn",
    "猛雷鼓": "měng léi gǔ",
    "破空焰": "pò kōng yàn",
    "波荡水": "bō dàng shuǐ",
    "铁斑叶": "tiě bān yè",
    "铁磐岩": "tiě pán yán",
    "啃果虫": "kěn guǒ chóng",
    "苹裹龙": "píng guǒ lóng",
    "丰蜜龙": "fēng mì lóng",
    "裹蜜虫": "guǒ mì chóng",
    "蜜集大蛇": "mì jí dà shé",
    "来悲茶": "lái bēi chá",
    "怖思壶": "bù sī hú",
    "斯魔茶": "sī mó chá",
    "来悲粗茶": "lái bēi cū chá",
    "够赞狗": "gòu zàn gǒu",
    "愿增猿": "yuàn zēng yuán",
    "吉雉鸡": "jí zhì jī",
    "重磅冲撞": "zhòng bàng chōng zhuàng",
    "重踏": "zhòng tà",
    "重力": "zhòng lì",
    "蓄能焰袭": "xù néng yàn xí",
    "蓄电": "xù diàn",
    "贮水": "zhù shuǐ",
    "蜕皮": "tuì pí",
    "结实": "jiē shi",
    "恶作剧之心": "è zuò jù zhī xīn",
    "恶之波动": "è zhī bō dòng",
    "恶属性": "è shǔ xìng",
    "降雪": "jiàng xuě",
    "降雨": "jiàng yǔ",
    "Z招式": "z zhāo shì",
    "Z纯晶": "z chún jīng",
    "Z手环": "z shǒu huán",
    "Z强力手环": "z qiáng lì shǒu huán",
    "V热焰": "v rè yàn",
    "X剪刀": "x jiǎn dāo",
    "3D龙": "3d lóng",
    "宝可梦XY": "bǎo kě mèng xy",
    "宝可梦传说ZA": "bǎo kě mèng chuán shuō za",
    "宝可梦黑2白2": "bǎo kě mèng hēi èr bái èr",
    "超级喷火龙X": "chāo jí pēn huǒ lóng x",
    "超级喷火龙Y": "chāo jí pēn huǒ lóng y",
    "超级超梦X": "chāo jí chāo mèng x",
    "超级超梦Y": "chāo jí chāo mèng y",
    "宝可梦朱紫": "bǎo kě mèng zhū zǐ",
    "宝可梦剑盾": "bǎo kě mèng jiàn dùn",
    "宝可梦传说阿尔宙斯": "bǎo kě mèng chuán shuō ā ěr zhòu sī",
    "超级球": "chāo jí qiú",
    "高级球": "gāo jí qiú",
    "大师球": "dà shī qiú",
    "究极球": "jiū jí qiú",
    "吃剩的东西": "chī shèng de dōng xi",
    "凸凸头盔": "tū tū tóu kuī",
    "厚底靴": "hòu dǐ xuē",
    "突击背心": "tū jī bèi xīn",
    "进化奇石": "jìn huà qí shí",
    "重重": "chóng chóng",
    "连环巴掌": "lián huán bā zhǎng",
    "摇尾巴": "yáo wěi ba",
    "铁尾": "tiě wěi",
    "龙尾": "lóng wěi",
    "水流尾": "shuǐ liú wěi",
    "毒尾": "dú wěi",
    "弹跳": "tán tiào",
    "种子炸弹": "zhǒng zǐ zhà dàn",
    "种子机关枪": "zhǒng zǐ jī guān qiāng",
    "寄生种子": "jì shēng zhǒng zǐ",
    "魔法闪耀": "mó fǎ shǎn yào",
    "嬉闹": "xī nào",
    "撒娇": "sā jiāo",
    "撒菱": "sǎ líng",
    "毒菱": "dú líng",
    "隐形岩": "yǐn xíng yán",
    "高速旋转": "gāo sù xuán zhuǎn",
    "清除浓雾": "qīng chú nóng wù",
    "精神强念": "jīng shén qiáng niàn",
    "精神冲击": "jīng shén chōng jī",
    "广域战力": "guǎng yù zhàn lì",
    "戏法空间": "xì fǎ kōng jiān",
    "守住": "shǒu zhù",
    "看穿": "kàn chuān",
    "替身": "tì shēn",
    "剧毒": "jù dú",
    "鬼火": "guǐ huǒ",
    "电磁波": "diàn cí bō",
    "蘑菇孢子": "mó gu bāo zǐ",
    "催眠粉": "cuī mián fěn",
    "顺风": "shùn fēng",
    "击掌奇袭": "jī zhǎng qí xí",
    "神速": "shén sù",
    "水流喷射": "shuǐ liú pēn shè",
    "子弹拳": "zǐ dàn quán",
    "音速拳": "yīn sù quán",
    "冰砾": "bīng lì",
    "影子偷袭": "yǐng zi tōu xí",
    "突袭": "tū xí",
    "拍落": "pāi luò",
    "急速折返": "jí sù zhé fǎn",
    "伏特替换": "fú tè tì huàn",
    "快速折返": "kuài sù zhé fǎn",
    "抛下狠话": "pāo xià hěn huà",
    "剑舞": "jiàn wǔ",
    "诡计": "guǐ jì",
    "龙之舞": "lóng zhī wǔ",
    "蝶舞": "dié wǔ",
    "破壳": "pò ké",
    "腹鼓": "fù gǔ",
    "冥想": "míng xiǎng",
    "健美": "jiàn měi",
    "铁壁": "tiě bì",
    "扑击": "pū jī",
    "大字爆炎": "dà zì bào yán",
    "喷射火焰": "pēn shè huǒ yàn",
    "过热": "guò rè",
    "闪焰冲锋": "shǎn yàn chōng fēng",
    "水炮": "shuǐ pào",
    "热水": "rè shuǐ",
    "暴风雪": "bào fēng xuě",
    "打雷": "dǎ léi",
    "日光束": "rì guāng shù",
    "飞叶风暴": "fēi yè fēng bào",
    "终极吸取": "zhōng jí xī qǔ",
    "能量球": "néng liàng qiú",
    "污泥炸弹": "wū ní zhà dàn",
    "垃圾射击": "lā jī shè jī",
    "大地之力": "dà dì zhī lì",
    "十万马力": "shí wàn mǎ lì",
    "暴风": "bào fēng",
    "空气斩": "kōng qì zhǎn",
    "勇鸟猛攻": "yǒng niǎo měng gōng",
    "岩崩": "yán bēng",
    "尖石攻击": "jiān shí gōng jī",
    "岩石封锁": "yán shí fēng suǒ",
    "加农光炮": "jiā nóng guāng pào",
    "铁头": "tiě tóu",
    "彗星拳": "huì xīng quán",
    "逆鳞": "nì lín",
    "龙爪": "lóng zhǎo",
    "龙之波动": "lóng zhī bō dòng",
    "真气弹": "zhēn qì dàn",
    "波导弹": "bō dǎo dàn",
    "吸取拳": "xī qǔ quán",
    "羽栖": "yǔ qī",
    "自我再生": "zì wǒ zài shēng",
    "晨光": "chén guāng",
    "光合作用": "guāng hé zuò yòng",
    "月光": "yuè guāng",
    "偷懒": "tōu lǎn",
    "生蛋": "shēng dàn",
    "睡觉": "shuì jiào",
    "梦话": "mèng huà",
    "大木": "dà mù",
    "奇巴纳": "qí bā nà",
    "露璃娜": "lù lí nà",
    "彩豆": "cǎi dòu",
    "欧尼奥": "ōu ní ào",
    "玛瓜": "mǎ guā",
    "美蓉": "měi róng",
    "聂梓": "niè zǐ",
    "亚洛": "yà luò",
    "卡芜": "kǎ wú",
    "波普菈": "bō pǔ lā",
    "寇沙": "kòu shā",
    "阿枫": "ā fēng",
    "海岱": "hǎi dài",
    "莱姆": "lái mǔ",
    "莉普": "lì pǔ",
    "古鲁夏": "gǔ lǔ xià",
    "八朔": "bā shuò",
    "波琵": "bō pí",
    "阿蜜": "ā mì",
    "小茜": "xiǎo qiàn",
    "小椿": "xiǎo chūn",
    "阿速": "ā sù",
    "阿笔": "ā bǐ",
    "松叶": "sōng yè",
    "阿四": "ā sì",
    "柳伯": "liǔ bó",
    "杜娟": "dù juān",
    "藤树": "téng shù",
    "铁旋": "tiě xuán",
    "亚莎": "yà shā",
    "千里": "qiān lǐ",
    "娜琪": "nà qí",
    "枫与南": "fēng yǔ nán",
    "亚当": "yà dāng",
    "瓢太": "piáo tài",
    "菜种": "cài zhǒng",
    "阿李": "ā lǐ",
    "吉宪": "jí xiàn",
    "梅丽莎": "méi lì shā",
    "东瓜": "dōng guā",
    "小菘": "xiǎo sōng",
    "电次": "diàn cì",
    "电磁": "diàn cí",
    "希巴": "xī bā",
    "菊子": "jú zi",
    "科拿": "kē ná",
    "阿桔": "ā jú",
    "一树": "yī shù",
    "梨花": "lí huā",
    "花月": "huā yuè",
    "芙蓉": "fú róng",
    "波妮": "bō nī",
    "源治": "yuán zhì",
    "阿柳": "ā liǔ",
    "菊野": "jú yě",
    "大叶": "dà yè",
    "悟松": "wù sōng",
    "婉龙": "wǎn lóng",
    "越橘": "yuè jú",
    "嘉德丽雅": "jiā dé lì yǎ",
    "连武": "lián wǔ",
    "帕琦拉": "pà qí lā",
    "志米": "zhì mǐ",
    "雁铠": "yàn kǎi",
    "朵拉塞娜": "duǒ lā sài nà",
    "哈拉": "hā lā",
    "丽姿": "lì zī",
    "阿塞萝拉": "ā sài luó lā",
    "卡希丽": "kǎ xī lì",
    "马睿因": "mǎ ruì yīn",
    "库库伊": "kù kù yī",
    "哈乌": "hā wū",
    "默丹": "mò dān",
    "哈普乌": "hā pǔ wū",
    "真新镇": "zhēn xīn zhèn",
    "常磐市": "cháng pán shì",
    "尼比市": "ní bǐ shì",
    "华蓝市": "huá lán shì",
    "枯叶市": "kū yè shì",
    "紫苑镇": "zǐ yuàn zhèn",
    "玉虹市": "yù hóng shì",
    "浅红市": "qiǎn hóng shì",
    "红莲镇": "hóng lián zhèn",
    "满金市": "mǎn jīn shì",
    "缘朱市": "yuán zhū shì",
    "水静市": "shuǐ jìng shì",
    "凯那市": "kǎi nà shì",
    "琉璃市": "liú lí shì",
    "彩幽市": "cǎi yōu shì",
    "祝庆市": "zhù qìng shì",
    "帷幕市": "wéi mù shì",
    "滨海市": "bīn hǎi shì",
    "飞云市": "fēi yún shì",
    "雷文市": "léi wén shì",
    "双龙市": "shuāng lóng shì",
    "密阿雷市": "mì ā léi shì",
    "宫门市": "gōng mén shì",
    "拳关市": "quán guān shì",
    "机擎市": "jī qíng shì",
    "桌台市": "zhuō tái shì",
    "酿光市": "niàng guāng shì",
    "霜抹山": "shuāng mǒ shān",
    "溯传镇": "sù chuán zhèn",
    "翠绿镇": "cuì lǜ zhèn",
    "祝庆村": "zhù qìng cūn",
}

POKEMON_CHAR_OVERRIDES: dict[str, str] = {
    "露": "lù",
    "黏": "nián",
    "蝾": "róng",
    "螈": "yuán",
    "椪": "pèng",
    "狃": "niǔ",
    "铠": "kǎi",
    "枭": "xiāo",
    "獒": "áo",
    "蚪": "dǒu",
    "雉": "zhì",
    "砾": "lì",
    "竺": "zhú",
    "壬": "rén",
    "栖": "qī",
    "孢": "bāo",
    "菱": "líng",
    "葩": "pā",
    "菈": "lā",
    "琵": "pí",
    "菘": "sōng",
    "琦": "qí",
    "茜": "qiàn",
    "芜": "wú",
    "朔": "shuò",
    "岱": "dài",
    "磐": "pán",
    "璞": "pú",
    "鳍": "qí",
    "哞": "mōu",
    "喵": "miāo",
    "嘎": "gā",
    "咔": "kā",
    "噗": "pū",
    "呱": "guā",
    "噜": "lū",
    "咕": "gū",
    "哒": "dā",
    "咪": "mī",
    "哇": "wā",
    "吼": "hǒu",
    "啃": "kěn",
    "裹": "guǒ",
    "孵": "fū",
    "蜕": "tuì",
    "贮": "zhù",
    "蓄": "xù",
    "悖": "bèi",
    "谬": "miù",
    "伽": "jiā",
    "耿": "gěng",
    "钥": "yào",
    "釉": "yòu",
    "珀": "pò",
    "蝠": "fú",
    "鳄": "è",
    "蜴": "yì",
    "蜓": "tíng",
    "螳": "táng",
    "螂": "láng",
    "蚁": "yǐ",
    "蛾": "é",
    "蝶": "dié",
    "蛹": "yǒng",
    "茧": "jiǎn",
    "蝎": "xiē",
    "蜈": "wú",
    "蚣": "gōng",
    "蟹": "xiè",
    "虾": "xiā",
    "鲤": "lǐ",
    "鲨": "shā",
    "鲸": "jīng",
    "鳗": "mán",
    "鳅": "qiū",
    "鲶": "nián",
    "鲈": "lú",
    "鱿": "yóu",
    "螺": "luó",
    "贝": "bèi",
    "蚌": "bàng",
    "龟": "guī",
    "蛙": "wā",
    "蟾": "chán",
    "蜥": "xī",
    "蛇": "shé",
    "蟒": "mǎng",
    "鸦": "yā",
    "雀": "què",
    "鹰": "yīng",
    "雕": "diāo",
    "鹤": "hè",
    "鹳": "guàn",
    "鸥": "ōu",
    "鹭": "lù",
    "鹅": "é",
    "鸭": "yā",
    "鸽": "gē",
    "鹦": "yīng",
    "鹉": "wǔ",
    "孔": "kǒng",
    "鹊": "què",
    "燕": "yàn",
    "蝠": "fú",
    "貂": "diāo",
    "鼬": "yòu",
    "獾": "huān",
    "狐": "hú",
    "狼": "láng",
    "豹": "bào",
    "狮": "shī",
    "虎": "hǔ",
    "熊": "xióng",
    "鹿": "lù",
    "羚": "líng",
    "驼": "tuó",
    "犀": "xī",
    "象": "xiàng",
    "猿": "yuán",
    "猩": "xīng",
    "猴": "hóu",
    "鼠": "shǔ",
    "兔": "tù",
    "豚": "tún",
    "獭": "tǎ",
    "狸": "lí",
    "猬": "wèi",
    "鼹": "yǎn",
    "袋": "dài",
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
        backoff = 2.0
        last_err: Optional[Exception] = None
        for attempt in range(1, 6):
            elapsed = time.monotonic() - self._last_req_ts
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            try:
                self._last_req_ts = time.monotonic()
                resp = self.session.get(self.api_url, params=full_params, timeout=35)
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
                time.sleep(min(backoff, 25.0))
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

    def get_page_links(self, page: str) -> list[str]:
        titles: list[str] = []
        cont: dict[str, Any] = {}
        page_num = 0
        while True:
            page_num += 1
            params: dict[str, Any] = {
                "action": "query",
                "titles": page,
                "prop": "links",
                "plnamespace": "0",
                "pllimit": "500",
                "variant": "zh-cn",
            }
            params.update(cont)
            data = self.request_json(f"links_{page}_p{page_num}", params)
            for p in data.get("query", {}).get("pages", {}).values():
                for lk in p.get("links", []):
                    if lk.get("ns") == 0 and isinstance(lk.get("title"), str):
                        titles.append(lk["title"])
            if "continue" in data:
                cont = dict(data["continue"])
            else:
                break
        return titles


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

        self.phrase_map: dict[str, str] = {}
        self._load_weighted_rime_phrases(self.dicts_dir / "duoyin.dict.yaml")
        self._load_weighted_rime_phrases(self.dicts_dir / "base.dict.yaml")

        for (word, _base), toned in self.annotator.tier1_phrases.items():
            if word not in self.phrase_map:
                self.phrase_map[word] = toned
        for (word, _base), toned in self.annotator.tier2_phrases.items():
            if word not in self.phrase_map:
                self.phrase_map[word] = toned

        self.char_map: dict[str, str] = {}
        wx_best: dict[str, tuple[str, int]] = {}
        for (ch, _base), bucket in self.annotator.wx_char.items():
            if not bucket:
                continue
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

        # Expand Roman numeral Ⅱ (Porygon2 = 多边兽Ⅱ) cleanly
        work = text.replace("Ⅱ", "二").replace("Ⅰ", "一").replace("Ⅲ", "三")

        tokens: list[tuple[str, str]] = []
        i = 0
        n = len(work)
        while i < n:
            ch = work[i]
            if is_han_char(ch):
                j = i + 1
                while j < n and is_han_char(work[j]):
                    j += 1
                tokens.append(("han", work[i:j]))
                i = j
            elif ch.isascii() and ch.isalpha():
                j = i + 1
                while j < n and work[j].isascii() and work[j].isalpha():
                    j += 1
                tokens.append(("ascii", work[i:j].lower()))
                i = j
            elif ch.isascii() and ch.isdigit():
                digit_han = "〇一二三四五六七八九"[int(ch)]
                tokens.append(("han", digit_han))
                i += 1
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
        if JQXY_UMLAUT_RE.search(code):
            return None
        if not verify_roundtrip(strip_tones(code), code):
            return None
        for tok in out_syls:
            if len(STRICT_TONE_VOWEL_RE.findall(tok)) > 1:
                return None
        return code


# ---------------------------------------------------------------------------
# Cleaning & weighting
# ---------------------------------------------------------------------------
def clean_pokemon_title(raw_title: str, t2s_conv: Any, *, allow_colon: bool = False) -> Optional[str]:
    """Clean and normalize a 52Poké Wiki title to canonical Simplified Chinese."""
    title = raw_title.strip().translate(_FW_TABLE)
    if not title:
        return None
    if t2s_conv is not None:
        title = t2s_conv.convert(title)

    for pat in SKIP_TITLE_PATTERNS:
        if pat.search(title):
            return None

    title = STRIP_DISAMBIG_RE.sub("", title).strip()
    if not title:
        return None

    # Skip leftover parentheticals (usually non-mainline / anime episode / disambig)
    if "（" in title or "）" in title or "(" in title or ")" in title:
        return None

    # Remove spaces inside Chinese strings (keep space only between Latin words)
    title = re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fffA-Za-z0-9])", "", title)
    title = re.sub(r"(?<=[A-Za-z0-9])\s+(?=[\u4e00-\u9fff])", "", title)
    title = title.strip()

    for pat in SKIP_TITLE_PATTERNS:
        if pat.search(title):
            return None

    if title in SKIP_EXACT_TITLES:
        return None

    # Keep 属性：空 intact; strip stray noisy punctuation elsewhere
    if title != "属性：空":
        if any(ch in title for ch in ("？", "！", "?", "!", "，", "。", "；", "“", "”", "\"", "'", "…", "—", "~")):
            return None
        if not allow_colon and ("：" in title or ":" in title):
            return None

    han_chars = [c for c in title if is_han_char(c)]
    if not han_chars:
        return None
    if len(han_chars) > 12 or len(title) > 15:
        return None

    # Filter out generic numbered items / cards / codes
    if re.search(r"(?:TM|TR|HM)\d+", title, re.IGNORECASE):
        return None

    return title


def compute_pokemon_weight(
    term: str,
    section_key: str,
    base_word_weights: dict[str, int],
    *,
    is_special_species: bool = False,
) -> int:
    """Assign thoughtful weights: iconic Pokémon 100-200, generic everyday words 10-30."""
    if term in ICONIC_POKEMON_TERMS:
        return ICONIC_POKEMON_TERMS[term]

    base_w = base_word_weights.get(term, 0)
    han_len = sum(1 for c in term if is_han_char(c))

    # Everyday common words already in base.dict.yaml -> low weight so normal typing isn't polluted!
    if base_w >= 500:
        return 10 if han_len <= 2 else 18
    if base_w >= 50:
        return 15 if han_len <= 2 else 25
    if base_w > 0:
        return 25 if han_len <= 2 else 45

    # Distinctive Pokémon terms not common in everyday Chinese
    if section_key == "species":
        if is_special_species:
            return 160
        return 140 if han_len >= 3 else 110
    if section_key == "forms":
        return 110
    if section_key == "moves":
        return 125 if han_len >= 3 else 80
    if section_key == "abilities":
        return 125 if han_len >= 3 else 80
    if section_key == "items":
        return 120 if han_len >= 3 else 75
    if section_key == "locations":
        return 100 if han_len >= 3 else 60
    if section_key == "characters":
        return 110 if han_len >= 3 else 70
    if section_key == "terms":
        return 120 if han_len >= 3 else 75
    return 100


def render_dict_yaml(
    sections: OrderedDict[str, list[tuple[str, str, int]]],
    version: str,
) -> str:
    lines: list[str] = [
        "# Rime dictionary",
        "# encoding: utf-8",
        "#",
        "# Pokémon Simplified Chinese dictionary scraped from wiki.52poke.com",
        "#",
        "# Author: MessQAQ2333",
        "# Source: https://wiki.52poke.com/api.php (zh-cn)",
        "# Tone-annotated: Unicode diacritics via scripts/tone_annotator.py",
        "",
        "---",
        "name: pokemon",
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
    """Run 52Poké Wiki scrape and generate `dicts/pokemon.dict.yaml`."""
    t0 = time.monotonic()
    rime_dir = Path(rime_dir).resolve()
    cdir = Path(cache_dir).resolve() if cache_dir else (SCRIPT_DIR / ".cache" / "scrape_pokemon")
    dest_path = rime_dir / "dicts" / "pokemon.dict.yaml"

    client = CachedWikiClient(API_URL, cdir, force=force, offline=offline)
    t2s = _opencc.OpenCC("t2s") if _opencc is not None else None

    # 1. Pokémon species (Gen 1–9 + special categories + forms)
    species_raw: list[str] = ["裂空座"]
    for cat in POKEMON_GEN_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        species_raw.extend(client.get_category_members(cat))

    special_sets: dict[str, set[str]] = {}
    for skey, cat in SPECIAL_POKEMON_CATEGORIES.items():
        LOG.info("[pokemon] Fetching %s ...", cat)
        members = client.get_category_members(cat)
        cleaned_set: set[str] = set()
        for m in members:
            c = clean_pokemon_title(m, t2s, allow_colon=True)
            if c:
                cleaned_set.add(c)
        special_sets[skey] = cleaned_set
        species_raw.extend(members)

    special_species = (
        special_sets.get("legendary", set())
        | special_sets.get("mythical", set())
        | special_sets.get("paradox", set())
        | special_sets.get("ultra_beast", set())
    )

    # Auto-derive canonical Mega & Gigantamax forms from 52Poké's own categories
    derived_forms: list[str] = list(NOTABLE_POKEMON_FORMS)
    for sp in sorted(special_sets.get("mega", set())):
        if len(sp) <= 6 and not sp.startswith("超级"):
            derived_forms.append(f"超级{sp}")
    for sp in sorted(special_sets.get("gmax", set())):
        if len(sp) <= 6 and not sp.startswith("超极巨"):
            derived_forms.append(f"超极巨化{sp}")

    # 2. Moves (plus widely used classic names alongside official 52Poké names)
    moves_raw: list[str] = ["龙星群", "急冻光线"]
    for cat in MOVE_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        moves_raw.extend(client.get_category_members(cat))

    # 3. Abilities
    abilities_raw: list[str] = []
    for cat in ABILITY_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        abilities_raw.extend(client.get_category_members(cat))

    # 4. Items
    items_raw: list[str] = []
    for cat in ITEM_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        items_raw.extend(client.get_category_members(cat))

    # 5. Regions & Locations
    locations_raw: list[str] = list(EXTRA_REGIONS)
    for cat in LOCATION_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        locations_raw.extend(client.get_category_members(cat))

    # 6. Characters
    characters_raw: list[str] = list(EXTRA_CHARACTERS)
    for cat in CHARACTER_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        characters_raw.extend(client.get_category_members(cat))

    # 7. Terms & Works
    terms_raw: list[str] = list(EXTRA_TERMS_AND_WORKS)
    for cat in TERM_CATEGORIES:
        LOG.info("[pokemon] Fetching %s ...", cat)
        terms_raw.extend(client.get_category_members(cat))

    # Initialize zero-dependency Unicode tone converter
    converter = DomainPinyinConverter(
        rime_dir,
        phrase_overrides=POKEMON_PHRASE_OVERRIDES,
        char_overrides=POKEMON_CHAR_OVERRIDES,
        offline=True,
    )

    section_inputs: list[tuple[str, str, list[str]]] = [
        ("宝可梦", "species", species_raw),
        ("宝可梦形态", "forms", derived_forms),
        ("招式", "moves", moves_raw),
        ("特性", "abilities", abilities_raw),
        ("道具", "items", items_raw),
        ("地区与地点", "locations", locations_raw),
        ("人物", "characters", characters_raw),
        ("术语与作品", "terms", terms_raw),
    ]

    sections_out: OrderedDict[str, list[tuple[str, str, int]]] = OrderedDict()
    seen_pairs: set[tuple[str, str]] = set()
    seen_terms: set[str] = set()
    skipped_1char = 0
    skipped_unconverted = 0
    per_section_counts: dict[str, int] = {}

    for sec_label, sec_key, raw_titles in section_inputs:
        entries: list[tuple[str, str, int]] = []
        for raw_t in raw_titles:
            cleaned = clean_pokemon_title(raw_t, t2s, allow_colon=(sec_key == "species"))
            if not cleaned or cleaned in seen_terms:
                continue
            # Skip pure 1-char everyday Chinese words already in 8105
            if len(cleaned) == 1 and cleaned in converter.single_chars_8105:
                skipped_1char += 1
                continue

            code = converter.convert(cleaned)
            if not code:
                skipped_unconverted += 1
                LOG.debug("[pokemon] Could not convert pinyin for: %s", cleaned)
                continue

            pair = (cleaned, code)
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            seen_terms.add(cleaned)

            weight = compute_pokemon_weight(
                cleaned,
                sec_key,
                converter.base_word_weights,
                is_special_species=(cleaned in special_species),
            )
            entries.append((cleaned, code, weight))

        entries.sort(key=lambda item: (-item[2], item[0]))
        sections_out[sec_label] = entries
        per_section_counts[sec_label] = len(entries)

    version = datetime.date.today().strftime("%Y.%m.%d")
    rendered = render_dict_yaml(sections_out, version=version)

    # Strict pre-write self-validation
    header_part = rendered.split("---", 1)[1].split("...", 1)[0]
    parsed_hdr = yaml.safe_load(header_part)
    assert isinstance(parsed_hdr, dict) and parsed_hdr.get("name") == "pokemon", "Invalid YAML header"
    assert "\r" not in rendered, "CRLF detected"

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
        "skipped_1char_8105": skipped_1char,
        "skipped_unconverted": skipped_unconverted,
        "per_section": per_section_counts,
        "network_calls": client.network_calls,
        "cache_hits": client.cache_hits,
        "elapsed_s": elapsed,
    }
    LOG.info(
        "[pokemon] %s: %d entries across %d sections (net=%d, cache=%d, %.2fs)",
        result["status"], total_entries, len(per_section_counts),
        client.network_calls, client.cache_hits, elapsed,
    )
    return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="scrape_pokemon.py",
        description="Scrape Simplified Chinese Pokémon dictionary from wiki.52poke.com.",
    )
    p.add_argument("--dry-run", action="store_true", help="Preview scrape without writing dicts/pokemon.dict.yaml")
    p.add_argument("--force", action="store_true", help="Bypass raw API cache and re-fetch from wiki.52poke.com")
    p.add_argument("--offline", action="store_true", help="Use cached API responses only (no network calls)")
    p.add_argument("--rime-dir", type=Path, default=SCRIPT_DIR.parent, help="Path to Rime user directory")
    p.add_argument(
        "--cache-dir",
        type=Path,
        default=SCRIPT_DIR / ".cache" / "scrape_pokemon",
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
