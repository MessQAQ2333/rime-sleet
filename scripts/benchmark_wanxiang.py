#!/usr/bin/env python3
"""Rigorous Wanxiang grammar model benchmark & tuning harness for rime_sleet.

Evaluates `grammar:` and `translator:` parameters (for `wanxiang-lts-zh-hans.gram`)
using `librime.so.1` C API (`rime_get_api`) inside an isolated `/tmp` staging
directory that is always cleaned up automatically and never mutates live userdb,
`build/`, `opencc/`, or `user.yaml`.

Supports:
  - 110-sentence balanced evaluation corpus across 6 categories:
      1. daily      (28) - Daily conversational long sentences
      2. prose      (18) - News, tech, economics & academic prose
      3. homophone  (20) - Tricky homophones & context-dependent disambiguation
      4. literary   (12) - Classical poetry, idioms & literary expressions
      5. domain_acg (20) - Touhou / Minecraft / Pokémon / Moegirl / zhwiki mixed
      6. short_rare (12) - Short 2-4 char & out-of-gram / anti-hijack phrases
  - 15-pair sequential context corpus (10 continuation + 5 unrelated topic)
    for testing `translator/contextual_suggestions: false` vs `true`.
  - Non-regression translator checks for `translator/initial_quality`
    (`custom_phrase`, `date_translator`, `lunar`, `super_calculator`, `user_dict_set`).
  - Multi-schema evaluation across:
      * rime_sleet (full pinyin)
      * rime_sleet_flypy (Xiaohe double pinyin)
      * rime_sleet_dv_toned_ordered (Dvorak toned ordered double pinyin)
  - Both Simplified (`s=1, s2t=0`) and Traditional (`s2t=1`, SMTGTCL) modes.
"""

from __future__ import annotations

import argparse
import atexit
import ctypes
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import yaml

# ============================================================================
# Paths & Constants
# ============================================================================

DEFAULT_RIME_DIR = Path(__file__).resolve().parent.parent
DEFAULT_SHARED_DIR = Path("/usr/share/rime-data")

SUPPORTED_SCHEMAS = (
    "rime_sleet",
    "rime_sleet_flypy",
    "rime_sleet_dv_toned_ordered",
)

CATEGORIES = (
    "daily",
    "prose",
    "homophone",
    "literary",
    "domain_acg",
    "short_rare",
)

# Original pre-tuning baseline from rime_sleet.common.yaml
BASELINE_PARAMS: Dict[str, Any] = {
    "grammar": {
        "language": "wanxiang-lts-zh-hans",
        "collocation_max_length": 8,
        "collocation_min_length": 3,
        "collocation_penalty": -10,
        "non_collocation_penalty": -20,
        "weak_collocation_penalty": -35,
        "rear_penalty": -12,
    },
    "translator": {
        "contextual_suggestions": False,
        "max_homophones": 7,
        "max_homographs": 7,
        "initial_quality": 1.2,
    },
}

# Named candidate presets for structured comparison
PRESETS: Dict[str, Dict[str, Any]] = {
    "baseline": BASELINE_PARAMS,
    "tuned": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 6,
            "collocation_min_length": 3,
            "collocation_penalty": -18,
            "non_collocation_penalty": -10,
            "weak_collocation_penalty": -30,
            "rear_penalty": -15,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 5,
            "max_homographs": 5,
            "initial_quality": 1.2,
        },
    },
    "octagram-default": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 5,
            "collocation_min_length": 2,
            "collocation_penalty": -12,
            "non_collocation_penalty": -12,
            "weak_collocation_penalty": -24,
            "rear_penalty": -18,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-v1": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 5,
            "collocation_min_length": 2,
            "collocation_penalty": -12,
            "non_collocation_penalty": -12,
            "weak_collocation_penalty": -24,
            "rear_penalty": -18,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 5,
            "max_homographs": 5,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-lmdg-soft": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 6,
            "collocation_min_length": 2,
            "collocation_penalty": -10,
            "non_collocation_penalty": -10,
            "weak_collocation_penalty": -24,
            "rear_penalty": -15,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-lmdg-balanced": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 6,
            "collocation_min_length": 2,
            "collocation_penalty": -12,
            "non_collocation_penalty": -12,
            "weak_collocation_penalty": -24,
            "rear_penalty": -15,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-lmdg-strong": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 8,
            "collocation_min_length": 2,
            "collocation_penalty": -12,
            "non_collocation_penalty": -14,
            "weak_collocation_penalty": -35,
            "rear_penalty": -18,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-min3-mild": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 6,
            "collocation_min_length": 3,
            "collocation_penalty": -10,
            "non_collocation_penalty": -12,
            "weak_collocation_penalty": -24,
            "rear_penalty": -15,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-min2-non6": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 6,
            "collocation_min_length": 2,
            "collocation_penalty": -10,
            "non_collocation_penalty": -6,
            "weak_collocation_penalty": -24,
            "rear_penalty": -15,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-min2-non10-w35": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 8,
            "collocation_min_length": 2,
            "collocation_penalty": -10,
            "non_collocation_penalty": -10,
            "weak_collocation_penalty": -35,
            "rear_penalty": -12,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-min2-non14-w50": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 8,
            "collocation_min_length": 2,
            "collocation_penalty": -12,
            "non_collocation_penalty": -14,
            "weak_collocation_penalty": -50,
            "rear_penalty": -18,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
    "wanxiang-min2-non16-w100": {
        "grammar": {
            "language": "wanxiang-lts-zh-hans",
            "collocation_max_length": 8,
            "collocation_min_length": 2,
            "collocation_penalty": -12,
            "non_collocation_penalty": -16,
            "weak_collocation_penalty": -100,
            "rear_penalty": -18,
        },
        "translator": {
            "contextual_suggestions": False,
            "max_homophones": 7,
            "max_homographs": 7,
            "initial_quality": 1.2,
        },
    },
}

# ============================================================================
# Evaluation Corpus (110 sentences across 6 categories)
# ============================================================================

