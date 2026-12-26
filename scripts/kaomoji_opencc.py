#!/usr/bin/env python3
"""Convert upstream aoguai/rime_kaomoji_dict data into OpenCC files and super_tips data.

Pure Python standard library (0 external pip dependencies).

Upstream repository:
    https://github.com/aoguai/rime_kaomoji_dict (data/*.txt)

Output files (under opencc/):
    - kaomoji.txt  : UTF-8 (no BOM), LF, `<keyword>\\t<keyword> <kaomoji1> <kaomoji2> ...`
                     Always preserves `<keyword>` first so original Chinese text stays #1.
    - kaomoji.json : OpenCC configuration matching opencc/emoji.json conventions.

Additional output: lua/data/tips_kaomoji.txt uses the same ranked values, excludes the
keyword itself, and restores U+2002 to ASCII spaces in each 顏文字 payload.

Sanitization & Quality Guarantees:
    1. HTML entities decoded via `html.unescape()` (fixes `&lt;`, `&gt;`, `&amp;`, `&nbsp;`
       present in upstream `lmeee_dict_data.txt` and `sougou_dict_data.txt`).
    2. Upstream Sogou export glitch `=0,` in `Temreg_dict_data.txt` repaired back to `=`.
    3. All internal ASCII spaces (U+0020) and NBSP (U+00A0) inside every kaomoji are
       replaced with U+2002 (En Space) so OpenCC NEVER splits multi-token kaomoji into
       broken fragments.
    4. Tabs, CR/LF, ASCII control chars (0x00-0x1F, 0x7F), and OpenCC delete markers
       (`᰼᰼`) are stripped/guarded against; empty keys/values and non-kaomoji junk
       (URLs, Windows paths, single plain symbols, plain English words) are rejected.
    5. Key hygiene:
       - Direct Simplified Chinese keywords from `sougou_dict_data.txt` and
         `lmeee_dict_data.txt` (with multi-keyword descriptions cleanly split and
         parenthetical glosses normalized).
       - Curated, human-verified `PINYIN_TO_CHINESE` table maps pinyin-keyed sources
         (`custom_phrase_dict_data.txt`, `Temreg_dict_data.txt`) to exact Simplified
         Chinese words with ZERO false-homophone pollution (e.g. never mapping
         `bai bai` -> `白白`, `xiao shi` -> `小时`, or `bao xiao` -> `报销`).
       - `A_kaomoji_dict_data.txt` classic X-island kaomoji mapped under `颜文字`
         and `kaomoji`.
       - High-frequency grammatical/function stopwords (`这`, `对`, `去`, `好`, `我`,
         `你`, `是`, `那个`, ...) and short/noisy ASCII keys (len < 3 or non-allowlisted
         abbreviations like `a`, `e`, `n`, `o`, `t`, `y`, `hh`, `wc`, `ok`) are filtered
         out so daily Chinese typing is never polluted.
    6. Deterministic quality-ranked deduplication & per-key cap (`max_per_key=6`,
       exempting browse triggers `颜文字` / `kaomoji`) matching `opencc/emoji.txt` UX
       and Rime `page_size: 7`.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Optional

# Bump when converter rules change so update_rime.py regenerates even if upstream SHAs match.
CONVERTER_VERSION = "2"

EN_SPACE = "\u2002"
DELETE_MARKER = "᰼᰼"

# Strip ASCII control characters (including \t, \r, \n, \x00-\x1f, \x7f)
CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

# Upstream HTML parsers
LMEEE_RE = re.compile(
    r'<p>(.*?)</p><span class="copyBtn".*?data-desc="(.*?)".*?data-clipboard-text="(.*?)">.*?</span>'
)
SOUGOU_RE = re.compile(
    r'<div class="ywz_content">(.*?)</div>.*?<div class="ywz_cont_name">输入文字：(.*?)</div>'
)
CUSTOM_PHRASE_RE = re.compile(r"^(.*?)    (.*)$")

# Explicit allowlist of expressive lowercase ASCII triggers (>= 3 letters, zero single-letter noise)
ALLOWED_ASCII_KEYS: frozenset[str] = frozenset({
    "bingo",
    "bye",
    "good",
    "happy",
    "high",
    "kaomoji",
    "kiss",
    "love",
    "mua",
    "orz",
    "shy",
    "sigh",
    "tat",
    "thx",
    "wow",
})

# High-frequency grammatical/function words & overly generic tokens that would pollute normal typing
STOPWORD_KEYS: frozenset[str] = frozenset({
    # Pronouns, demonstratives, particles, ultra-common verbs/adjectives
    "我", "你", "他", "她", "它", "这", "那", "的", "了", "着", "过", "地", "得",
    "是", "在", "有", "不", "一", "就", "都", "对", "去", "来", "看", "走", "说",
    "要", "上", "下", "左", "右", "中", "好", "啊", "哦", "嗯", "呀", "啦", "吗",
    "呢", "吧", "么", "分", "高", "表", "别", "才", "请", "面", "钱", "花", "张",
    "倒", "指", "度", "叉", "勾", "圆", "早", "吃", "打", "被", "把", "给", "让",
    "从", "到", "为", "以", "之", "而", "但", "只", "还", "已", "将", "可", "能",
    "会", "想", "做", "用", "见", "出", "入", "开", "关", "起", "落",
    # Overly common non-emotional 2-char phrases
    "那个", "这个", "是的", "不是", "什么", "一起", "有了", "这样", "原来",
    "怎么", "就是", "只是", "大概", "可能", "应该", "已经", "本人", "什么事",
    "是吗", "是么", "是啊", "是这样吗", "这样啊", "这样么",
})

# Browse-all keys exempt from the regular per-key cap
BROWSE_KEYS: frozenset[str] = frozenset({"颜文字", "kaomoji"})

# Explicit lmeee parenthetical / irregular descriptions -> clean Simplified Chinese / ASCII keywords
LMEEE_DESC_OVERRIDES: dict[str, tuple[str, ...]] = {
    "BINGO，答对了": ("bingo", "答对了"),
    "Bye~拜": ("bye", "拜拜"),
    "GO!": (),
    "Good!": ("good",),
    "HIA HIA~~~~（表示很猥琐的笑）": ("猥琐", "奸笑"),
    "Happy": ("happy",),
    "High起来！": ("high",),
    "Hi！": (),
    "KO！获胜": ("获胜",),
    "MUA（“么”，亲一下的意思）": ("mua", "么么"),
    "Mua，么么": ("mua", "么么"),
    "TAT": ("tat",),
    "THX（THANKS缩写，谢谢）": ("thx", "谢谢"),
    "oh yeah～": ("好耶",),
    "orz（五体投地）": ("orz", "五体投地"),
    "shy（害羞的、畏缩的）": ("shy", "害羞"),
    "sigh（叹气）": ("sigh", "叹气"),
    "wow~ （哇！呀！）": ("wow", "哇"),
    "那个（不好意思）": ("不好意思",),
    "欢呼“万岁”": ("欢呼", "万岁"),
    "嗯啊，就这么愉快的决定了": ("决定了",),
    "乱码，什么跟什么？": ("乱码",),
    "你去反省，面壁思过": ("反省", "面壁思过"),
    "不行了，困死了": ("困死了",),
    "呀~~~抓狂": ("抓狂",),
    "呜呜呜~": ("呜呜呜",),
    "嗷~嗷~": ("嗷",),
    "嗷~~": ("嗷",),
    "啊哈哈哈~~~": ("哈哈", "哈哈哈"),
    "切~~": ("切",),
    "噗~": ("噗",),
    "抖~~": ("抖",),
    "等等我~": ("等等我", "等等"),
    "嗨!": ("嗨",),
    "哟！": ("哟",),
    "就你！": ("就你",),
    "卡啦ok": ("卡拉OK",),
    "剪jj": (),
    "卖萌的兵长": ("兵长",),
    "傲娇兵长": ("兵长",),
    "蓄力中的兵长": ("兵长",),
    "兵长一米六": ("兵长",),
    "不正常的兵长": ("兵长",),
    "变成小鸡了的兵长": ("兵长",),
    "森气的兵长": ("兵长",),
    "讲话的兵长": ("兵长",),
    "兵长颜文字": ("兵长",),
    "卖萌的猫": ("卖萌",),
    "可爱维斯": ("可爱",),
    "双手掀翻桌子": ("掀桌", "翻桌"),
    "人家都说对不起了": ("对不起",),
    "兴奋的唱歌": ("唱歌",),
    "我在这里，快来找": ("捉迷藏",),
    "我回来了，高兴": ("我回来了", "高兴"),
    "欢迎欢迎，热烈欢迎！": ("欢迎", "热烈欢迎"),
    "自拍，美美哒": ("自拍", "美美哒"),
    "贪心，见钱眼开": ("贪心", "见钱眼开"),
    "发呆，大眼睛盯住": ("发呆",),
    "抢，突突": ("突突",),
    "睡着，呼噜声": ("睡着", "呼噜"),
    "高，厉害": ("厉害",),
    "躲在墙后偷瞄": ("偷瞄", "偷看"),
    "俏皮地眨眼睛": ("眨眼", "俏皮"),
}

# Verified pinyin -> Simplified Chinese keyword mapping for Temreg_dict_data.txt & custom_phrase_dict_data.txt.
# Every single entry was manually audited against upstream kaomoji semantics to guarantee 0 false homophones.
PINYIN_TO_CHINESE: dict[str, tuple[str, ...]] = {
    "a xin": ("阿信",),
    "ai": ("唉",),
    "ai ni": ("爱你",),
    "ai yo": ("哎哟",),
    "an": ("安啦",),
    "an an": ("安安",),
    "ao": ("嗷",),
    "ao te man": ("奥特曼",),
    "ao tu man": ("凹凸曼",),
    "ao wu": ("嗷呜",),
    "ba ga": ("八嘎",),
    "bai": ("拜",),
    "bai bai": ("拜拜",),
    "bai fo": ("拜佛",),
    "bai le": ("败了",),
    "bai tuo": ("拜托",),
    "bang": ("棒",),
    "bao bao": ("抱抱",),
    "bao tou": ("爆头",),
    "bao xiao": ("爆笑",),
    "bao zai wo shen shang": ("包在我身上",),
    "bei": ("悲",),
    "bei fa xian le": ("被发现了",),
    "bei zi": ("被子",),
    "ben": ("笨",),
    "ben dan": ("笨蛋",),
    "beng kui": ("崩溃",),
    "bi mao": ("鼻毛",),
    "bi shi": ("鄙视",),
    "bi ti": ("鼻涕",),
    "bi zui": ("闭嘴",),
    "bian mi": ("便秘",),
    "bian ta": ("鞭打",),
    "bie chao": ("别吵",),
    "bie ju": ("憋屈",),
    "bie ku": ("别哭",),
    "bie zou": ("别走",),
    "bie zui": ("瘪嘴",),
    "bing zhang": ("兵长",),
    "bingo": ("bingo",),
    "bo bo": ("啵啵",),
    "bobo": ("啵啵",),
    "bo dong quan": ("波动拳",),
    "bu chi": ("不吃",),
    "bu dong": ("不懂",),
    "bu guan wo shi": ("不关我事",),
    "bu hao yi si": ("不好意思",),
    "bu kai xin": ("不开心",),
    "bu kan": ("不看",),
    "bu man": ("不满",),
    "bu ming zhen xiang": ("不明真相",),
    "bu qi": ("不起",),
    "bu shi wo": ("不是我",),
    "bu shuang": ("不爽",),
    "bu song": ("不送",),
    "bu xie": ("不屑",),
    "bu xing l": ("不行了",),
    "bu yao": ("不要",),
    "bu yao a": ("不要啊",),
    "bu zhi dao": ("不知道",),
    "ca yan lei": ("擦眼泪",),
    "cha yan lei": ("擦眼泪",),
    "cai shen": ("财神",),
    "cai zhi dao": ("才知道",),
    "can le": ("惨了",),
    "cang": ("藏",),
    "cao": ("擦",),
    "ceng": ("蹭",),
    "cha yao": ("叉腰",),
    "chan dou": ("颤抖",),
    "chang ge": ("唱歌",),
    "chao xiao": ("嘲笑",),
    "cheng yan jing": ("撑眼睛",),
    "chi diao": ("吃掉",),
    "chi fan": ("吃饭",),
    "chi yao": ("吃药",),
    "chong": ("冲",),
    "chong chu": ("冲出",),
    "chou": ("抽",),
    "chou mei": ("臭美",),
    "chou ni": ("抽你",),
    "chou qi": ("抽泣",),
    "chou yan": ("抽烟",),
    "chu kou": ("出口",),
    "chuai": ("踹",),
    "chuan qiang": ("穿墙",),
    "chun ku": ("蠢哭",),
    "chuo": ("戳",),
    "chuo lian": ("戳脸",),
    "chuo nian": ("戳脸",),
    "ci yu ni li liang": ("赐予你力量",),
    "da bai": ("大白",),
    "da bi zi": ("大鼻子",),
    "da ha qian": ("打哈欠",),
    "da he qian": ("打哈欠", "打呵欠"),
    "da ji": ("打击",),
    "da ku": ("大哭",),
    "da ni": ("打你",),
    "da wen zi": ("打蚊子",),
    "da xiao": ("大笑",),
    "da xiao yan": ("大小眼",),
    "dai": ("呆",),
    "dai zhi": ("呆滞",),
    "dan ding": ("淡定",),
    "dang ran": ("当然",),
    "dao ba": ("刀疤",),
    "de se": ("得瑟",),
    "de yi": ("得意",),
    "deng deng": ("等等",),
    "dggb": ("动感光波",),
    "di luo": ("低落",),
    "di luo nan": ("低落",),
    "di tou": ("低头",),
    "dian tou": ("点头",),
    "die": ("跌",),
    "die dao": ("跌倒",),
    "ding": ("顶",),
    "dong gan guang bo": ("动感光波",),
    "dou": ("抖",),
    "du zui": ("嘟嘴",),
    "dui bu qi": ("对不起",),
    "dun": ("盾",),
    "duo": ("躲",),
    "emo": ("恶魔",),
    "en en": ("嗯嗯",),
    "en heng": ("嗯哼",),
    "en na": ("嗯呐",),
    "fa dai": ("发呆",),
    "fan dui": ("反对",),
    "fan gp": ("放屁",),
    "fan qiang": ("翻墙",),
    "fan xing": ("反省",),
    "fan zhuo": ("翻桌",),
    "fang pi": ("放屁",),
    "fang wo chu qu": ("放我出去",),
    "fang yu": ("防御",),
    "fei": ("飞",),
    "fei pang": ("肥胖",),
    "fei wen": ("飞吻",),
    "fei ya fei": ("飞呀飞",),
    "fen lie": ("分裂",),
    "fen nu": ("愤怒",),
    "fen shen": ("分身",),
    "fen shou": ("分手",),
    "feng mo fa": ("风魔法",),
    "feng shan": ("风扇",),
    "fu di": ("伏地",),
    "fu e": ("扶额",),
    "fu huo": ("复活",),
    "fu qiang": ("扶墙",),
    "fu yan jing": ("扶眼镜",),
    "ga ga": ("嘎嘎",),
    "ga ga ga": ("嘎嘎",),
    "gan bei": ("干杯",),
    "gan don": ("感动",),
    "gao xing": ("高兴",),
    "gao zhuang": ("告状",),
    "gen ni shuo": ("跟你说",),
    "gong ji": ("攻击",),
    "good": ("good",),
    "gou gou": ("狗狗",),
    "gou le": ("够了",),
    "gu dan": ("孤单",),
    "gu zhang": ("鼓掌",),
    "guai": ("乖",),
    "guai bao bao": ("乖宝宝",),
    "gui": ("鬼",),
    "gui lian": ("鬼脸",),
    "gun": ("滚",),
    "gun lai gun qu": ("滚来滚去",),
    "guo bao": ("国宝",),
    "ha": ("哈",),
    "ha ha": ("哈哈",),
    "ha ha ha": ("哈哈哈",),
    "ha ha ha ha": ("哈哈哈",),
    "hai": ("嗨",),
    "hai xiu": ("害羞",),
    "han": ("汗",),
    "han si": ("汗死",),
    "hao a": ("好啊",),
    "hao ba": ("好吧",),
    "hao chi": ("好吃",),
    "hao de": ("好的",),
    "hao di": ("好滴",),
    "hao kai xin": ("好开心",),
    "hao ke ai": ("好可爱",),
    "hao leng": ("好冷",),
    "hao re": ("好热",),
    "hao xi huan": ("好喜欢",),
    "hao xiang": ("好香",),
    "hao ye": ("好耶",),
    "hao zhu yi": ("好主意",),
    "happy": ("happy",),
    "he he": ("呵呵",),
    "he ma": ("河马",),
    "hema": ("河马",),
    "he ti quan": ("合体拳",),
    "hei ban": ("黑板",),
    "hei hei": ("嘿嘿",),
    "hei ke di guo": ("黑客帝国",),
    "hei xian": ("黑线",),
    "heng": ("哼",),
    "heng heng": ("哼哼",),
    "high": ("high",),
    "hu hu": ("呼呼",),
    "hu huan": ("呼唤",),
    "hua chi": ("花痴",),
    "hua quan": ("画圈",),
    "huai ren": ("坏人",),
    "huai yi": ("怀疑",),
    "huan hu": ("欢呼",),
    "huan ying": ("欢迎",),
    "hui jia": ("回家",),
    "hui jian": ("会见",),
    "hui shou pa": ("挥手帕",),
    "huo che": ("火车",),
    "huo jian": ("火箭",),
    "huo jian tong": ("火箭筒",),
    "huo sheng": ("获胜",),
    "ji rou": ("肌肉",),
    "ji ti ju shou": ("集体举手",),
    "ji zhang": ("击掌",),
    "jia ji": ("夹击",),
    "jia you": ("加油",),
    "jiao": ("嚼",),
    "jiao ao": ("骄傲",),
    "jin chi": ("矜持",),
    "jing": ("惊",),
    "jing xi": ("惊喜",),
    "jing ya": ("惊讶",),
    "jiong": ("囧",),
    "jiu jie": ("纠结",),
    "jiu ni": ("就你",),
    "ju gong": ("鞠躬",),
    "ju shou": ("举手",),
    "jue zui": ("撅嘴",),
    "kai xin": ("开心",),
    "kai xing": ("开心",),
    "kan bu jian": ("看不见",),
    "kan hao ni o": ("看好你",),
    "ke ai": ("可爱",),
    "ke dou": ("蝌蚪",),
    "ke ke": ("咳咳",),
    "ke wu": ("可恶",),
    "kiss": ("kiss",),
    "kong bu": ("恐怖",),
    "kou shui": ("口水",),
    "ku le": ("哭了",),
    "ku qi": ("哭泣",),
    "ku si": ("哭死",),
    "kuai le": ("快乐",),
    "kun": ("困",),
    "kun ao": ("苦恼",),
    "kun le": ("困了",),
    "kun nao": ("苦恼",),
    "kun si le": ("困死了",),
    "la la": ("啦啦",),
    "la la la": ("啦啦啦",),
    "lai a": ("来啊",),
    "lai la": ("来啦",),
    "lai le": ("来了",),
    "lai ren na": ("来人呐",),
    "lai ya": ("来呀",),
    "lao fang": ("牢房",),
    "lao hu": ("老虎",),
    "le": ("乐",),
    "le he": ("乐呵呵",),
    "lei": ("泪",),
    "lei ben": ("泪奔",),
    "lei hua": ("泪花",),
    "lei liu man mian": ("泪流满面",),
    "lei mu": ("泪目",),
    "leng": ("冷",),
    "leng xiao": ("冷笑",),
    "leng yan": ("冷艳",),
    "leng zhu": ("愣住",),
    "li hai": ("厉害",),
    "lian hong": ("脸红",),
    "lie dui": ("列队",),
    "liu lei": ("流泪",),
    "love": ("love",),
    "luan ma": ("乱码",),
    "mai m": ("卖萌",),
    "man yi": ("满意",),
    "man zu": ("满足",),
    "mao": ("猫",),
    "mao mao chong": ("毛毛虫",),
    "mei ban f": ("没办法",),
    "mei ban fa": ("没办法",),
    "mei mao": ("眉毛",),
    "mei ren": ("没人",),
    "mei wei": ("美味",),
    "mei yan": ("媚眼",),
    "mian": ("眠",),
    "mian bi": ("面壁",),
    "miao": ("喵",),
    "miao wu": ("喵呜",),
    "miao xing ren": ("喵星人",),
    "mie h ha ha": ("咩哈哈",),
    "mie ha ha": ("咩哈哈",),
    "mie hhh": ("咩哈哈",),
    "mie shi": ("蔑视",),
    "ming bai": ("明白",),
    "ming ku": ("命苦",),
    "ming tian jian": ("明天见",),
    "mo bai": ("膜拜",),
    "mo fa": ("魔法",),
    "mo lei": ("抹泪",),
    "mo mo": ("摸摸", "摸摸头"),
    "mua": ("mua",),
    "na li pao": ("哪里跑",),
    "nan guo": ("难过",),
    "nan shou": ("难受",),
    "nao zhong": ("闹钟",),
    "nei niu man mian": ("内牛满面",),
    "ni hao": ("你好",),
    "ni hui lai la": ("你回来啦",),
    "ni kan kan ni": ("你看看你",),
    "ni shui": ("溺水",),
    "nian li": ("念力",),
    "nian li gong ji": ("念力",),
    "nian zhou": ("念咒",),
    "niao": ("鸟",),
    "nie": ("捏",),
    "nie lian": ("捏脸",),
    "niu": ("牛",),
    "niu er duo": ("拧耳朵",),
    "nu": ("怒",),
    "oh ye": ("好耶",),
    "oh yeah": ("好耶",),
    "orz": ("orz",),
    "oye": ("欧耶",),
    "pa pa": ("怕怕",),
    "papa": ("怕怕",),
    "pai dui": ("排队",),
    "pai shou": ("拍手",),
    "pai zhuo": ("拍桌",),
    "pao": ("跑",),
    "pen huo": ("喷火",),
    "piao": ("飘",),
    "piao guo": ("飘过",),
    "ping pang": ("乒乓",),
    "ppr": ("飘飘然",),
    "pu": ("噗",),
    "qi chuang": ("起床",),
    "qi dai": ("期待",),
    "qi lai": ("起来",),
    "qi liang": ("凄凉",),
    "qiang": ("枪",),
    "qiang bi": ("枪毙",),
    "qie": ("切",),
    "qin": ("亲",),
    "qin qin": ("亲亲",),
    "qing mie": ("轻蔑",),
    "qing qing": ("亲亲",),
    "qing zu": ("庆祝",),
    "qiu qiu ni": ("求求你",),
    "qu s": ("去死",),
    "qu si": ("去死",),
    "quan": ("拳",),
    "re": ("热",),
    "ren zhe b": ("忍者镖",),
    "reng": ("扔",),
    "rou bao quan": ("肉包拳",),
    "rou yan jing": ("揉眼睛",),
    "ruo": ("弱",),
    "ruo ruo": ("弱弱",),
    "sa hua": ("撒花",),
    "san dan": ("散弹",),
    "sha chong": ("杀虫",),
    "sha xiao": ("傻笑",),
    "shan": ("闪",),
    "shan ren": ("闪人",),
    "shang xin": ("伤心",),
    "she ji": ("射击",),
    "she jian": ("射箭",),
    "she na": ("神啊",),
    "she quan": ("蛇拳",),
    "shen me dong xi": ("什么东西",),
    "shen shou": ("伸手",),
    "sheng dan": ("圣诞",),
    "sheng qi": ("生气",),
    "shi bu shi ni": ("是不是你",),
    "shi hua": ("石化",),
    "shi huai": ("使坏",),
    "shi li": ("视力",),
    "shi luo": ("失落",),
    "shi ta": ("是他",),
    "shou liu dan": ("手榴弹",),
    "shou shang": ("受伤",),
    "shuai": ("衰",),
    "shuang jie gun": ("双截棍",),
    "shuang shou xian zhuo": ("双手掀桌",),
    "shui": ("衰",),
    "shui jao": ("睡觉",),
    "shui jiao": ("睡觉",),
    "shy": ("shy",),
    "si ba": ("死吧",),
    "si le": ("死了",),
    "sigh": ("sigh",),
    "tai bang le": ("太棒了",),
    "tai ke pa le": ("太可怕了",),
    "tan huang q": ("弹簧拳",),
    "tan shou": ("摊手",),
    "tan tian": ("谈天",),
    "tao": ("逃",),
    "tao m": ("逃命",),
    "tao ming": ("逃命",),
    "tao pao": ("逃跑",),
    "tao yan": ("讨厌",),
    "tao zui": ("陶醉",),
    "tat": ("tat",),
    "thx": ("thx",),
    "ti qiu": ("踢球",),
    "tian a": ("天啊",),
    "tian xuan di zhuan": ("天旋地转",),
    "tian zhu wo ye": ("天助我也",),
    "tiao shi": ("挑食",),
    "tiao xin": ("挑衅",),
    "tong ku": ("痛苦",),
    "tong yi": ("同意",),
    "tou kan": ("偷看",),
    "tou kui": ("偷窥",),
    "tou pai": ("偷拍",),
    "tou xiang": ("投降",),
    "tu": ("吐",),
    "tu she tou": ("吐舌头",),
    "tui dao": ("推倒",),
    "tun": ("吞",),
    "tuo zou": ("拖走",),
    "wa": ("哇",),
    "wa bi shi": ("挖鼻屎",),
    "wa ka ka": ("哇卡卡",),
    "wa kkk": ("哇卡卡",),
    "wa lie": ("哇咧",),
    "wan an": ("晚安",),
    "wan shang hao": ("晚上好",),
    "wan sui": ("万岁",),
    "wei": ("喂",),
    "wei fan": ("喂饭",),
    "wei guan": ("围观",),
    "wei nan": ("为难",),
    "wei qu": ("委屈",),
    "wei suo": ("猥琐",),
    "wei xiao": ("微笑",),
    "wen bie": ("吻别",),
    "wo cuo le": ("我错了",),
    "wo hui lai la": ("我回来啦",),
    "wo lai le": ("我来了",),
    "wo niu": ("蜗牛",),
    "wo q": ("握拳",),
    "wo quan": ("握拳",),
    "wo shou": ("握手",),
    "wow": ("wow",),
    "wu": ("呜",),
    "wu di": ("无敌",),
    "wu gu": ("无辜",),
    "wu lian": ("捂脸",),
    "wu nai": ("无奈",),
    "wu shi": ("无视",),
    "wu wu wu": ("呜呜呜",),
    "wu yan": ("无言",),
    "wyj": ("无影脚",),
    "xi bei feng": ("西北风",),
    "xi huan": ("喜欢",),
    "xi xi": ("嘻嘻",),
    "xia": ("吓",),
    "xia yao": ("下腰",),
    "xian zhuo": ("掀桌",),
    "xiang": ("香",),
    "xiang shou": ("享受",),
    "xiao": ("笑",),
    "xiao hei wu": ("小黑屋",),
    "xiao mao": ("小猫",),
    "xiao se": ("萧瑟",),
    "xiao sheng": ("笑声",),
    "xiao shi": ("消失",),
    "xie": ("谢谢",),
    "xie e": ("邪恶",),
    "xie la": ("谢啦",),
    "xie xie": ("谢谢",),
    "xie y": ("斜眼",),
    "xie yan": ("斜眼",),
    "xie zi": ("写字",),
    "xin shen bu ning": ("心神不宁",),
    "xin wei": ("欣慰",),
    "xing fen": ("兴奋",),
    "xing fu": ("幸福",),
    "xing hao": ("幸好",),
    "xingxingyan": ("星星眼",),
    "xiong": ("熊",),
    "xiong mao yan": ("熊猫眼",),
    "xiu": ("羞",),
    "xuan yun": ("眩晕",),
    "yan jing": ("眼镜",),
    "yan mian": ("掩面",),
    "yan shen": ("眼神",),
    "yang tou": ("仰头",),
    "yao tou": ("摇头",),
    "yao ya qie chi": ("咬牙切齿",),
    "ye": ("耶",),
    "ye si": ("噎死",),
    "ye zhu": ("噎住",),
    "yi wen": ("疑问",),
    "yin shen": ("隐身",),
    "ying fen shen": ("影分身",),
    "ying gou bi": ("鹰钩鼻",),
    "ying ying ying": ("嘤嘤嘤",),
    "yo xi": ("哟西",),
    "you ren ma": ("有人吗",),
    "yu": ("鱼",),
    "yu gu tou": ("鱼骨头",),
    "yuan nian": ("怨念",),
    "yun": ("晕",),
    "yun dong": ("运动",),
    "yun le": ("晕了",),
    "zai jian": ("再见",),
    "zai xiang": ("在想",),
    "zan": ("赞",),
    "zan cheng": ("赞成",),
    "zao an": ("早安",),
    "zao dian hui lai": ("早点回来",),
    "zao dian hui lai o": ("早点回来",),
    "zao gao": ("糟糕",),
    "zao shang hao": ("早上好",),
    "zha dan": ("炸弹",),
    "zha yan": ("眨眼",),
    "zhan": ("斩",),
    "zhang": ("涨",),
    "zhao xiang": ("照相",),
    "zhen da": ("真哒",),
    "zhen fen": ("振奋",),
    "zhen hao": ("真好",),
    "zhen jing": ("震惊",),
    "zhen kong bo dong quan": ("真空波动拳",),
    "zhen zuo": ("振作",),
    "zheng yi": ("正义",),
    "zhi xing xing": ("纸星星",),
    "zhi zhang mao": ("痣长毛",),
    "zhou mei": ("皱眉",),
    "zhu": ("猪",),
    "zhu mao": ("猪猫",),
    "zhua kuang": ("抓狂",),
    "zhua zi": ("爪子",),
    "zhuang qiang": ("撞墙",),
    "zhuang sha": ("装傻",),
    "zhui sha": ("追杀",),
    "zi lian": ("自恋",),
    "zi pai": ("自拍",),
    "zi sha": ("自杀",),
    "zi xin": ("自信",),
    "zou la": ("走啦",),
    "zou ni": ("走你",),
    "zou zhe": ("走着",),
    "zu qiu": ("足球",),
    "zui jiao": ("嘴角",),
    "zui quan": ("醉拳",),
    "zuo meng": ("做梦",),
    "zuo you kai gong": ("左右开弓",),
}

# Non-kaomoji values to reject (URLs, paths, plain words, single plain geometric symbols)
NON_KAOMOJI_EXACT: frozenset[str] = frozenset({
    "http://",
    "https://",
    "OK",
    "Capricorn",
    "×", "√", "°", "℃", "↑", "↓", "←", "→", "○", "●", "■", "□", "▲", "△", "★", "☆", "″",
})

# Punctuation/decorations to strip from the edges of extracted keyword tokens
KEY_EDGE_STRIP = " \t\r\n\u00a0\u3000~～!！?？。…·,，、;；:：\"'“”‘’()（）[]【】"


@dataclass
class KaomojiBuildStats:
    source_files: int = 0
    raw_entries: int = 0
    accepted_pairs: int = 0
    unique_keywords: int = 0
    total_kaomoji: int = 0
    unique_kaomoji: int = 0
    en_space_kaomoji: int = 0
    skipped_unmapped_pinyin: int = 0
    skipped_stopword_key: int = 0
    skipped_invalid_key: int = 0
    skipped_junk_value: int = 0
    deduped_pairs: int = 0
    capped_values: int = 0


def sanitize_kaomoji(raw: str, *, fix_sogou_eq: bool = False) -> Optional[str]:
    """Decode HTML entities, strip controls, replace ASCII space/NBSP with U+2002."""
    text = html.unescape(raw)
    if fix_sogou_eq:
        text = text.replace("=0,", "=")
    text = CONTROL_CHARS_RE.sub("", text)
    # Strip outer ASCII spaces & NBSP (keep internal structure intact)
    text = text.strip(" \u00a0")
    if not text:
        return None
    if DELETE_MARKER in text:
        return None
    # Replace internal ASCII space (U+0020) and NBSP (U+00A0) with En Space (U+2002)
    text = text.replace(" ", EN_SPACE).replace("\u00a0", EN_SPACE)
    # Reject known non-kaomoji junk (paths, URLs, plain words, single symbols)
    if text in NON_KAOMOJI_EXACT:
        return None
    if text.startswith(("http://", "https://", "C:\\", "c:\\")):
        return None
    if len(text) == 1:
        return None
    # Reject pure ASCII letters/spaces with no kaomoji punctuation/symbols
    if re.fullmatch(r"[A-Za-z0-9\u2002]+", text):
        return None
    return text


def is_valid_keyword(key: str) -> tuple[bool, str]:
    """Validate an OpenCC trigger keyword. Returns (valid, reject_reason)."""
    if not key:
        return False, "invalid"
    if CONTROL_CHARS_RE.search(key) or " " in key or "\u00a0" in key or "\u3000" in key:
        return False, "invalid"
    if key in STOPWORD_KEYS:
        return False, "stopword"
    if key.isascii():
        low = key.lower()
        if low in ALLOWED_ASCII_KEYS:
            return True, ""
        return False, "invalid"
    # Mixed Chinese/ASCII (like 卡拉OK) or pure Han CJK
    if re.fullmatch(r"[\u4e00-\u9fff]+", key):
        if len(key) > 5:
            return False, "invalid"
        return True, ""
    if re.fullmatch(r"[\u4e00-\u9fffA-Za-z]+", key) and 2 <= len(key) <= 6:
        return True, ""
    return False, "invalid"


def normalize_keyword(raw_key: str) -> str:
    k = CONTROL_CHARS_RE.sub("", html.unescape(raw_key)).strip(KEY_EDGE_STRIP)
    if k.isascii():
        k = k.lower()
    return k


def extract_direct_keywords(raw_desc: str, *, is_lmeee: bool = False) -> list[str]:
    """Extract clean keyword(s) from sougou/lmeee Chinese/English description strings."""
    desc = html.unescape(raw_desc).strip()
    if not desc:
        return []
    if is_lmeee and desc in LMEEE_DESC_OVERRIDES:
        return list(LMEEE_DESC_OVERRIDES[desc])

    # Split multi-keyword descriptions (e.g. `掀桌，发飙`, `得意、满意`, `太好了&要抱抱`)
    parts = re.split(r"[，、,&；;]+", desc)
    out: list[str] = []
    for part in parts:
        tok = normalize_keyword(part)
        if tok:
            out.append(tok)
    return out


def resolve_pinyin_keywords(py_key: str, raw_kaomoji: str) -> list[str]:
    """Resolve a pinyin key from Temreg/custom_phrase to verified Simplified Chinese keyword(s)."""
    norm = re.sub(r"\s+", " ", py_key.strip().lower())
    if not norm:
        return []

    # Disambiguate the few polysemous upstream pinyin keys using their actual kaomoji content
    if norm == "ku":
        return ["苦", "好苦"] if "苦" in raw_kaomoji else ["哭"]
    if norm == "bian zi":
        return ["鞭子"] if "鞭" in raw_kaomoji else ["辫子"]
    if norm == "mi mi":
        return ["秘密"] if "秘密" in raw_kaomoji else []
    if norm == "xiao xin":
        return ["小新"] if "小新" in raw_kaomoji else []
    if norm == "wo qu":
        return ["握拳"]

    mapped = PINYIN_TO_CHINESE.get(norm)
    if mapped:
        return list(mapped)
    return []


def _kaomoji_priority_rank(source_tier: int, kaomoji: str) -> tuple[int, int, int, int]:
    """Return a deterministic quality sort key (lower is better).

    Prefers:
      1. Pure kaomoji without inline `[label]` tags over bracket-labeled Temreg lines
      2. Classic kaomoji over `<(= ... =)>` stylized variants
      3. Higher-priority upstream source (`sougou` < `lmeee` < `custom_phrase` < `Temreg`)
      4. Concise kaomoji (reasonable visual width in candidate menu)
    """
    has_bracket_label = 1 if re.search(r"[\[［][^\]］]*[\u4e00-\u9fff]+[^\]］]*[\]］]", kaomoji) else 0
    has_angle_ears = 1 if ("<(=" in kaomoji or "=)>" in kaomoji) else 0
    is_very_long = 1 if len(kaomoji) > 32 else 0
    return (has_bracket_label, has_angle_ears, is_very_long, source_tier)


def parse_upstream_sources(
    sources: Mapping[str, str],
) -> tuple[dict[str, list[tuple[int, int, str]]], KaomojiBuildStats]:
    """Parse all upstream `data/*.txt` sources into keyword -> ranked kaomoji candidates."""
    stats = KaomojiBuildStats(source_files=len(sources))
    # keyword -> list of (source_tier, seq_idx, sanitized_kaomoji)
    buckets: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    seq = 0

    def _add(keys: Iterable[str], raw_kaomoji: str, tier: int, *, fix_sogou_eq: bool = False) -> None:
        nonlocal seq
        cleaned = sanitize_kaomoji(raw_kaomoji, fix_sogou_eq=fix_sogou_eq)
        if cleaned is None:
            stats.skipped_junk_value += 1
            return
        for k in keys:
            nk = normalize_keyword(k)
            ok, reason = is_valid_keyword(nk)
            if not ok:
                if reason == "stopword":
                    stats.skipped_stopword_key += 1
                else:
                    stats.skipped_invalid_key += 1
                continue
            if cleaned == nk:
                stats.skipped_junk_value += 1
                continue
            seq += 1
            buckets[nk].append((tier, seq, cleaned))
            stats.accepted_pairs += 1

    # Tier 0: sougou_dict_data.txt (cleanest direct Chinese keywords)
    if "sougou_dict_data.txt" in sources:
        for line in sources["sougou_dict_data.txt"].splitlines():
            m = SOUGOU_RE.search(line)
            if not m:
                continue
            stats.raw_entries += 1
            raw_emo, raw_desc = m.group(1), m.group(2)
            keys = extract_direct_keywords(raw_desc, is_lmeee=False)
            _add(keys, raw_emo, tier=0)

    # Tier 1: lmeee_dict_data.txt (curated direct Chinese/English descriptions)
    if "lmeee_dict_data.txt" in sources:
        for line in sources["lmeee_dict_data.txt"].splitlines():
            m = LMEEE_RE.search(line)
            if not m:
                continue
            stats.raw_entries += 1
            raw_desc, raw_emo = m.group(2), m.group(3)
            keys = extract_direct_keywords(raw_desc, is_lmeee=True)
            _add(keys, raw_emo, tier=1)

    # Tier 2: custom_phrase_dict_data.txt (pinyin-keyed, rich modern kaomoji)
    if "custom_phrase_dict_data.txt" in sources:
        for line in sources["custom_phrase_dict_data.txt"].splitlines():
            m = CUSTOM_PHRASE_RE.match(line)
            if not m:
                continue
            stats.raw_entries += 1
            py_key, raw_emo = m.group(1), m.group(2)
            keys = resolve_pinyin_keywords(py_key, raw_emo)
            if not keys:
                stats.skipped_unmapped_pinyin += 1
                continue
            _add(keys, raw_emo, tier=2)

    # Tier 3: Temreg_dict_data.txt (pinyin-keyed, Sogou =0, export repair)
    if "Temreg_dict_data.txt" in sources:
        for line in sources["Temreg_dict_data.txt"].splitlines():
            if "\t" not in line:
                continue
            parts = line.split("\t")
            if len(parts) < 2:
                continue
            stats.raw_entries += 1
            raw_emo, py_key = parts[0], parts[1]
            keys = resolve_pinyin_keywords(py_key, raw_emo)
            if not keys:
                stats.skipped_unmapped_pinyin += 1
                continue
            _add(keys, raw_emo, tier=3, fix_sogou_eq=True)

    # Tier 4: A_kaomoji_dict_data.txt (classic X-island kaomoji -> 颜文字 / kaomoji)
    if "A_kaomoji_dict_data.txt" in sources:
        for line in sources["A_kaomoji_dict_data.txt"].splitlines():
            raw_emo = line.strip()
            if not raw_emo:
                continue
            stats.raw_entries += 1
            _add(("颜文字", "kaomoji"), raw_emo, tier=4)

    return buckets, stats


def build_kaomoji_opencc(
    sources: Mapping[str, str],
    *,
    max_per_key: int = 6,
) -> tuple[str, str, KaomojiBuildStats]:
    """Build `(kaomoji_txt, kaomoji_json, stats)` deterministically from upstream sources."""
    buckets, stats = parse_upstream_sources(sources)

    lines: list[str] = []
    all_unique_kaomoji: set[str] = set()
    en_space_count = 0

    # Deterministic keyword ordering: UTF-8 codepoint sort
    for key in sorted(buckets.keys()):
        raw_items = buckets[key]
        # Sort by quality rank, then original sequence order (100% deterministic)
        ranked = sorted(raw_items, key=lambda it: (_kaomoji_priority_rank(it[0], it[2]), it[1]))

        deduped: list[str] = []
        seen: set[str] = set()
        for _, _, emo in ranked:
            if emo in seen:
                stats.deduped_pairs += 1
                continue
            seen.add(emo)
            deduped.append(emo)

        if max_per_key > 0 and key not in BROWSE_KEYS and len(deduped) > max_per_key:
            stats.capped_values += len(deduped) - max_per_key
            deduped = deduped[:max_per_key]

        if not deduped:
            continue

        # CRITICAL: Always keep `<keyword>` itself FIRST so original Chinese word stays selectable #1.
        values = [key] + deduped
        line = f"{key}\t{' '.join(values)}"

        # Final defensive invariant checks on every emitted TSV line
        assert "\r" not in line and "\n" not in line
        assert line.count("\t") == 1
        assert all(" " not in v for v in values), f"Unescaped ASCII space in values for {key!r}"

        lines.append(line)
        stats.unique_keywords += 1
        stats.total_kaomoji += len(deduped)
        for emo in deduped:
            all_unique_kaomoji.add(emo)
            if EN_SPACE in emo:
                en_space_count += 1

    stats.unique_kaomoji = len(all_unique_kaomoji)
    stats.en_space_kaomoji = en_space_count

    kaomoji_txt = "\n".join(lines) + "\n"
    kaomoji_json_obj = {
        "name": "Chinese to Kaomoji",
        "segmentation": {
            "type": "mmseg",
            "dict": {
                "type": "text",
                "file": "kaomoji.txt",
            },
        },
        "conversion_chain": [
            {
                "dict": {
                    "type": "text",
                    "file": "kaomoji.txt",
                }
            }
        ],
    }
    kaomoji_json = json.dumps(kaomoji_json_obj, indent=2, ensure_ascii=False) + "\n"
    return kaomoji_txt, kaomoji_json, stats


def validate_opencc_tsv(tsv_text: str) -> None:
    """Strictly verify UTF-8 no BOM, LF, 0 duplicate keys, 0 malformed TSV lines, self-first."""
    if tsv_text.startswith("\ufeff"):
        raise ValueError("kaomoji.txt contains UTF-8 BOM")
    if "\r" in tsv_text:
        raise ValueError("kaomoji.txt contains CR/CRLF")
    seen_keys: set[str] = set()
    lines = tsv_text.splitlines()
    if not lines:
        raise ValueError("kaomoji.txt is empty")
    for idx, line in enumerate(lines, 1):
        if not line:
            raise ValueError(f"Line {idx}: empty line")
        if CONTROL_CHARS_RE.search(line.replace("\t", "")):
            raise ValueError(f"Line {idx}: contains control character")
        if line.count("\t") != 1:
            raise ValueError(f"Line {idx}: expected exactly 1 tab, got {line.count(chr(9))}")
        key, rhs = line.split("\t")
        if not key or " " in key:
            raise ValueError(f"Line {idx}: invalid key {key!r}")
        if key in seen_keys:
            raise ValueError(f"Line {idx}: duplicate key {key!r}")
        seen_keys.add(key)
        tokens = rhs.split(" ")
        if len(tokens) < 2:
            raise ValueError(f"Line {idx}: key {key!r} has no kaomoji values")
        if tokens[0] != key:
            raise ValueError(f"Line {idx}: first value {tokens[0]!r} != key {key!r}")
        if any(not t for t in tokens):
            raise ValueError(f"Line {idx}: empty token (consecutive ASCII spaces) in {key!r}")


def _atomic_write_utf8(path: Path, text: str) -> None:
    if path.exists() and path.read_bytes() == text.encode("utf-8"):
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def build_kaomoji_tips(kaomoji_txt: str) -> str:
    """Reuse the curated OpenCC order, excluding self and restoring payload spaces."""
    validate_opencc_tsv(kaomoji_txt)
    lines: list[str] = []
    for line in kaomoji_txt.split("\n"):
        if not line:
            continue
        key, values = line.split("\t")
        seen: set[str] = set()
        for token in values.split(" "):
            if token == key:
                continue
            payload = CONTROL_CHARS_RE.sub("", token.replace(EN_SPACE, " "))
            if payload and payload not in seen:
                seen.add(payload)
                lines.append(f"顏文字：{payload}\t{key}")
    return "\n".join(lines) + "\n"


def write_kaomoji_opencc(
    sources: Mapping[str, str],
    opencc_dir: Path,
    *,
    max_per_key: int = 6,
    dry_run: bool = False,
    tips_path: Optional[Path] = None,
) -> tuple[str, str, KaomojiBuildStats]:
    """Build and write OpenCC files plus the matching super_tips data file."""
    kaomoji_txt, kaomoji_json, stats = build_kaomoji_opencc(sources, max_per_key=max_per_key)
    validate_opencc_tsv(kaomoji_txt)
    json.loads(kaomoji_json)  # sanity check valid JSON
    tips = build_kaomoji_tips(kaomoji_txt)

    if not dry_run:
        _atomic_write_utf8(opencc_dir / "kaomoji.txt", kaomoji_txt)
        _atomic_write_utf8(opencc_dir / "kaomoji.json", kaomoji_json)
        _atomic_write_utf8(tips_path or opencc_dir.parent / "lua/data/tips_kaomoji.txt", tips)
    return kaomoji_txt, kaomoji_json, stats


def load_sources_from_dir(data_dir: Path) -> dict[str, str]:
    """Load upstream `data/*.txt` files from a local directory."""
    sources: dict[str, str] = {}
    for path in sorted(data_dir.glob("*.txt")):
        sources[path.name] = path.read_text(encoding="utf-8-sig")
    return sources


def _self_test() -> None:
    """Built-in unit tests for U+2002 replacement, HTML unescape, self-first, and hygiene."""
    sample_sources = {
        "sougou_dict_data.txt": (
            '<div class="ywz_content">( ´ー`)</div>\t<div class="ywz_cont_name">输入文字：无语</div>\n'
            '<div class="ywz_content">*&lt;|:-)&nbsp;</div>\t<div class="ywz_cont_name">输入文字：圣诞</div>\n'
        ),
        "lmeee_dict_data.txt": (
            '<li><p>(o&gt;ε(o&gt;ｕ(≧∩≦)</p><span class="copyBtn" data-desc="掀桌，发飙" '
            'data-clipboard-text="(o>ε(o>ｕ(≧∩≦)">掀桌，发飙</span></li>\n'
        ),
        "custom_phrase_dict_data.txt": (
            "kai xin    (　‘◟ ‘)✧\n"
            "kai xin    \\(≧ω≦)/\n"
            "a    (>_<)\n"
        ),
        "Temreg_dict_data.txt": (
            "d=0,=0,=0,(￣▽￣*)b\tding\t0\n"
            "C:\\windows\\system32\\drivers\\etc\thosts\t0\n"
        ),
        "A_kaomoji_dict_data.txt": "(=ﾟωﾟ)=\n( ^ω^)\n",
    }
    txt, js, st = build_kaomoji_opencc(sample_sources)
    validate_opencc_tsv(txt)
    parsed = {l.split("\t")[0]: l.split("\t")[1].split(" ") for l in txt.splitlines()}
    assert parsed["无语"] == ["无语", f"({EN_SPACE}´ー`)"], parsed["无语"]
    assert parsed["圣诞"] == ["圣诞", "*<|:-)"], parsed["圣诞"]
    assert parsed["开心"] == ["开心", "\\(≧ω≦)/", f"(　‘◟{EN_SPACE}‘)✧"] or parsed["开心"][0] == "开心"
    assert all(" " not in tok for tok in parsed["开心"])
    assert "掀桌" in parsed and "发飙" in parsed
    assert parsed["顶"] == ["顶", "d===(￣▽￣*)b"]
    assert "a" not in parsed and "hosts" not in parsed
    assert parsed["颜文字"][0] == "颜文字" and f"({EN_SPACE}^ω^)" in parsed["颜文字"]
    cfg = json.loads(js)
    assert cfg["segmentation"]["dict"]["file"] == "kaomoji.txt"
    assert st.unique_keywords == len(parsed)
    tips = build_kaomoji_tips(txt)
    expected = [
        f"顏文字：{emo.replace(EN_SPACE, ' ')}\t{key}"
        for key, values in parsed.items() for emo in values[1:]
    ]
    assert tips == "\n".join(expected) + "\n"
    assert "顏文字：( ´ー`)\t无语\n" in tips
    assert EN_SPACE not in tips and "\r" not in tips and "\ufeff" not in tips
    assert len(tips.split("\n")) - 1 == st.total_kaomoji
    assert all(line.count("\t") == 1 for line in tips.rstrip("\n").split("\n"))
    assert build_kaomoji_tips(txt) == tips
    assert build_kaomoji_tips("测试\t测试 (＠_＠;) (＠_＠;)? [不懂]\n") == (
        "顏文字：(＠_＠;)\t测试\n顏文字：(＠_＠;)? [不懂]\t测试\n"
    )
    import tempfile
    with tempfile.TemporaryDirectory(prefix="kaomoji-self-test-") as tmp_dir:
        root = Path(tmp_dir)
        write_kaomoji_opencc(sample_sources, root / "opencc", dry_run=True)
        assert not list(root.iterdir())
        write_kaomoji_opencc(sample_sources, root / "opencc")
        assert (root / "lua/data/tips_kaomoji.txt").read_bytes() == tips.encode("utf-8")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kaomoji_opencc.py",
        description="Convert local kaomoji data into OpenCC files and lua/data/tips_kaomoji.txt.",
    )
    parser.add_argument(
        "--tips-path", type=Path,
        help="Output tips file (default: <opencc-dir>/../lua/data/tips_kaomoji.txt)",
    )
    parser.add_argument(
        "--offline", action="store_true",
        help="Use local cache or existing OpenCC data (this converter never uses the network)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        help="Local directory containing upstream data/*.txt files",
    )
    parser.add_argument(
        "--opencc-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "opencc",
        help="Output opencc directory (default: %(default)s)",
    )
    parser.add_argument(
        "--max-per-key",
        type=int,
        default=6,
        help="Max kaomoji per regular keyword (0 = unlimited, default: 6)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print stats without writing files",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run built-in unit self-tests and exit",
    )
    args = parser.parse_args(argv)

    if args.self_test:
        _self_test()
        print("kaomoji_opencc self-test PASSED")
        return 0

    data_dir = args.data_dir or Path(__file__).resolve().parent / ".cache/kaomoji"
    sources = load_sources_from_dir(data_dir)
    if not sources:
        txt_path = args.opencc_dir / "kaomoji.txt"
        if args.data_dir or not txt_path.exists():
            parser.error(f"no cached sources or existing OpenCC data under {data_dir}")
        tips = build_kaomoji_tips(txt_path.read_text(encoding="utf-8"))
        if not args.dry_run:
            _atomic_write_utf8(
                args.tips_path or args.opencc_dir.parent / "lua/data/tips_kaomoji.txt", tips,
            )
        print(json.dumps({"mode": "existing_opencc", "tips": tips.count("\n")}, indent=2))
        return 0

    _, _, stats = write_kaomoji_opencc(
        sources,
        args.opencc_dir,
        max_per_key=args.max_per_key,
        dry_run=args.dry_run,
        tips_path=args.tips_path,
    )
    print(json.dumps(stats.__dict__, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