@dataclass(frozen=True)
class EvalSentence:
    id: str
    category: str
    expected_hans: str
    pinyin_toned: str
    domain_terms: Tuple[str, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class ContextualPair:
    id: str
    kind: str  # "continuation" or "unrelated"
    prior_hans: str
    prior_pinyin: str
    target_hans: str
    target_pinyin: str
    focus_prefix: str = ""  # key opening char/word being disambiguated


# Exact toned pinyin verified against dicts/base.dict.yaml & dicts/8105.dict.yaml.
# Note: Use "'" in pinyin_toned ONLY where full-pinyin syllable boundary would be
# genuinely ambiguous for a human typer (e.g. xī'ān, fāng'àn).
CORPUS: Tuple[EvalSentence, ...] = (
    # ---- 1. Daily conversational long sentences (28) ----
    EvalSentence("daily_01", "daily",
        "今天天气真不错我们下午一起去公园散步吧",
        "jīn tiān tiān qì zhēn bú cuò wǒ men xià wǔ yì qǐ qù gōng yuán sàn bù ba"),
    EvalSentence("daily_02", "daily",
        "你下班之后顺便去超市买点牛奶和鸡蛋回来",
        "nǐ xià bān zhī hòu shùn biàn qù chāo shì mǎi diǎn niú nǎi hé jī dàn huí lái"),
    EvalSentence("daily_03", "daily",
        "我昨天晚上睡得太晚了今天早上差点没赶上地铁",
        "wǒ zuó tiān wǎn shàng shuì de tài wǎn le jīn tiān zǎo shàng chà diǎn méi gǎn shàng dì tiě"),
    EvalSentence("daily_04", "daily",
        "这个问题我已经想了很久还是觉得原来的方案更稳妥",
        "zhè ge wèn tí wǒ yǐ jīng xiǎng le hěn jiǔ hái shì jué de yuán lái de fāng àn gèng wěn tuǒ"),
    EvalSentence("daily_05", "daily",
        "周末要是没什么安排的话我们可以去尝尝那家新开的火锅店",
        "zhōu mò yào shì méi shén me ān pái de huà wǒ men kě yǐ qù cháng cháng nà jiā xīn kāi de huǒ guō diàn"),
    EvalSentence("daily_06", "daily",
        "他平时看起来挺严肃的其实私底下特别好相处",
        "tā píng shí kàn qǐ lái tǐng yán sù de qí shí sī dǐ xià tè bié hǎo xiāng chǔ"),
    EvalSentence("daily_07", "daily",
        "你帮我看一下这份文件有没有什么需要修改的地方",
        "nǐ bāng wǒ kàn yí xià zhè fèn wén jiàn yǒu méi yǒu shén me xū yào xiū gǎi de dì fāng"),
    EvalSentence("daily_08", "daily",
        "最近工作实在太忙了连周末都没有时间好好休息",
        "zuì jìn gōng zuò shí zai tài máng le lián zhōu mò dōu méi yǒu shí jiān hǎo hǎo xiū xi"),
    EvalSentence("daily_09", "daily",
        "如果明天不下雨的话我们就按原计划去爬山吧",
        "rú guǒ míng tiān bú xià yǔ de huà wǒ men jiù àn yuán jì huà qù pá shān ba"),
    EvalSentence("daily_10", "daily",
        "我刚把手机充上电一会儿充满了我再给你回电话",
        "wǒ gāng bǎ shǒu jī chōng shàng diàn yí huì er chōng mǎn le wǒ zài gěi nǐ huí diàn huà"),
    EvalSentence("daily_11", "daily",
        "虽然路上有点堵车但我们还是提前十分钟到了机场",
        "suī rán lù shàng yǒu diǎn dǔ chē dàn wǒ men hái shì tí qián shí fēn zhōng dào le jī chǎng"),
    EvalSentence("daily_12", "daily",
        "这家餐厅的菜味道确实不错就是上菜速度稍微慢了一点",
        "zhè jiā cān tīng de cài wèi dào què shí bú cuò jiù shì shàng cài sù dù shāo wēi màn le yì diǎn"),
    EvalSentence("daily_13", "daily",
        "你记得出门之前把窗户关好省得晚上刮风下雨",
        "nǐ jì de chū mén zhī qián bǎ chuāng hu guān hǎo shěng de wǎn shàng guā fēng xià yǔ"),
    EvalSentence("daily_14", "daily",
        "我本来打算今天把作业写完的结果临时有点事耽误了",
        "wǒ běn lái dǎ suàn jīn tiān bǎ zuò yè xiě wán de jié guǒ lín shí yǒu diǎn shì dān wù le"),
    EvalSentence("daily_15", "daily",
        "他出国留学已经快三年了听说今年年底就要回国发展",
        "tā chū guó liú xué yǐ jīng kuài sān nián le tīng shuō jīn nián nián dǐ jiù yào huí guó fā zhǎn"),
    EvalSentence("daily_16", "daily",
        "每次路过这家面包店都能闻到刚出炉的黄油香味",
        "měi cì lù guò zhè jiā miàn bāo diàn dōu néng wén dào gāng chū lú de huáng yóu xiāng wèi"),
    EvalSentence("daily_17", "daily",
        "你先别着急把事情的经过从头到尾慢慢跟我说清楚",
        "nǐ xiān bié zháo jí bǎ shì qíng de jīng guò cóng tóu dào wěi màn màn gēn wǒ shuō qīng chǔ"),
    EvalSentence("daily_18", "daily",
        "这两天气温降得特别厉害大家出门一定要多穿点衣服",
        "zhè liǎng tiān qì wēn jiàng de tè bié lì hai dà jiā chū mén yí dìng yào duō chuān diǎn yī fu"),
    EvalSentence("daily_19", "daily",
        "我觉得这本书前半部分写得很精彩后面稍微有点仓促",
        "wǒ jué de zhè běn shū qián bàn bù fèn xiě de hěn jīng cǎi hòu miàn shāo wēi yǒu diǎn cāng cù"),
    EvalSentence("daily_20", "daily",
        "刚才快递员给我打电话说包裹已经放在楼下驿站了",
        "gāng cái kuài dì yuán gěi wǒ dǎ diàn huà shuō bāo guǒ yǐ jīng fàng zài lóu xià yì zhàn le"),
    EvalSentence("daily_21", "daily",
        "以前总觉得时间过得很慢长大以后才发现一年转眼就过去了",
        "yǐ qián zǒng jué de shí jiān guò de hěn màn zhǎng dà yǐ hòu cái fā xiàn yì nián zhuǎn yǎn jiù guò qù le"),
    EvalSentence("daily_22", "daily",
        "既然大家都同意这个提议那我们就从下周一开始正式执行",
        "jì rán dà jiā dōu tóng yì zhè ge tí yì nà wǒ men jiù cóng xià zhōu yī kāi shǐ zhèng shì zhí xíng"),
    EvalSentence("daily_23", "daily",
        "我找了半天也没找到钥匙后来才发现落在客厅沙发上了",
        "wǒ zhǎo le bàn tiān yě méi zhǎo dào yào shi hòu lái cái fā xiàn là zài kè tīng shā fā shàng le"),
    EvalSentence("daily_24", "daily",
        "多亏你提前提醒了我不然我差点就把身份证忘在家里了",
        "duō kuī nǐ tí qián tí xǐng le wǒ bù rán wǒ chà diǎn jiù bǎ shēn fèn zhèng wàng zài jiā lǐ le"),
    EvalSentence("daily_25", "daily",
        "平时多锻炼身体不仅能增强体质还能缓解工作带来的压力",
        "píng shí duō duàn liàn shēn tǐ bù jǐn néng zēng qiáng tǐ zhì hái néng huǎn jiě gōng zuò dài lái de yā lì"),
    EvalSentence("daily_26", "daily",
        "他说话总是轻声细语的从来没有跟别人红过脸",
        "tā shuō huà zǒng shì qīng shēng xì yǔ de cóng lái méi yǒu gēn bié rén hóng guò liǎn"),
    EvalSentence("daily_27", "daily",
        "这台电脑用了好几年现在打开大文件明显有点卡顿了",
        "zhè tái diàn nǎo yòng le hǎo jǐ nián xiàn zài dǎ kāi dà wén jiàn míng xiǎn yǒu diǎn kǎ dùn le"),
    EvalSentence("daily_28", "daily",
        "不管遇到什么困难只要保持冷静总能找到解决的办法",
        "bù guǎn yù dào shén me kùn nan zhǐ yào bǎo chí lěng jìng zǒng néng zhǎo dào jiě jué de bàn fǎ"),

    # ---- 2. News, tech, economics & academic prose (18) ----
    EvalSentence("prose_01", "prose",
        "人工智能技术正在深刻改变软件开发与数据处理的工作流程",
        "rén gōng zhì néng jì shù zhèng zài shēn kè gǎi biàn ruǎn jiàn kāi fā yǔ shù jù chǔ lǐ de gōng zuò liú chéng"),
    EvalSentence("prose_02", "prose",
        "央行宣布下调存款准备金率以保持市场流动性合理充裕",
        "yāng háng xuān bù xià tiáo cún kuǎn zhǔn bèi jīn lǜ yǐ bǎo chí shì chǎng liú dòng xìng hé lǐ chōng yù"),
    EvalSentence("prose_03", "prose",
        "研究人员通过大规模对照实验验证了该算法在极端条件下的稳定性",
        "yán jiū rén yuán tōng guò dà guī mó duì zhào shí yàn yàn zhèng le gāi suàn fǎ zài jí duān tiáo jiàn xià de wěn dìng xìng"),
    EvalSentence("prose_04", "prose",
        "新能源汽车产业链持续完善推动动力电池成本稳步下降",
        "xīn néng yuán qì chē chǎn yè liàn chí xù wán shàn tuī dòng dòng lì diàn chí chéng běn wěn bù xià jiàng"),
    EvalSentence("prose_05", "prose",
        "本次会议重点讨论了气候变化治理与可再生能源转型等议题",
        "běn cì huì yì zhòng diǎn tǎo lùn le qì hòu biàn huà zhì lǐ yǔ kě zài shēng néng yuán zhuǎn xíng děng yì tí"),
    EvalSentence("prose_06", "prose",
        "分布式系统在高并发场景下必须兼顾数据一致性与服务可用性",
        "fēn bù shì xì tǒng zài gāo bìng fā chǎng jǐng xià bì xū jiān gù shù jù yí zhì xìng yǔ fú wù kě yòng xìng"),
    EvalSentence("prose_07", "prose",
        "随着人口老龄化程度加深养老保险制度改革面临新的挑战",
        "suí zhe rén kǒu lǎo líng huà chéng dù jiā shēn yǎng lǎo bǎo xiǎn zhì dù gǎi gé miàn lín xīn de tiǎo zhàn"),
    EvalSentence("prose_08", "prose",
        "论文提出了一种基于注意力机制的轻量化神经网络架构",
        "lùn wén tí chū le yì zhǒng jī yú zhù yì lì jī zhì de qīng liàng huà shén jīng wǎng luò jià gòu"),
    EvalSentence("prose_09", "prose",
        "全球供应链重构促使跨国企业加快区域化布局与产能调整",
        "quán qiú gōng yìng liàn chóng gòu cù shǐ kuà guó qǐ yè jiā kuài qū yù huà bù jú yǔ chǎn néng tiáo zhěng"),
    EvalSentence("prose_10", "prose",
        "开源社区的协作模式显著降低了基础设施软件的研发门槛",
        "kāi yuán shè qū de xié zuò mó shì xiǎn zhù jiàng dī le jī chǔ shè shī ruǎn jiàn de yán fā mén kǎn"),
    EvalSentence("prose_11", "prose",
        "货币政策与财政政策的协调配合有助于稳定宏观经济预期",
        "huò bì zhèng cè yǔ cái zhèng zhèng cè de xié tiáo pèi hé yǒu zhù yú wěn dìng hóng guān jīng jì yù qī"),
    EvalSentence("prose_12", "prose",
        "量子计算在密码学与材料模拟领域展现出广阔的应用前景",
        "liàng zǐ jì suàn zài mì mǎ xué yǔ cái liào mó nǐ lǐng yù zhǎn xiàn chū guǎng kuò de yìng yòng qián jǐng"),
    EvalSentence("prose_13", "prose",
        "监管部门加强了对个人隐私保护和算法推荐透明度的审查",
        "jiān guǎn bù mén jiā qiáng le duì gè rén yǐn sī bǎo hù hé suàn fǎ tuī jiàn tòu míng dù de shěn chá"),
    EvalSentence("prose_14", "prose",
        "该项临床试验的阶段性成果已发表在国际权威医学期刊上",
        "gāi xiàng lín chuáng shì yàn de jiē duàn xìng chéng guǒ yǐ fā biǎo zài guó jì quán wēi yī xué qī kān shàng"),
    EvalSentence("prose_15", "prose",
        "编译器优化能够自动消除冗余计算并显著提升程序运行效率",
        "biān yì qì yōu huà néng gòu zì dòng xiāo chú rǒng yú jì suàn bìng xiǎn zhù tí shēng chéng xù yùn xíng xiào lǜ"),
    EvalSentence("prose_16", "prose",
        "城市轨道交通网络化运营有效缓解了高峰时段的通勤压力",
        "chéng shì guǐ dào jiāo tōng wǎng luò huà yùn yíng yǒu xiào huǎn jiě le gāo fēng shí duàn de tōng qín yā lì"),
    EvalSentence("prose_17", "prose",
        "企业在推进数字化转型过程中应高度重视网络安全与灾备建设",
        "qǐ yè zài tuī jìn shù zì huà zhuǎn xíng guò chéng zhōng yīng gāo dù zhòng shì wǎng luò ān quán yǔ zāi bèi jiàn shè"),
    EvalSentence("prose_18", "prose",
        "统计学方法可以帮助我们从海量噪声数据中提取可靠规律",
        "tǒng jì xué fāng fǎ kě yǐ bāng zhù wǒ men cóng hǎi liàng zào shēng shù jù zhōng tí qǔ kě kào guī lǜ"),

    # ---- 3. Tricky homophones & context-dependent disambiguation (20) ----
    EvalSentence("homo_01", "homophone",
        "他跑得很快而且认真地完成了老师布置的作业",
        "tā pǎo de hěn kuài ér qiě rèn zhēn de wán chéng le lǎo shī bù zhì de zuò yè",
        note="的/地/得"),
    EvalSentence("homo_02", "homophone",
        "小姑娘高兴地笑了笑说今天的晚霞美得像一幅画",
        "xiǎo gū niang gāo xìng de xiào le xiào shuō jīn tiān de wǎn xiá měi de xiàng yì fú huà",
        note="的/地/得"),
    EvalSentence("homo_03", "homophone",
        "这个问题解决得非常彻底大家都由衷地感到佩服",
        "zhè ge wèn tí jiě jué de fēi cháng chè dǐ dà jiā dōu yóu zhōng de gǎn dào pèi fú",
        note="得/地"),
    EvalSentence("homo_04", "homophone",
        "我现在正在开会等会议结束后再给你发消息",
        "wǒ xiàn zài zhèng zài kāi huì děng huì yì jié shù hòu zài gěi nǐ fā xiāo xi",
        note="在/再"),
    EvalSentence("homo_05", "homophone",
        "如果你再不出发的话在路上肯定会遇到早高峰堵车",
        "rú guǒ nǐ zài bù chū fā de huà zài lù shàng kěn dìng huì yù dào zǎo gāo fēng dǔ chē",
        note="再/在"),
    EvalSentence("homo_06", "homophone",
        "我们不仅要认真做好本职工作还要积极作出新的贡献",
        "wǒ men bù jǐn yào rèn zhēn zuò hǎo běn zhí gōng zuò hái yào jī jí zuò chū xīn de gòng xiàn",
        note="做/作"),
    EvalSentence("homo_07", "homophone",
        "这件事你做得很有道理可以作为今后处理的参考标准",
        "zhè jiàn shì nǐ zuò de hěn yǒu dào lǐ kě yǐ zuò wéi jīn hòu chǔ lǐ de cān kǎo biāo zhǔn",
        note="做/作"),
    EvalSentence("homo_08", "homophone",
        "这项工程已经完工以后的维护工作将交由专业团队负责",
        "zhè xiàng gōng chéng yǐ jīng wán gōng yǐ hòu de wéi hù gōng zuò jiāng jiāo yóu zhuān yè tuán duì fù zé",
        note="已/以"),
    EvalSentence("homo_09", "homophone",
        "他以优异的成绩考入理想大学家人都为此感到骄傲",
        "tā yǐ yōu yì de chéng jì kǎo rù lǐ xiǎng dà xué jiā rén dōu wèi cǐ gǎn dào jiāo ào",
        note="以"),
    EvalSentence("homo_10", "homophone",
        "他经常利用业余时间练习长跑身体素质越来越好",
        "tā jīng cháng lì yòng yè yú shí jiān liàn xí cháng pǎo shēn tǐ sù zhì yuè lái yuè hǎo",
        note="常/长"),
    EvalSentence("homo_11", "homophone",
        "虽然两人长期分居两地但依然常常保持密切联系",
        "suī rán liǎng rén cháng qī fēn jū liǎng dì dàn yī rán cháng cháng bǎo chí mì qiè lián xì",
        note="长/常"),
    EvalSentence("homo_12", "homophone",
        "期中考试的成绩已经公布了其中数学平均分提高最明显",
        "qī zhōng kǎo shì de chéng jì yǐ jīng gōng bù le qí zhōng shù xué píng jūn fēn tí gāo zuì míng xiǎn",
        note="期中/其中"),
    EvalSentence("homo_13", "homophone",
        "委员会制定了严格的行业规范并同步落实详细实施细则",
        "wěi yuán huì zhì dìng le yán gé de háng yè guī fàn bìng tóng bù luò shí xiáng xì shí shī xì zé",
        note="制定"),
    EvalSentence("homo_14", "homophone",
        "公民依法享有选举权利任何机关都不得滥用手中权力",
        "gōng mín yī fǎ xiǎng yǒu xuǎn jǔ quán lì rèn hé jī guān dōu bù dé làn yòng shǒu zhōng quán lì",
        note="权利/权力"),
    EvalSentence("homo_15", "homophone",
        "居民向社区反映的噪音问题很快得到了有关部门的积极反应",
        "jū mín xiàng shè qū fǎn yìng de zào yīn wèn tí hěn kuài dé dào le yǒu guān bù mén de jī jí fǎn yìng",
        note="反映/反应"),
    EvalSentence("homo_16", "homophone",
        "技术团队连夜完成了新版本服务的灰度发布与容器部署",
        "jì shù tuán duì lián yè wán chéng le xīn bǎn běn fú wù de huī dù fā bù yǔ róng qì bù shǔ",
        note="部署/布署"),
    EvalSentence("homo_17", "homophone",
        "出门长途旅行时必须提前准备好各种生活必需品",
        "chū mén cháng tú lǚ xíng shí bì xū tí qián zhǔn bèi hǎo gè zhǒng shēng huó bì xū pǐn",
        note="必须/必需"),
    EvalSentence("homo_18", "homophone",
        "截至目前报名人数已突破一万距离截止日期还有三天",
        "jié zhì mù qián bào míng rén shù yǐ tū pò yí wàn jù lí jié zhǐ rì qī hái yǒu sān tiān",
        note="截至/截止"),
    EvalSentence("homo_19", "homophone",
        "大家齐心协力共同渡过难关并愉快地度过了这个假期",
        "dà jiā qí xīn xié lì gòng tóng dù guò nán guān bìng yú kuài de dù guò le zhè ge jià qī",
        note="渡过/度过"),
    EvalSentence("homo_20", "homophone",
        "台风预计明早登陆沿海地区请及时登录系统查看预警信息",
        "tái fēng yù jì míng zǎo dēng lù yán hǎi dì qū qǐng jí shí dēng lù xì tǒng chá kàn yù jǐng xìn xī",
        note="登陆/登录"),

    # ---- 4. Classical poetry, idioms & literary expressions (12) ----
    EvalSentence("lit_01", "literary",
        "床前明月光疑是地上霜举头望明月低头思故乡",
        "chuáng qián míng yuè guāng yí shì dì shàng shuāng jǔ tóu wàng míng yuè dī tóu sī gù xiāng"),
    EvalSentence("lit_02", "literary",
        "欲穷千里目更上一层楼",
        "yù qióng qiān lǐ mù gèng shàng yì céng lóu"),
    EvalSentence("lit_03", "literary",
        "落霞与孤鹜齐飞秋水共长天一色",
        "luò xiá yǔ gū wù qí fēi qiū shuǐ gòng cháng tiān yí sè"),
    EvalSentence("lit_04", "literary",
        "山重水复疑无路柳暗花明又一村",
        "shān chóng shuǐ fù yí wú lù liǔ àn huā míng yòu yī cūn"),
    EvalSentence("lit_05", "literary",
        "海内存知己天涯若比邻",
        "hǎi nèi cún zhī jǐ tiān yá ruò bǐ lín"),
    EvalSentence("lit_06", "literary",
        "春风得意马蹄疾一日看尽长安花",
        "chūn fēng dé yì mǎ tí jí yí rì kàn jìn cháng ān huā"),
    EvalSentence("lit_07", "literary",
        "他做起事来总是精益求精绝不敷衍了事",
        "tā zuò qǐ shì lái zǒng shì jīng yì qiú jīng jué bù fū yǎn liǎo shì"),
    EvalSentence("lit_08", "literary",
        "面对突如其来的变故他依然临危不乱从容应对",
        "miàn duì tū rú qí lái de biàn gù tā yī rán lín wēi bú luàn cóng róng yìng duì"),
    EvalSentence("lit_09", "literary",
        "这篇散文辞藻华丽行云流水读来令人拍案叫绝",
        "zhè piān sǎn wén cí zǎo huá lì xíng yún liú shuǐ dú lái lìng rén pāi àn jiào jué"),
    EvalSentence("lit_10", "literary",
        "古人云千里之行始于足下学习切忌好高骛远",
        "gǔ rén yún qiān lǐ zhī xíng shǐ yú zú xià xué xí qiè jì hào gāo wù yuǎn"),
    EvalSentence("lit_11", "literary",
        "历经数年卧薪尝胆这支年轻的队伍终于一鸣惊人",
        "lì jīng shù nián wò xīn cháng dǎn zhè zhī nián qīng de duì wǔ zhōng yú yì míng jīng rén"),
    EvalSentence("lit_12", "literary",
        "窗外细雨绵绵远处青山隐约可见宛如一幅水墨画卷",
        "chuāng wài xì yǔ mián mián yuǎn chù qīng shān yǐn yuē kě jiàn wǎn rú yì fú shuǐ mò huà juàn"),

    # ---- 5. Domain & ACG mixed sentences (20) ----
    # Minecraft (6)
    EvalSentence("acg_01", "domain_acg",
        "我在我的世界里用下界合金镐挖黑曜石",
        "wǒ zài wǒ de shì jiè lǐ yòng xià jiè hé jīn gǎo wā hēi yào shí",
        domain_terms=("我的世界", "下界合金镐", "黑曜石")),
    EvalSentence("acg_02", "domain_acg",
        "红石比较器和侦测器可以做自动农场",
        "hóng shí bǐ jiào qì hé zhēn cè qì kě yǐ zuò zì dòng nóng chǎng",
        domain_terms=("红石比较器", "侦测器")),
    EvalSentence("acg_03", "domain_acg",
        "去末地打末影龙之前记得多带几组末影珍珠",
        "qù mò dì dǎ mò yǐng lóng zhī qián jì de duō dài jǐ zǔ mò yǐng zhēn zhū",
        domain_terms=("末影龙", "末影珍珠")),
    EvalSentence("acg_04", "domain_acg",
        "我把所有附魔装备都分类放进了潜影盒里面",
        "wǒ bǎ suǒ yǒu fù mó zhuāng bèi dōu fēn lèi fàng jìn le qián yǐng hé lǐ miàn",
        domain_terms=("潜影盒",)),
    EvalSentence("acg_05", "domain_acg",
        "在下界要塞刷凋灵骷髅头的时候小心别被岩浆烧到",
        "zài xià jiè yào sài shuā diāo líng kū lóu tóu de shí hou xiǎo xīn bié bèi yán jiāng shāo dào",
        domain_terms=("凋灵骷髅",)),
    EvalSentence("acg_06", "domain_acg",
        "晚上在基地周围插满火把就能防止苦力怕刷新炸毁附魔台",
        "wǎn shàng zài jī dì zhōu wéi chā mǎn huǒ bǎ jiù néng fáng zhǐ kǔ lì pà shuā xīn zhà huǐ fù mó tái",
        domain_terms=("苦力怕", "附魔台")),
    # Touhou (6)
    EvalSentence("acg_07", "domain_acg",
        "博丽灵梦和雾雨魔理沙去红魔馆解决红雾异变",
        "bó lì líng mèng hé wù yǔ mó lǐ shā qù hóng mó guǎn jiě jué hóng wù yì biàn",
        domain_terms=("博丽灵梦", "雾雨魔理沙", "红魔馆", "红雾异变")),
    EvalSentence("acg_08", "domain_acg",
        "蕾米莉亚和芙兰朵露是红魔馆的吸血鬼姐妹",
        "lěi mǐ lì yà hé fú lán duǒ lù shì hóng mó guǎn de xī xuè guǐ jiě mèi",
        domain_terms=("蕾米莉亚", "芙兰朵露", "红魔馆")),
    EvalSentence("acg_09", "domain_acg",
        "十六夜咲夜拥有操纵时间的能力负责管理整个公馆",
        "shí liù yè xiào yè yōng yǒu cāo zòng shí jiān de néng lì fù zé guǎn lǐ zhěng gè gōng guǎn",
        domain_terms=("十六夜咲夜",)),
    EvalSentence("acg_10", "domain_acg",
        "魂魄妖梦在白玉楼侍奉西行寺幽幽子练习剑术",
        "hún pò yāo mèng zài bái yù lóu shì fèng xī xíng sì yōu yōu zǐ liàn xí jiàn shù",
        domain_terms=("魂魄妖梦", "白玉楼", "西行寺幽幽子")),
    EvalSentence("acg_11", "domain_acg",
        "八云紫通过操控境界在幻想乡与外界之间自由穿梭",
        "bā yún zǐ tōng guò cāo kòng jìng jiè zài huàn xiǎng xiāng yǔ wài jiè zhī jiān zì yóu chuān suō",
        domain_terms=("八云紫", "幻想乡")),
    EvalSentence("acg_12", "domain_acg",
        "新作东方锦上京公布以后大家都在讨论博丽灵梦的符卡梦想封印",
        "xīn zuò dōng fāng jǐn shàng jīng gōng bù yǐ hòu dà jiā dōu zài tǎo lùn bó lì líng mèng de fú kǎ mèng xiǎng fēng yìn",
        domain_terms=("东方锦上京", "博丽灵梦", "梦想封印")),
    # Pokémon (6)
    EvalSentence("acg_13", "domain_acg",
        "让皮卡丘对喷火龙使用十万伏特",
        "ràng pí kǎ qiū duì pēn huǒ lóng shǐ yòng shí wàn fú tè",
        domain_terms=("皮卡丘", "喷火龙", "十万伏特")),
    EvalSentence("acg_14", "domain_acg",
        "大木博士让新手训练家在妙蛙种子和小火龙之间做出选择",
        "dà mù bó shì ràng xīn shǒu xùn liàn jiā zài miào wā zhǒng zi hé xiǎo huǒ lóng zhī jiān zuò chū xuǎn zé",
        domain_terms=("大木博士", "妙蛙种子", "小火龙")),
    EvalSentence("acg_15", "domain_acg",
        "我好不容易遇到闪光烈空坐立刻扔出大师球把它收服了",
        "wǒ hǎo bù róng yì yù dào shǎn guāng liè kōng zuò lì kè rēng chū dà shī qiú bǎ tā shōu fú le",
        domain_terms=("烈空坐", "大师球")),
    EvalSentence("acg_16", "domain_acg",
        "在对战里给甲贺忍蛙带上讲究围巾可以抢先出手",
        "zài duì zhàn lǐ gěi jiǎ hè rěn wā dài shàng jiǎng jiū wéi jīn kě yǐ qiǎng xiān chū shǒu",
        domain_terms=("甲贺忍蛙", "讲究围巾")),
    EvalSentence("acg_17", "domain_acg",
        "冠军竹兰派出的烈咬陆鲨使用龙星群造成了巨额伤害",
        "guàn jūn zhú lán pài chū de liè yǎo lù shā shǐ yòng lóng xīng qún zào chéng le jù é shāng hài",
        domain_terms=("竹兰", "烈咬陆鲨", "龙星群")),
    EvalSentence("acg_18", "domain_acg",
        "在帕底亚地区冒险时可以遇到各种不同形态的宝可梦",
        "zài pà dǐ yà dì qū mào xiǎn shí kě yǐ yù dào gè zhǒng bù tóng xíng tài de bǎo kě mèng",
        domain_terms=("帕底亚", "宝可梦")),
    # Moegirl / zhwiki (2)
    EvalSentence("acg_19", "domain_acg",
        "我在萌娘百科上查阅了关于新世纪福音战士的设定资料",
        "wǒ zài méng niáng bǎi kē shàng chá yuè le guān yú xīn shì jì fú yīn zhàn shì de shè dìng zī liào",
        domain_terms=("萌娘百科", "新世纪福音战士")),
    EvalSentence("acg_20", "domain_acg",
        "这款游戏支持跨平台联机而且在维基百科上有完整的剧情条目",
        "zhè kuǎn yóu xì zhī chí kuà píng tái lián jī ér qiě zài wéi jī bǎi kē shàng yǒu wán zhěng de jù qíng tiáo mù",
        domain_terms=("维基百科",)),

    # ---- 6. Short 2-4 char & out-of-gram / anti-hijack phrases (12) ----
    EvalSentence("short_01", "short_rare", "中国", "zhōng guó", note="everyday anti-hijack"),
    EvalSentence("short_02", "short_rare", "老鼠", "lǎo shǔ", note="everyday anti-hijack"),
    EvalSentence("short_03", "short_rare", "威严", "wēi yán", note="everyday anti-hijack"),
    EvalSentence("short_04", "short_rare", "石头", "shí tou", note="everyday anti-hijack"),
    EvalSentence("short_05", "short_rare", "时间", "shí jiān", note="high-freq 2-char"),
    EvalSentence("short_06", "short_rare", "工作", "gōng zuò", note="high-freq 2-char"),
    EvalSentence("short_07", "short_rare", "比较器", "bǐ jiào qì", note="3-char domain"),
    EvalSentence("short_08", "short_rare", "红魔馆", "hóng mó guǎn", note="3-char Touhou"),
    EvalSentence("short_09", "short_rare", "皮卡丘", "pí kǎ qiū", note="3-char Pokemon"),
    EvalSentence("short_10", "short_rare", "潜影盒", "qián yǐng hé", note="3-char Minecraft"),
    EvalSentence("short_11", "short_rare", "黑曜石", "hēi yào shí", note="3-char rare/MC"),
    EvalSentence("short_12", "short_rare", "博丽神社", "bó lì shén shè", note="4-char Touhou"),
)

# Multi-sentence sequential context corpus (testing contextual_suggestions: false vs true)
CONTEXTUAL_PAIRS: Tuple[ContextualPair, ...] = (
    # Continuation pairs (prior commit naturally precedes target)
    ContextualPair("ctx_c01", "continuation", "人民", "rén mín", "币汇率波动", "bì huì lǜ bō dòng", "币"),
    ContextualPair("ctx_c02", "continuation", "人工智", "rén gōng zhì", "能技术发展", "néng jì shù fā zhǎn", "能"),
    ContextualPair("ctx_c03", "continuation", "我今天买了一台新", "wǒ jīn tiān mǎi le yì tái xīn", "电脑准备写代码", "diàn nǎo zhǔn bèi xiě dài mǎ", "电脑"),
    ContextualPair("ctx_c04", "continuation", "他非常认真", "tā fēi cháng rèn zhēn", "地完成了任务", "de wán chéng le rèn wù", "地"),
    ContextualPair("ctx_c05", "continuation", "小朋友跑", "xiǎo péng you pǎo", "得特别快", "de tè bié kuài", "得"),
    ContextualPair("ctx_c06", "continuation", "不要滥用", "bú yào làn yòng", "权力谋取私利", "quán lì móu qǔ sī lì", "权力"),
    ContextualPair("ctx_c07", "continuation", "维护合法", "wéi hù hé fǎ", "权利人人有责", "quán lì rén rén yǒu zé", "权利"),
    ContextualPair("ctx_c08", "continuation", "马上就要", "mǎ shàng jiù yào", "期中考试了", "qī zhōng kǎo shì le", "期中"),
    ContextualPair("ctx_c09", "continuation", "他们打算", "tā men dǎ suàn", "再等十分钟", "zài děng shí fēn zhōng", "再"),
    ContextualPair("ctx_c10", "continuation", "会议结束后", "huì yì jié shù hòu", "再给你回电话", "zài gěi nǐ huí diàn huà", "再"),
    # Unrelated topic pairs (user switches topic without clearing session history)
    ContextualPair("ctx_u01", "unrelated", "今天吃了牛肉面", "jīn tiān chī le niú ròu miàn", "在吗请问一下", "zài ma qǐng wèn yí xià", "在"),
    ContextualPair("ctx_u02", "unrelated", "下周准备去旅游", "xià zhōu zhǔn bèi qù lǚ yóu", "部署新的容器服务", "bù shǔ xīn de róng qì fú wù", "部署"),
    ContextualPair("ctx_u03", "unrelated", "人民公园真热闹", "rén mín gōng yuán zhēn rè nao", "比较器怎么合成", "bǐ jiào qì zěn me hé chéng", "比较器"),
    ContextualPair("ctx_u04", "unrelated", "我喜欢喝冰美式", "wǒ xǐ huan hē bīng měi shì", "皮卡丘使用十万伏特", "pí kǎ qiū shǐ yòng shí wàn fú tè", "皮卡丘"),
    ContextualPair("ctx_u05", "unrelated", "电脑需要重启了", "diàn nǎo xū yào chóng qǐ le", "再见明天联系", "zài jiàn míng tiān lián xì", "再见"),
)


# ============================================================================
# Exact Schema Encoders (Quanpin, Flypy, Dvorak Toned Ordered)
# ============================================================================

_TONE_STRIP_TABLE = str.maketrans(
    "āáǎàōóǒòēéěèīíǐìūúǔùǖǘǚǜü",
    "aaaaooooeeeeiiiiuuuuvvvvv",
)

_TONE_TO_DIGIT_RULES: Tuple[Tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"ü"), "v"),
    (re.compile(r"^([a-z]*)ā([a-z]*)$"), r"\1a\g<2>1"),
    (re.compile(r"^([a-z]*)á([a-z]*)$"), r"\1a\g<2>2"),
    (re.compile(r"^([a-z]*)ǎ([a-z]*)$"), r"\1a\g<2>3"),
    (re.compile(r"^([a-z]*)à([a-z]*)$"), r"\1a\g<2>4"),
    (re.compile(r"^([a-z]*)ō([a-z]*)$"), r"\1o\g<2>1"),
    (re.compile(r"^([a-z]*)ó([a-z]*)$"), r"\1o\g<2>2"),
    (re.compile(r"^([a-z]*)ǒ([a-z]*)$"), r"\1o\g<2>3"),
    (re.compile(r"^([a-z]*)ò([a-z]*)$"), r"\1o\g<2>4"),
    (re.compile(r"^([a-z]*)ē([a-z]*)$"), r"\1e\g<2>1"),
    (re.compile(r"^([a-z]*)é([a-z]*)$"), r"\1e\g<2>2"),
    (re.compile(r"^([a-z]*)ě([a-z]*)$"), r"\1e\g<2>3"),
    (re.compile(r"^([a-z]*)è([a-z]*)$"), r"\1e\g<2>4"),
    (re.compile(r"^([a-z]*)ī([a-z]*)$"), r"\1i\g<2>1"),
    (re.compile(r"^([a-z]*)í([a-z]*)$"), r"\1i\g<2>2"),
    (re.compile(r"^([a-z]*)ǐ([a-z]*)$"), r"\1i\g<2>3"),
    (re.compile(r"^([a-z]*)ì([a-z]*)$"), r"\1i\g<2>4"),
    (re.compile(r"^([a-z]*)ū([a-z]*)$"), r"\1u\g<2>1"),
    (re.compile(r"^([a-z]*)ú([a-z]*)$"), r"\1u\g<2>2"),
    (re.compile(r"^([a-z]*)ǔ([a-z]*)$"), r"\1u\g<2>3"),
    (re.compile(r"^([a-z]*)ù([a-z]*)$"), r"\1u\g<2>4"),
    (re.compile(r"^([a-z]*)ǖ([a-z]*)$"), r"\1v\g<2>1"),
    (re.compile(r"^([a-z]*)ǘ([a-z]*)$"), r"\1v\g<2>2"),
    (re.compile(r"^([a-z]*)ǚ([a-z]*)$"), r"\1v\g<2>3"),
    (re.compile(r"^([a-z]*)ǜ([a-z]*)$"), r"\1v\g<2>4"),
    (re.compile(r"^ń(g?)$"), r"en\g<1>2"),
    (re.compile(r"^ň(g?)$"), r"en\g<1>3"),
    (re.compile(r"^ǹ(g?)$"), r"en\g<1>4"),
    (re.compile(r"^ḿ$"), "m2"),
    (re.compile(r"^m̀$"), "m4"),
    (re.compile(r"^([a-z]+)$"), r"\g<1>5"),
)

_FLYPY_XLIT = str.maketrans(
    "ⓆⓌⓇⓉⓎⓊⒾⓄⓅⓈⒹⒻⒼⒽⒿⓀⓁⓏⓍⒸⓋⒷⓃⓂ",
    "qwrtyuiopsdfghjklzxcvbnm",
)


def strip_tone(syllable: str) -> str:
    s = syllable.translate(_TONE_STRIP_TABLE)
    s = re.sub(r"ń|ň|ǹ", "en", s)
    s = re.sub(r"ḿ|m̀", "m", s)
    return s


def tone_to_digit(syllable: str) -> str:
    s = syllable
    for pat, repl in _TONE_TO_DIGIT_RULES:
        s = pat.sub(repl, s)
    return s


def syllable_to_flypy(syllable: str) -> str:
    """Exact replica of rime_sleet_flypy.schema.yaml speller/algebra."""
    s = strip_tone(syllable)
    s = re.sub(r"^([jqxy])v", r"\1u", s)
    s = re.sub(r"^([aoe])(ng)?$", r"\1\1\2", s)
    # Note: 2-letter zero-initial syllables ai/ei/ao/ou/an/en (aoe + i/o/u/n)
    # stay 2 letters in Xiaohe (ai->ai, an->an, ou->ou, er->er, ang->ah, eng->eg).
    # In rime_sleet_flypy.schema.yaml, `xform/^([aoe])(ng)?$/$1$1$2/` doubles
    # a/o/e/ang/eng (a->aa, ang->aang->ah), while `derive/^([aoe])([ioun])$/$1$1$2/`
    # leaves standard 2-key ai/an/ao/ou/ei/en intact.
    s = re.sub(r"iu$", "Ⓠ", s)
    s = re.sub(r"(.)ei$", r"\1Ⓦ", s)
    s = re.sub(r"uan$", "Ⓡ", s)
    s = re.sub(r"[uv]e$", "Ⓣ", s)
    s = re.sub(r"un$", "Ⓨ", s)
    s = re.sub(r"^sh", "Ⓤ", s)
    s = re.sub(r"^ch", "Ⓘ", s)
    s = re.sub(r"^zh", "Ⓥ", s)
    s = re.sub(r"uo$", "Ⓞ", s)
    s = re.sub(r"ie$", "Ⓟ", s)
    s = re.sub(r"(.)i?ong$", r"\1Ⓢ", s)
    s = re.sub(r"ing$|uai$", "Ⓚ", s)
    s = re.sub(r"(.)ai$", r"\1Ⓓ", s)
    s = re.sub(r"(.)en$", r"\1Ⓕ", s)
    s = re.sub(r"(.)eng$", r"\1Ⓖ", s)
    s = re.sub(r"[iu]ang$", "Ⓛ", s)
    s = re.sub(r"(.)ang$", r"\1Ⓗ", s)
    s = re.sub(r"ian$", "Ⓜ", s)
    s = re.sub(r"(.)an$", r"\1Ⓙ", s)
    s = re.sub(r"(.)ou$", r"\1Ⓩ", s)
    s = re.sub(r"[iu]a$", "Ⓧ", s)
    s = re.sub(r"iao$", "Ⓝ", s)
    s = re.sub(r"(.)ao$", r"\1Ⓒ", s)
    s = re.sub(r"ui$", "Ⓥ", s)
    s = re.sub(r"in$", "Ⓑ", s)
    s = s.translate(_FLYPY_XLIT)
    if len(s) != 2 or not s.isalpha() or not s.islower():
        raise ValueError(f"Flypy encoder produced invalid code {s!r} for {syllable!r}")
    return s


def load_dv_toned_map(rime_dir: Path) -> Dict[str, str]:
    """Parse exact syllable->2-key mapping from rime_sleet_dv_toned_ordered.schema.yaml."""
    schema_path = rime_dir / "rime_sleet_dv_toned_ordered.schema.yaml"
    with open(schema_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    rules = data["speller"]["algebra"]["__append"]
    mapping: Dict[str, str] = {}
    pat = re.compile(r"^xform/\^\(([^)]+)\)\$/([A-Z]{2})/$")
    for rule in rules:
        m = pat.match(rule)
        if m:
            code = m.group(2).lower()
            for syl in m.group(1).split("|"):
                mapping[syl] = code
    if len(mapping) < 1000:
        raise RuntimeError(f"Unexpectedly small Dvorak toned map ({len(mapping)} entries)")
    return mapping


def syllable_to_dv_toned(syllable: str, dv_map: Dict[str, str]) -> str:
    s = tone_to_digit(syllable)
    s = re.sub(r"^r5$", "er5", s)
    s = re.sub(r"0$", "5", s)
    s = re.sub(r"^eh", "e", s)
    s = re.sub(r"^lvan", "luan", s)
    s = re.sub(r"^([nl])ue", r"\1ve", s)
    s = re.sub(r"^([jqxy])v", r"\1u", s)
    if s not in dv_map:
        raise ValueError(f"Dvorak toned map missing {s!r} (from {syllable!r})")
    return dv_map[s]


def split_toned_syllables(pinyin_toned: str) -> List[Tuple[str, bool]]:
    """Return list of (syllable, had_explicit_apostrophe_before)."""
    out: List[Tuple[str, bool]] = []
    for token in pinyin_toned.strip().split():
        parts = token.split("'")
        for idx, p in enumerate(parts):
            if p:
                out.append((p, idx > 0))
    return out


def encode_for_schema(pinyin_toned: str, schema_id: str, dv_map: Dict[str, str]) -> str:
    syls = split_toned_syllables(pinyin_toned)
    if schema_id == "rime_sleet":
        parts = []
        for syl, sep in syls:
            if sep:
                parts.append("'")
            parts.append(strip_tone(syl))
        return "".join(parts)
    if schema_id == "rime_sleet_flypy":
        return "".join(syllable_to_flypy(syl) for syl, _ in syls)
    if schema_id == "rime_sleet_dv_toned_ordered":
        return "".join(syllable_to_dv_toned(syl, dv_map) for syl, _ in syls)
    raise ValueError(f"Unsupported schema_id: {schema_id}")


# ============================================================================
# librime.so.1 ctypes bindings (matching /usr/include/rime_api.h v1.19)
# ============================================================================

class RimeTraits(ctypes.Structure):
    _fields_ = [
        ("data_size", ctypes.c_int),
        ("shared_data_dir", ctypes.c_char_p),
        ("user_data_dir", ctypes.c_char_p),
        ("distribution_name", ctypes.c_char_p),
        ("distribution_code_name", ctypes.c_char_p),
        ("distribution_version", ctypes.c_char_p),
        ("app_name", ctypes.c_char_p),
        ("modules", ctypes.POINTER(ctypes.c_char_p)),
        ("min_log_level", ctypes.c_int),
        ("log_dir", ctypes.c_char_p),
        ("prebuilt_data_dir", ctypes.c_char_p),
        ("staging_dir", ctypes.c_char_p),
    ]


class RimeComposition(ctypes.Structure):
    _fields_ = [
        ("length", ctypes.c_int),
        ("cursor_pos", ctypes.c_int),
        ("sel_start", ctypes.c_int),
        ("sel_end", ctypes.c_int),
        ("preedit", ctypes.c_char_p),
    ]


class RimeCandidate(ctypes.Structure):
    _fields_ = [
        ("text", ctypes.c_char_p),
        ("comment", ctypes.c_char_p),
        ("reserved", ctypes.c_void_p),
    ]


class RimeMenu(ctypes.Structure):
    _fields_ = [
        ("page_size", ctypes.c_int),
        ("page_no", ctypes.c_int),
        ("is_last_page", ctypes.c_int),
        ("highlighted_candidate_index", ctypes.c_int),
        ("num_candidates", ctypes.c_int),
        ("candidates", ctypes.POINTER(RimeCandidate)),
        ("select_keys", ctypes.c_char_p),
    ]


class RimeContext(ctypes.Structure):
    _fields_ = [
        ("data_size", ctypes.c_int),
        ("composition", RimeComposition),
        ("menu", RimeMenu),
        ("commit_text_preview", ctypes.c_char_p),
        ("select_labels", ctypes.POINTER(ctypes.c_char_p)),
    ]


class RimeCommit(ctypes.Structure):
    _fields_ = [
        ("data_size", ctypes.c_int),
        ("text", ctypes.c_char_p),
    ]


class RimeCandidateListIterator(ctypes.Structure):
    _fields_ = [
        ("ptr", ctypes.c_void_p),
        ("index", ctypes.c_int),
        ("candidate", RimeCandidate),
    ]


_c_sid = ctypes.c_size_t
_c_bool = ctypes.c_int
_vp = ctypes.c_void_p
_cp = ctypes.c_char_p


class RimeApi(ctypes.Structure):
    _fields_ = [
        ("data_size", ctypes.c_int),
        ("setup", ctypes.CFUNCTYPE(None, ctypes.POINTER(RimeTraits))),
        ("set_notification_handler", _vp),
        ("initialize", ctypes.CFUNCTYPE(None, ctypes.POINTER(RimeTraits))),
        ("finalize", ctypes.CFUNCTYPE(None)),
        ("start_maintenance", ctypes.CFUNCTYPE(_c_bool, _c_bool)),
        ("is_maintenance_mode", ctypes.CFUNCTYPE(_c_bool)),
        ("join_maintenance_thread", ctypes.CFUNCTYPE(None)),
        ("deployer_initialize", ctypes.CFUNCTYPE(None, ctypes.POINTER(RimeTraits))),
        ("prebuild", ctypes.CFUNCTYPE(_c_bool)),
        ("deploy", ctypes.CFUNCTYPE(_c_bool)),
        ("deploy_schema", ctypes.CFUNCTYPE(_c_bool, _cp)),
        ("deploy_config_file", ctypes.CFUNCTYPE(_c_bool, _cp, _cp)),
        ("sync_user_data", ctypes.CFUNCTYPE(_c_bool)),
        ("create_session", ctypes.CFUNCTYPE(_c_sid)),
        ("find_session", ctypes.CFUNCTYPE(_c_bool, _c_sid)),
        ("destroy_session", ctypes.CFUNCTYPE(_c_bool, _c_sid)),
        ("cleanup_stale_sessions", ctypes.CFUNCTYPE(None)),
        ("cleanup_all_sessions", ctypes.CFUNCTYPE(None)),
        ("process_key", ctypes.CFUNCTYPE(_c_bool, _c_sid, ctypes.c_int, ctypes.c_int)),
        ("commit_composition", ctypes.CFUNCTYPE(_c_bool, _c_sid)),
        ("clear_composition", ctypes.CFUNCTYPE(None, _c_sid)),
        ("get_commit", ctypes.CFUNCTYPE(_c_bool, _c_sid, ctypes.POINTER(RimeCommit))),
        ("free_commit", ctypes.CFUNCTYPE(_c_bool, ctypes.POINTER(RimeCommit))),
        ("get_context", ctypes.CFUNCTYPE(_c_bool, _c_sid, ctypes.POINTER(RimeContext))),
        ("free_context", ctypes.CFUNCTYPE(_c_bool, ctypes.POINTER(RimeContext))),
        ("get_status", _vp),
        ("free_status", _vp),
        ("set_option", ctypes.CFUNCTYPE(None, _c_sid, _cp, _c_bool)),
        ("get_option", ctypes.CFUNCTYPE(_c_bool, _c_sid, _cp)),
        ("set_property", _vp),
        ("get_property", _vp),
        ("get_schema_list", _vp),
        ("free_schema_list", _vp),
        ("get_current_schema", ctypes.CFUNCTYPE(_c_bool, _c_sid, _cp, ctypes.c_size_t)),
        ("select_schema", ctypes.CFUNCTYPE(_c_bool, _c_sid, _cp)),
        ("schema_open", _vp),
        ("config_open", _vp),
        ("config_close", _vp),
        ("config_get_bool", _vp),
        ("config_get_int", _vp),
        ("config_get_double", _vp),
        ("config_get_string", _vp),
        ("config_get_cstring", _vp),
        ("config_update_signature", _vp),
        ("config_begin_map", _vp),
        ("config_next", _vp),
        ("config_end", _vp),
        ("simulate_key_sequence", ctypes.CFUNCTYPE(_c_bool, _c_sid, _cp)),
        ("register_module", _vp),
        ("find_module", _vp),
        ("run_task", _vp),
        ("get_shared_data_dir", _vp),
        ("get_user_data_dir", _vp),
        ("get_sync_dir", _vp),
        ("get_user_id", _vp),
        ("get_user_data_sync_dir", _vp),
        ("config_init", _vp),
        ("config_load_string", _vp),
        ("config_set_bool", _vp),
        ("config_set_int", _vp),
        ("config_set_double", _vp),
        ("config_set_string", _vp),
        ("config_get_item", _vp),
        ("config_set_item", _vp),
        ("config_clear", _vp),
        ("config_create_list", _vp),
        ("config_create_map", _vp),
        ("config_list_size", _vp),
        ("config_begin_list", _vp),
        ("get_input", ctypes.CFUNCTYPE(_cp, _c_sid)),
        ("get_caret_pos", ctypes.CFUNCTYPE(ctypes.c_size_t, _c_sid)),
        ("select_candidate", ctypes.CFUNCTYPE(_c_bool, _c_sid, ctypes.c_size_t)),
        ("get_version", ctypes.CFUNCTYPE(_cp)),
        ("set_caret_pos", _vp),
        ("select_candidate_on_current_page", ctypes.CFUNCTYPE(_c_bool, _c_sid, ctypes.c_size_t)),
        ("candidate_list_begin", ctypes.CFUNCTYPE(_c_bool, _c_sid, ctypes.POINTER(RimeCandidateListIterator))),
        ("candidate_list_next", ctypes.CFUNCTYPE(_c_bool, ctypes.POINTER(RimeCandidateListIterator))),
        ("candidate_list_end", ctypes.CFUNCTYPE(None, ctypes.POINTER(RimeCandidateListIterator))),
        ("user_config_open", _vp),
        ("candidate_list_from_index", _vp),
        ("get_prebuilt_data_dir", _vp),
        ("get_staging_dir", _vp),
        ("commit_proto", _vp),
        ("context_proto", _vp),
        ("status_proto", _vp),
        ("get_state_label", _vp),
        ("delete_candidate", _vp),
        ("delete_candidate_on_current_page", _vp),
        ("get_state_label_abbreviated", _vp),
        ("set_input", ctypes.CFUNCTYPE(_c_bool, _c_sid, _cp)),
    ]


_LOG_CB_TYPE = ctypes.CFUNCTYPE(
    None, ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p
)

_RIME_LIB: Optional[ctypes.CDLL] = None
_RIME_API: Optional[RimeApi] = None
_RIME_SETUP_DONE = False
_LOG_KEEPALIVE: Any = None
_CAPTURED_ERRORS: List[str] = []


def _get_rime_api(quiet: bool = True) -> RimeApi:
    global _RIME_LIB, _RIME_API, _LOG_KEEPALIVE
    if _RIME_API is not None:
        return _RIME_API

    @_LOG_CB_TYPE
    def _log_handler(_ud: Any, level: int, _file: bytes, _line: int, msg_b: bytes) -> None:
        msg = msg_b.decode("utf-8", "replace") if msg_b else ""
        if level >= 2:
            _CAPTURED_ERRORS.append(msg)
        if not quiet and (level >= 1 or "gram" in msg.lower()):
            print(f"[rime:{level}] {msg}", file=sys.stderr)

    _LOG_KEEPALIVE = _log_handler
    lib = ctypes.CDLL("librime.so.1")
    lib.RimeSetLogHandler.argtypes = [_LOG_CB_TYPE, ctypes.c_void_p]
    lib.RimeSetLogHandler.restype = None
    lib.RimeSetLogHandler(_log_handler, None)
    lib.rime_get_api.restype = ctypes.POINTER(RimeApi)
    _RIME_LIB = lib
    _RIME_API = lib.rime_get_api().contents
    return _RIME_API


# ============================================================================
# Isolated /tmp Staging Workspace
# ============================================================================

class IsolatedStaging:
    """Manages an isolated `/tmp` staging copy of the Rime workspace."""

    def __init__(
        self,
        rime_dir: Path,
        shared_dir: Path,
        rebuild: bool = False,
        verbose: bool = False,
    ) -> None:
        self.rime_dir = rime_dir.resolve()
        self.shared_dir = shared_dir.resolve()
        self.rebuild = rebuild
        self.verbose = verbose
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="rime_wanxiang_bench_"))
        self.build_dir = self.tmp_dir / "build"
        self._cleaned = False
        atexit.register(self.cleanup)
        self._prepare()

    def _prepare(self) -> None:
        skip_names = {
            "build",
            "opencc",
            ".git",
            "sync",
            "user.yaml",
            "installation.yaml",
            "user.custom.dict.txt",
            "rime_sleet.common.yaml",
        }
        for item in self.rime_dir.iterdir():
            if item.name in skip_names or item.name.endswith(".userdb"):
                continue
            os.symlink(item, self.tmp_dir / item.name)

        # Copy rime_sleet.common.yaml so any deployer run stays isolated
        shutil.copy2(
            self.rime_dir / "rime_sleet.common.yaml",
            self.tmp_dir / "rime_sleet.common.yaml",
        )
        # Empty custom user dict (isolated from live personal history)
        (self.tmp_dir / "user.custom.dict.txt").write_text("", encoding="utf-8")

        # Isolated opencc directory (symlink individual files so OpenCC never writes into repo)
        opencc_dst = self.tmp_dir / "opencc"
        opencc_dst.mkdir(parents=True, exist_ok=True)
        for item in (self.rime_dir / "opencc").iterdir():
            os.symlink(item, opencc_dst / item.name)

        self.build_dir.mkdir(parents=True, exist_ok=True)

        if self.rebuild:
            if self.verbose:
                print(
                    f"[staging] Running rime_deployer --build in {self.tmp_dir} ...",
                    file=sys.stderr,
                )
            t0 = time.perf_counter()
            proc = subprocess.run(
                ["rime_deployer", "--build", str(self.tmp_dir), str(self.shared_dir)],
                capture_output=True,
                text=True,
            )
            dt = time.perf_counter() - t0
            if proc.returncode != 0:
                raise RuntimeError(
                    f"rime_deployer --build failed (rc={proc.returncode}):\n"
                    f"{proc.stdout}\n{proc.stderr}"
                )
            if self.verbose:
                print(f"[staging] rime_deployer --build completed in {dt:.1f}s", file=sys.stderr)
        else:
            src_build = self.rime_dir / "build"
            if not (src_build / "rime_sleet.table.bin").exists():
                raise RuntimeError(
                    f"{src_build / 'rime_sleet.table.bin'} missing; re-run with --rebuild"
                )
            for item in src_build.iterdir():
                if item.name.endswith(".userdb"):
                    continue
                dst = self.build_dir / item.name
                if item.name.endswith(".schema.yaml"):
                    shutil.copy2(item, dst)
                else:
                    os.symlink(item, dst)

        # Cache original compiled schema YAML contents for clean patching per experiment
        self._base_schemas: Dict[str, Dict[str, Any]] = {}
        for sid in SUPPORTED_SCHEMAS:
            spath = self.build_dir / f"{sid}.schema.yaml"
            with open(spath, "r", encoding="utf-8") as f:
                self._base_schemas[sid] = yaml.safe_load(f)

    def apply_params(self, params: Dict[str, Any]) -> None:
        """Write patched grammar/translator params into staging build/*.schema.yaml."""
        grammar_cfg = params.get("grammar", {})
        translator_cfg = params.get("translator", {})
        for sid, base_doc in self._base_schemas.items():
            doc = yaml.safe_load(yaml.safe_dump(base_doc, allow_unicode=True))
            if "grammar" not in doc:
                doc["grammar"] = {}
            for k, v in grammar_cfg.items():
                doc["grammar"][k] = v
            if "translator" not in doc:
                doc["translator"] = {}
            for k, v in translator_cfg.items():
                doc["translator"][k] = v
            spath = self.build_dir / f"{sid}.schema.yaml"
            with open(spath, "w", encoding="utf-8") as f:
                yaml.safe_dump(doc, f, allow_unicode=True, sort_keys=False)

    def make_traits(self) -> RimeTraits:
        traits = RimeTraits()
        traits.data_size = ctypes.sizeof(RimeTraits) - ctypes.sizeof(ctypes.c_int)
        traits.shared_data_dir = str(self.shared_dir).encode("utf-8")
        traits.user_data_dir = str(self.tmp_dir).encode("utf-8")
        traits.prebuilt_data_dir = str(self.build_dir).encode("utf-8")
        traits.staging_dir = str(self.build_dir).encode("utf-8")
        traits.distribution_name = b"RimeWanxiangBench"
        traits.distribution_code_name = b"rime_wanxiang_bench"
        traits.distribution_version = b"1.0"
        traits.app_name = b"rime.wanxiang_bench"
        traits.min_log_level = 2
        traits.log_dir = b""
        return traits

    def cleanup(self) -> None:
        if not self._cleaned and self.tmp_dir.exists():
            shutil.rmtree(self.tmp_dir, ignore_errors=True)
            self._cleaned = True

    def __enter__(self) -> "IsolatedStaging":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.cleanup()


# ============================================================================
# Metrics Helpers
# ============================================================================

def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
        prev = curr
    return prev[-1]


def char_accuracy(pred: str, gold: str) -> float:
    if not gold:
        return 1.0 if not pred else 0.0
    dist = levenshtein(pred, gold)
    denom = max(len(gold), len(pred))
    return max(0.0, 1.0 - dist / denom)


def percentile(values: Sequence[float], p: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return xs[int(k)]
    return xs[f] * (c - k) + xs[c] * (k - f)


def read_current_common_params(rime_dir: Path) -> Dict[str, Any]:
    with open(rime_dir / "rime_sleet.common.yaml", "r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    g = data.get("grammar", {})
    t = data.get("translator", {})
    return {
        "grammar": {
            "language": g.get("language", "wanxiang-lts-zh-hans"),
            "collocation_max_length": int(g.get("collocation_max_length", 5)),
            "collocation_min_length": int(g.get("collocation_min_length", 2)),
            "collocation_penalty": int(g.get("collocation_penalty", -12)),
            "non_collocation_penalty": int(g.get("non_collocation_penalty", -12)),
            "weak_collocation_penalty": int(g.get("weak_collocation_penalty", -24)),
            "rear_penalty": int(g.get("rear_penalty", -18)),
        },
        "translator": {
            "contextual_suggestions": bool(t.get("contextual_suggestions", False)),
            "max_homophones": int(t.get("max_homophones", 7)),
            "max_homographs": int(t.get("max_homographs", 7)),
            "initial_quality": float(t.get("initial_quality", 1.2)),
        },
    }


def load_opencc_s2t_converter(rime_dir: Path) -> Any:
    """Build exact SMTGTCL converter matching opencc/S2SMTGTCL.json (mmseg + phrases + chars)."""
    opencc_dir = rime_dir / "opencc"

    def load_tsv_map(filename: str) -> Dict[str, str]:
        m: Dict[str, str] = {}
        with open(opencc_dir / filename, "r", encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\r\n")
                if not line or "\t" not in line:
                    continue
                k, v = line.split("\t", 1)
                m[k] = v.split(" ")[0]
        return m

    phrases = load_tsv_map("SMTGTLPhrases.txt")
    chars = load_tsv_map("SMTGTLCharacters.txt")
    max_len = max((len(k) for k in phrases), default=1)

    def convert(text: str) -> str:
        out: List[str] = []
        i = 0
        n = len(text)
        while i < n:
            matched = False
            for l in range(min(max_len, n - i), 1, -1):
                sub = text[i : i + l]
                if sub in phrases:
                    out.append(phrases[sub])
                    i += l
                    matched = True
                    break
            if not matched:
                ch = text[i]
                out.append(chars.get(ch, ch))
                i += 1
        return "".join(out)

    return convert


# ============================================================================
# Benchmark Execution Engine
# ============================================================================

@dataclass
class SentenceResult:
    id: str
    category: str
    expected: str
    top1: str
    top3: List[str]
    exact_top1: bool
    exact_top3: bool
    char_acc: float
    domain_hits_top1: int
    domain_hits_top3: int
    domain_total: int
    latency_ms: float


@dataclass
class SchemaEvalSummary:
    config_name: str
    schema_id: str
    mode: str
    params: Dict[str, Any]
    total_sentences: int
    top1_exact_pct: float
    top3_exact_pct: float
    char_acc_pct: float
    domain_recall_top1_pct: float
    domain_recall_top3_pct: float
    latency_mean_ms: float
    latency_p50_ms: float
    latency_p95_ms: float
    per_category_top1_pct: Dict[str, float]
    per_category_char_pct: Dict[str, float]
    results: List[SentenceResult] = field(default_factory=list, repr=False)


def _get_top_candidates(api: RimeApi, sid: int, limit: int = 5) -> List[str]:
    ctx = RimeContext()
    ctx.data_size = ctypes.sizeof(RimeContext) - ctypes.sizeof(ctypes.c_int)
    cands: List[str] = []
    if api.get_context(sid, ctypes.byref(ctx)):
        n = min(ctx.menu.num_candidates, limit)
        for i in range(n):
            t = ctx.menu.candidates[i].text
            cands.append(t.decode("utf-8", "replace") if t else "")
        api.free_context(ctypes.byref(ctx))
    return cands


def _configure_session(api: RimeApi, sid: int, schema_id: str, trad_mode: bool) -> None:
    if not api.select_schema(sid, schema_id.encode("utf-8")):
        raise RuntimeError(f"Failed to select schema: {schema_id}")
    if trad_mode:
        api.set_option(sid, b"s", 0)
        api.set_option(sid, b"s2t", 1)
    else:
        api.set_option(sid, b"s2t", 0)
        api.set_option(sid, b"s", 1)
    api.set_option(sid, b"emoji", 0)
    api.set_option(sid, b"kaomoji", 0)
    api.set_option(sid, b"ascii_mode", 0)


def evaluate_config(
    staging: IsolatedStaging,
    config_name: str,
    params: Dict[str, Any],
    schemas: Sequence[str],
    dv_map: Dict[str, str],
    s2t_convert: Any,
    trad_mode: bool = False,
    quiet: bool = True,
) -> Dict[str, SchemaEvalSummary]:
    global _RIME_SETUP_DONE
    api = _get_rime_api(quiet=quiet)
    staging.apply_params(params)
    traits = staging.make_traits()
    if not _RIME_SETUP_DONE:
        api.setup(ctypes.byref(traits))
        _RIME_SETUP_DONE = True

    api.initialize(ctypes.byref(traits))
    summaries: Dict[str, SchemaEvalSummary] = {}
    try:
        for schema_id in schemas:
            sid = api.create_session()
            try:
                _configure_session(api, sid, schema_id, trad_mode=trad_mode)

                # Warmup (3 sentences) to stabilize mmapped page cache & Lua VM
                for item in CORPUS[:3]:
                    keys = encode_for_schema(item.pinyin_toned, schema_id, dv_map).encode("utf-8")
                    api.set_input(sid, keys)
                    _get_top_candidates(api, sid, limit=5)
                    api.clear_composition(sid)

                results: List[SentenceResult] = []
                for item in CORPUS:
                    keys = encode_for_schema(item.pinyin_toned, schema_id, dv_map).encode("utf-8")
                    expected = s2t_convert(item.expected_hans) if trad_mode else item.expected_hans
                    expected_terms = tuple(
                        s2t_convert(t) if trad_mode else t for t in item.domain_terms
                    )

                    t0 = time.perf_counter()
                    api.set_input(sid, keys)
                    cands = _get_top_candidates(api, sid, limit=5)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    api.clear_composition(sid)

                    top1 = cands[0] if cands else ""
                    top3 = cands[:3]
                    exact1 = (top1 == expected)
                    exact3 = (expected in top3)
                    cacc = char_accuracy(top1, expected)

                    d_tot = len(expected_terms)
                    d_hit1 = sum(1 for t in expected_terms if t in top1)
                    d_hit3 = sum(1 for t in expected_terms if any(t in c for c in top3))

                    results.append(SentenceResult(
                        id=item.id,
                        category=item.category,
                        expected=expected,
                        top1=top1,
                        top3=top3,
                        exact_top1=exact1,
                        exact_top3=exact3,
                        char_acc=cacc,
                        domain_hits_top1=d_hit1,
                        domain_hits_top3=d_hit3,
                        domain_total=d_tot,
                        latency_ms=dt_ms,
                    ))

                n = len(results)
                top1_pct = 100.0 * sum(1 for r in results if r.exact_top1) / n
                top3_pct = 100.0 * sum(1 for r in results if r.exact_top3) / n
                char_pct = 100.0 * sum(r.char_acc for r in results) / n
                d_tot_all = sum(r.domain_total for r in results)
                d_r1 = 100.0 * sum(r.domain_hits_top1 for r in results) / max(1, d_tot_all)
                d_r3 = 100.0 * sum(r.domain_hits_top3 for r in results) / max(1, d_tot_all)
                lats = [r.latency_ms for r in results]

                per_cat_top1: Dict[str, float] = {}
                per_cat_char: Dict[str, float] = {}
                for cat in CATEGORIES:
                    cr = [r for r in results if r.category == cat]
                    per_cat_top1[cat] = 100.0 * sum(1 for r in cr if r.exact_top1) / max(1, len(cr))
                    per_cat_char[cat] = 100.0 * sum(r.char_acc for r in cr) / max(1, len(cr))

                summaries[schema_id] = SchemaEvalSummary(
                    config_name=config_name,
                    schema_id=schema_id,
                    mode="trad" if trad_mode else "simp",
                    params=params,
                    total_sentences=n,
                    top1_exact_pct=top1_pct,
                    top3_exact_pct=top3_pct,
                    char_acc_pct=char_pct,
                    domain_recall_top1_pct=d_r1,
                    domain_recall_top3_pct=d_r3,
                    latency_mean_ms=statistics.mean(lats),
                    latency_p50_ms=percentile(lats, 50.0),
                    latency_p95_ms=percentile(lats, 95.0),
                    per_category_top1_pct=per_cat_top1,
                    per_category_char_pct=per_cat_char,
                    results=results,
                )
            finally:
                api.destroy_session(sid)
    finally:
        api.finalize()

    return summaries


def evaluate_contextual(
    staging: IsolatedStaging,
    base_params: Dict[str, Any],
    schema_id: str,
    dv_map: Dict[str, str],
    s2t_convert: Any,
    trad_mode: bool = False,
) -> Dict[bool, Dict[str, Any]]:
    """Compare contextual_suggestions: false vs true on continuation & unrelated pairs."""
    global _RIME_SETUP_DONE
    api = _get_rime_api(quiet=True)
    out: Dict[bool, Dict[str, Any]] = {}

    for ctx_flag in (False, True):
        params = yaml.safe_load(yaml.safe_dump(base_params))
        params["translator"]["contextual_suggestions"] = ctx_flag
        staging.apply_params(params)
        traits = staging.make_traits()
        if not _RIME_SETUP_DONE:
            api.setup(ctypes.byref(traits))
            _RIME_SETUP_DONE = True

        api.initialize(ctypes.byref(traits))
        details = []
        try:
            for pair in CONTEXTUAL_PAIRS:
                sid = api.create_session()
                try:
                    _configure_session(api, sid, schema_id, trad_mode=trad_mode)
                    k1 = encode_for_schema(pair.prior_pinyin, schema_id, dv_map).encode("utf-8")
                    api.set_input(sid, k1)
                    # Press space to confirm and record commit_history
                    api.process_key(sid, ord(" "), 0)
                    cm = RimeCommit()
                    cm.data_size = ctypes.sizeof(RimeCommit) - ctypes.sizeof(ctypes.c_int)
                    committed = ""
                    if api.get_commit(sid, ctypes.byref(cm)):
                        if cm.text:
                            committed = cm.text.decode("utf-8", "replace")
                        api.free_commit(ctypes.byref(cm))

                    k2 = encode_for_schema(pair.target_pinyin, schema_id, dv_map).encode("utf-8")
                    t0 = time.perf_counter()
                    api.set_input(sid, k2)
                    cands = _get_top_candidates(api, sid, limit=5)
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    api.clear_composition(sid)

                    expected = s2t_convert(pair.target_hans) if trad_mode else pair.target_hans
                    focus = s2t_convert(pair.focus_prefix) if trad_mode else pair.focus_prefix
                    top1 = cands[0] if cands else ""
                    details.append({
                        "id": pair.id,
                        "kind": pair.kind,
                        "committed_prior": committed,
                        "expected": expected,
                        "top1": top1,
                        "exact": top1 == expected,
                        "focus_hit": top1.startswith(focus) if focus else (top1 == expected),
                        "char_acc": char_accuracy(top1, expected),
                        "latency_ms": dt_ms,
                    })
                finally:
                    api.destroy_session(sid)
        finally:
            api.finalize()

        cont = [d for d in details if d["kind"] == "continuation"]
        unrel = [d for d in details if d["kind"] == "unrelated"]
        out[ctx_flag] = {
            "continuation_exact_pct": 100.0 * sum(d["exact"] for d in cont) / max(1, len(cont)),
            "continuation_focus_pct": 100.0 * sum(d["focus_hit"] for d in cont) / max(1, len(cont)),
            "continuation_char_pct": 100.0 * sum(d["char_acc"] for d in cont) / max(1, len(cont)),
            "unrelated_exact_pct": 100.0 * sum(d["exact"] for d in unrel) / max(1, len(unrel)),
            "unrelated_char_pct": 100.0 * sum(d["char_acc"] for d in unrel) / max(1, len(unrel)),
            "mean_ms": statistics.mean(d["latency_ms"] for d in details),
            "details": details,
        }
    return out


def check_translator_interactions(
    staging: IsolatedStaging,
    params: Dict[str, Any],
) -> List[Tuple[str, bool, str]]:
    """Verify translator/initial_quality does not break custom_phrase/date/lunar/calc/user_dict_set."""
    global _RIME_SETUP_DONE
    api = _get_rime_api(quiet=True)

    # Temporarily place a synthetic custom entry in staging's isolated user.custom.dict.txt
    ucd = staging.tmp_dir / "user.custom.dict.txt"
    prev_ucd = ucd.read_text(encoding="utf-8")
    ucd.write_text(
        "# Rime table\n#@/db_name\tuser.custom.dict.txt\n#@/db_type\ttabledb\n"
        "冻雨自造测试词\tdong yu zi zao ce shi ci\t100\n",
        encoding="utf-8",
    )

    staging.apply_params(params)
    traits = staging.make_traits()
    if not _RIME_SETUP_DONE:
        api.setup(ctypes.byref(traits))
        _RIME_SETUP_DONE = True

    checks: List[Tuple[str, bool, str]] = []
    api.initialize(ctypes.byref(traits))
    try:
        sid = api.create_session()
        try:
            _configure_session(api, sid, "rime_sleet", trad_mode=False)

            def probe(seq: str) -> List[str]:
                api.set_input(sid, seq.encode("utf-8"))
                c = _get_top_candidates(api, sid, limit=7)
                api.clear_composition(sid)
                return c

            # 1. date_translator (`date` -> YYYY-MM-DD in top 1)
            c_date = probe("date")
            ok_date = bool(c_date and re.match(r"^\d{4}-\d{2}-\d{2}$", c_date[0]))
            checks.append(("date_translator (date)", ok_date, f"top3={c_date[:3]}"))

            # 2. lunar (`lunar` -> Chinese lunar date in top 1)
            c_lunar = probe("lunar")
            ok_lunar = bool(c_lunar and ("年" in c_lunar[0] or "月" in c_lunar[0]))
            checks.append(("lunar (lunar)", ok_lunar, f"top3={c_lunar[:3]}"))

            # 3. custom_phrase (`m` has 呣/呒 in custom_phrase.txt, pinned behind 吗/嘛 in rime_sleet;
            #    check `hm` has 噷 in top 2 behind pinned 后面)
            c_hm = probe("hm")
            ok_cp = ("噷" in c_hm[:3])
            checks.append(("custom_phrase (hm -> 噷)", ok_cp, f"top3={c_hm[:3]}"))

            # 4. super_calculator (`cC1+2` -> `3` or `1+2=3`)
            c_calc = probe("cC1+2")
            ok_calc = any("3" in x for x in c_calc[:3])
            checks.append(("super_calculator (cC1+2)", ok_calc, f"top3={c_calc[:3]}"))

            # 5. Normal word not overridden by user_dict_set (`zhongguo` -> 中国)
            c_zg = probe("zhongguo")
            ok_zg = bool(c_zg and c_zg[0] == "中国")
            checks.append(("translator priority (zhongguo -> 中国)", ok_zg, f"top3={c_zg[:3]}"))
        finally:
            api.destroy_session(sid)
    finally:
        api.finalize()
        ucd.write_text(prev_ucd, encoding="utf-8")

    return checks


# ============================================================================
# Reporting & CLI
# ============================================================================

def composite_score(s: SchemaEvalSummary) -> float:
    """Balanced diagnostic score (all raw metrics are always printed alongside)."""
    return (
        0.40 * s.top1_exact_pct
        + 0.25 * s.char_acc_pct
        + 0.20 * s.domain_recall_top1_pct
        + 0.15 * s.per_category_top1_pct.get("homophone", 0.0)
    )


def print_summary_table(rows: Sequence[SchemaEvalSummary]) -> None:
    hdr = (
        f"{'Config':<26} {'Schema':<27} {'Top1%':>6} {'Top3%':>6} {'Char%':>6} "
        f"{'Dom@1':>6} {'Dom@3':>6} | {'Day':>5} {'Prs':>5} {'Hom':>5} {'Lit':>5} {'ACG':>5} {'Shr':>5} | "
        f"{'Mean':>6} {'P95':>6} {'Score':>6}"
    )
    print(hdr)
    print("-" * len(hdr))
    for s in rows:
        pc = s.per_category_top1_pct
        print(
            f"{s.config_name:<26} {s.schema_id:<27} "
            f"{s.top1_exact_pct:6.2f} {s.top3_exact_pct:6.2f} {s.char_acc_pct:6.2f} "
            f"{s.domain_recall_top1_pct:6.2f} {s.domain_recall_top3_pct:6.2f} | "
            f"{pc['daily']:5.1f} {pc['prose']:5.1f} {pc['homophone']:5.1f} "
            f"{pc['literary']:5.1f} {pc['domain_acg']:5.1f} {pc['short_rare']:5.1f} | "
            f"{s.latency_mean_ms:5.2f}ms {s.latency_p95_ms:5.2f}ms {composite_score(s):6.2f}"
        )


def print_diffs(base: SchemaEvalSummary, cand: SchemaEvalSummary) -> None:
    improved = []
    regressed = []
    changed_both_wrong = []
    for rb, rc in zip(base.results, cand.results):
        if rb.top1 == rc.top1:
            continue
        if (not rb.exact_top1) and rc.exact_top1:
            improved.append((rb, rc))
        elif rb.exact_top1 and (not rc.exact_top1):
            regressed.append((rb, rc))
        else:
            changed_both_wrong.append((rb, rc))

    print(f"\n=== Diff [{base.config_name}] -> [{cand.config_name}] on {base.schema_id} ===")
    print(f"Exact-match improved: +{len(improved)} | Regressed: -{len(regressed)} | Both non-exact changed: {len(changed_both_wrong)}")
    if improved:
        print("  IMPROVED:")
        for rb, rc in improved:
            print(f"    [{rb.id}] {rb.top1}  ==>  {rc.top1}")
    if regressed:
        print("  REGRESSED:")
        for rb, rc in regressed:
            print(f"    [{rb.id}] {rb.top1}  ==>  {rc.top1}  (expected: {rb.expected})")
    if changed_both_wrong:
        print("  CHANGED (neither exact):")
        for rb, rc in changed_both_wrong[:15]:
            print(
                f"    [{rb.id}] char {rb.char_acc*100:.1f}%->{rc.char_acc*100:.1f}%: "
                f"{rb.top1}  ==>  {rc.top1}  (exp: {rb.expected})"
            )


def apply_cli_overrides(params: Dict[str, Any], overrides: Sequence[str]) -> Dict[str, Any]:
    out = yaml.safe_load(yaml.safe_dump(params))
    for ov in overrides:
        if "=" not in ov:
            raise ValueError(f"Invalid --override {ov!r}; expected section.key=value")
        kpath, raw_v = ov.split("=", 1)
        if "." not in kpath:
            raise ValueError(f"Invalid --override key {kpath!r}; expected grammar.X or translator.X")
        sec, key = kpath.split(".", 1)
        if raw_v.lower() in ("true", "false"):
            val: Any = raw_v.lower() == "true"
        else:
            try:
                val = int(raw_v)
            except ValueError:
                try:
                    val = float(raw_v)
                except ValueError:
                    val = raw_v
        out.setdefault(sec, {})[key] = val
    return out


def verify_corpus(rime_dir: Path, dv_map: Dict[str, str], s2t_convert: Any) -> int:
    print(f"Verifying {len(CORPUS)} main sentences + {len(CONTEXTUAL_PAIRS)} contextual pairs...")
    cat_counts: Dict[str, int] = {c: 0 for c in CATEGORIES}
    errors = 0
    for item in CORPUS:
        cat_counts[item.category] += 1
        syls = split_toned_syllables(item.pinyin_toned)
        if len(syls) != len(item.expected_hans):
            print(f"  [ERROR] {item.id}: len(syls)={len(syls)} != len(hans)={len(item.expected_hans)}")
            errors += 1
        hant = s2t_convert(item.expected_hans)
        if len(hant) != len(item.expected_hans):
            print(f"  [ERROR] {item.id}: s2t length mismatch {len(hant)} != {len(item.expected_hans)}")
            errors += 1
        for sid in SUPPORTED_SCHEMAS:
            try:
                code = encode_for_schema(item.pinyin_toned, sid, dv_map)
                if not code:
                    raise ValueError("empty code")
            except Exception as e:
                print(f"  [ERROR] {item.id} ({sid}): {e}")
                errors += 1
        for term in item.domain_terms:
            if term not in item.expected_hans:
                print(f"  [ERROR] {item.id}: domain_term {term!r} not in expected_hans")
                errors += 1

    for pair in CONTEXTUAL_PAIRS:
        for label, text, py in (("prior", pair.prior_hans, pair.prior_pinyin), ("target", pair.target_hans, pair.target_pinyin)):
            syls = split_toned_syllables(py)
            if len(syls) != len(text):
                print(f"  [ERROR] {pair.id}.{label}: len(syls)={len(syls)} != len(hans)={len(text)}")
                errors += 1
            for sid in SUPPORTED_SCHEMAS:
                try:
                    encode_for_schema(py, sid, dv_map)
                except Exception as e:
                    print(f"  [ERROR] {pair.id}.{label} ({sid}): {e}")
                    errors += 1

    print("Category distribution:", cat_counts)
    print(f"Total domain terms tracked: {sum(len(x.domain_terms) for x in CORPUS)}")
    if errors == 0:
        print("Corpus verification PASSED (0 errors).")
        return 0
    print(f"Corpus verification FAILED ({errors} errors).")
    return 1


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Benchmark & tune Wanxiang grammar parameters for rime_sleet.")
    p.add_argument("--rime-dir", type=Path, default=DEFAULT_RIME_DIR)
    p.add_argument("--shared-dir", type=Path, default=DEFAULT_SHARED_DIR)
    p.add_argument(
        "--schemas",
        default="rime_sleet",
        help="Comma-separated schema IDs (default: rime_sleet; or all: rime_sleet,rime_sleet_flypy,rime_sleet_dv_toned_ordered)",
    )
    p.add_argument(
        "--preset",
        default="current",
        help="Preset name ('current', 'all-presets', 'compare-baseline', or any key in PRESETS)",
    )
    p.add_argument("--override", action="append", default=[], help="Override param: grammar.X=V or translator.X=V")
    p.add_argument("--mode", choices=("simp", "trad", "both"), default="simp")
    p.add_argument("--rebuild", action="store_true", help="Run rime_deployer --build inside isolated /tmp staging")
    p.add_argument("--contextual", action="store_true", help="Benchmark contextual_suggestions false vs true")
    p.add_argument("--check-translators", action="store_true", help="Check initial_quality translator interactions")
    p.add_argument("--verify-corpus", action="store_true", help="Validate corpus tones and encoders without running Rime")
    p.add_argument("--show-diffs", action="store_true", help="Print sentence-level improvements & regressions vs first config")
    p.add_argument("--show-failures", action="store_true", help="Print all non-exact sentences for the evaluated config")
    p.add_argument("--json-out", type=Path, default=None, help="Save structured results to JSON")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    dv_map = load_dv_toned_map(args.rime_dir)
    s2t_convert = load_opencc_s2t_converter(args.rime_dir)

    if args.verify_corpus:
        return verify_corpus(args.rime_dir, dv_map, s2t_convert)

    schemas = [s.strip() for s in args.schemas.split(",") if s.strip()]
    for s in schemas:
        if s not in SUPPORTED_SCHEMAS:
            raise SystemExit(f"Unsupported schema {s!r}; choose from {SUPPORTED_SCHEMAS}")

    current_params = read_current_common_params(args.rime_dir)
    configs: List[Tuple[str, Dict[str, Any]]] = []

    if args.preset == "current":
        cfg = apply_cli_overrides(current_params, args.override)
        configs.append(("current", cfg))
    elif args.preset == "compare-baseline":
        configs.append(("baseline", BASELINE_PARAMS))
        configs.append(("current", apply_cli_overrides(current_params, args.override)))
    elif args.preset == "all-presets":
        for name, cfg in PRESETS.items():
            configs.append((name, apply_cli_overrides(cfg, args.override)))
    elif args.preset in PRESETS:
        configs.append((args.preset, apply_cli_overrides(PRESETS[args.preset], args.override)))
    else:
        raise SystemExit(f"Unknown preset {args.preset!r}. Available: current, compare-baseline, all-presets, {', '.join(PRESETS)}")

    modes = [False, True] if args.mode == "both" else [args.mode == "trad"]
    all_rows: List[SchemaEvalSummary] = []
    json_payload: Dict[str, Any] = {"runs": [], "contextual": None, "translator_checks": None}

    with IsolatedStaging(args.rime_dir, args.shared_dir, rebuild=args.rebuild, verbose=args.verbose) as staging:
        for trad_mode in modes:
            mode_label = "trad (s2t/SMTGTCL)" if trad_mode else "simp (s)"
            print(f"\n=== Wanxiang Grammar Benchmark [{mode_label}] (N={len(CORPUS)}) ===")
            mode_rows: List[SchemaEvalSummary] = []
            by_cfg_schema: Dict[Tuple[str, str], SchemaEvalSummary] = {}

            for cfg_name, params in configs:
                res_map = evaluate_config(
                    staging,
                    cfg_name,
                    params,
                    schemas,
                    dv_map,
                    s2t_convert,
                    trad_mode=trad_mode,
                    quiet=not args.verbose,
                )
                for sid in schemas:
                    s = res_map[sid]
                    mode_rows.append(s)
                    all_rows.append(s)
                    by_cfg_schema[(cfg_name, sid)] = s
                    json_payload["runs"].append({
                        "config_name": s.config_name,
                        "schema_id": s.schema_id,
                        "mode": s.mode,
                        "params": s.params,
                        "top1_exact_pct": s.top1_exact_pct,
                        "top3_exact_pct": s.top3_exact_pct,
                        "char_acc_pct": s.char_acc_pct,
                        "domain_recall_top1_pct": s.domain_recall_top1_pct,
                        "domain_recall_top3_pct": s.domain_recall_top3_pct,
                        "latency_mean_ms": s.latency_mean_ms,
                        "latency_p50_ms": s.latency_p50_ms,
                        "latency_p95_ms": s.latency_p95_ms,
                        "per_category_top1_pct": s.per_category_top1_pct,
                        "per_category_char_pct": s.per_category_char_pct,
                        "composite_score": composite_score(s),
                    })

            print_summary_table(mode_rows)

            if args.show_diffs and len(configs) >= 2:
                base_name = configs[0][0]
                for cfg_name, _ in configs[1:]:
                    for sid in schemas:
                        print_diffs(by_cfg_schema[(base_name, sid)], by_cfg_schema[(cfg_name, sid)])

            if args.show_failures:
                for s in mode_rows:
                    fails = [r for r in s.results if not r.exact_top1]
                    print(f"\n--- Non-exact ({len(fails)}/{s.total_sentences}) for {s.config_name} / {s.schema_id} ---")
                    for r in fails:
                        print(f"  [{r.id}] exp={r.expected} | top1={r.top1} | top3={r.top3}")

        if args.contextual:
            ctx_cfg_name, ctx_params = configs[-1]
            print(f"\n=== Contextual Suggestions Benchmark ({ctx_cfg_name}, {schemas[0]}) ===")
            ctx_res = {}
            for trad_mode in ([False, True] if args.mode == "both" else [args.mode == "trad"]):
                ml = "trad" if trad_mode else "simp"
                r = evaluate_contextual(staging, ctx_params, schemas[0], dv_map, s2t_convert, trad_mode=trad_mode)
                ctx_res[ml] = r
                for flag in (False, True):
                    d = r[flag]
                    print(
                        f"  [{ml}] contextual_suggestions={str(flag):<5} | "
                        f"cont_exact={d['continuation_exact_pct']:5.1f}% "
                        f"cont_focus={d['continuation_focus_pct']:5.1f}% "
                        f"cont_char={d['continuation_char_pct']:5.1f}% | "
                        f"unrel_exact={d['unrelated_exact_pct']:5.1f}% "
                        f"unrel_char={d['unrelated_char_pct']:5.1f}% | "
                        f"mean={d['mean_ms']:.2f}ms"
                    )
            json_payload["contextual"] = ctx_res

        if args.check_translators:
            chk_name, chk_params = configs[-1]
            print(f"\n=== Translator Interaction Checks ({chk_name}, initial_quality={chk_params['translator']['initial_quality']}) ===")
            checks = check_translator_interactions(staging, chk_params)
            json_payload["translator_checks"] = [
                {"name": n, "ok": ok, "info": info} for n, ok, info in checks
            ]
            for name, ok, info in checks:
                print(f"  [{'PASS' if ok else 'FAIL'}] {name}: {info}")
            if not all(ok for _, ok, _ in checks):
                return 2

    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
