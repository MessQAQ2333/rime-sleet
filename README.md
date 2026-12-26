# 凍雨拼音

凍雨拼音, 一款基于[霚凇拼音](https://github.com/iDvel/rime-ice), 整合[洋蔥注音](https://github.com/oniondelta/Onion_Rime_Files)和[萬象拼音](https://github.com/amzxyz/rime_wanxiang)部分功能修改而來的自用拼音方案.

## 與霚凇拼音的不同

- 原方案中僅保留 26 鍵全拼與小鶴雙拼方案, 另新增適用于 Dvorak 鍵盤佈局的八景系列雙拼/龍碼方案 (預設啓用四套有零聲母方案).
- 新增詞庫
  - 多音, 錯音詞庫
  - 維基百科, 維基詞典
  - 萌娘百科
  - 自定義詞庫 (自製)
  - 東方 Project (自製)
  - Minecraft (自製)
  - Pokémon (自製)
  - 詩詞
  - 數學 (自製, WIP)
  - 經濟學 (自製, WIP)
- 所有詞庫均統一標註聲調, 無調方案自動去調.
- 附自動維護腳本.
- 默認關閉自動調頻, 改爲使用手動調頻與自造詞庫.
- 新增[萬象語灋模型](https://github.com/amzxyz/rime-wanxiang-data)並鍼對性調優.
- 新增 OpenCC 轉換
  - 顏文字
- 移除挂接方案
  - melt_eng (中英混輸方案)
- 新增挂接方案
  - cangjie5 (倉頡反査)
  - easy_en (英漢詞典)
  - jaroomaji.kana (假名輸入)

## 功能觸發前綴說朙

| 功能           | 全拼                                                                        | 雙拼                    | 說明與範例                                                                                                                                   |
| ------------ | ------------------------------------------------------------------------- | --------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| 符號輸入         | `v<代碼>`                                                                   | `V<代碼>`               | 載入 `symbols_v.yaml` / `symbols_caps_v.yaml`, 搭配 `v_filter` 單字符優先                                                                        |
| 部件拆字反查       | `u<部件>`                                                                   | `U<部件>`               | 查字回顯拼音並標註 Unicode 17.0 擴展區塊 (如 `uhuo'huo'huo` → `焱`), 結尾可接 `'` 閉合; 小鶴方案使用小鶴雙拼拆字                                                         |
| 倉頡五代反查       | `U<倉頡碼>`                                                                  | `UU<倉頡碼>`             | 以倉頡五代碼反查字詞與拼音, 結尾可接 `'` 閉合                                                                                                              |
| 後置輔碼與聲調篩選    | `<拼音>` + `` ` ``                                                          | `<雙拼>` + `` ` ``      | 由 `wanxiang.super_lookup` 驅動, 支援同時以**部件拆字、倉頡碼、數字聲調** (`` `7 `` 陰平 / `` `8 `` 陽平 / `` `9 `` 上聲 / `` `0 `` 去聲與輕聲) 即時篩選, 相容簡繁雙匹配, 無果自動聲調回退 |
| 英文詞典＋英漢反查    | `i<英文>`                                                                   | `I<英文>`               | 支援洋蔥後綴轉換: `;` 開頭大寫,  `;;` 全大寫,  `;/` 全小寫,  `;'` 間隔後大寫 (例：`ihello;` → `Hello`), `super_comment` 自動截斷超長英漢釋義 (上限 60 字元/3 行)                |
| 日文假名輸入       | `I<羅馬字>`                                                                  | `II<羅馬字>`             | 末尾加 `//` 觸發洋蔥 `convert_japan_filter`, 一次提供羅馬字, 全形羅馬字, 半形片假名, 片假名, 平假名五種格式 (例: `Ikonnichiha//`)                                          |
| 手動自造詞        | `u+<拼音>`                                                                  | `u+<雙拼>`              | 寫入獨立用戶詞典 `user.custom.dict` (平時由 `user_dict_set` 讀取但不自動寫入)                                                                              |
| 超級計算器        | `cC<式子>`                                                                  | `cC<式子>`              | 由 `wanxiang.super_calculator` 提供, 支援四則, 三角/對數, 方程求解, 質因數分解, 單位換算 (`cCu100,cm,m`), 進位轉換 (`cCjzzhFF,16,10`) 等                             |
| 農曆與節氣        | `lunar` / `NYYYYMMDD`                                                     | `lunar` / `NYYYYMMDD` | 基於 GB/T 33661-2017 與 `lua/lunar.db`, 支援 1900–2100 年 (例: `N20260101`)                                                                    |
| 日期與時間        | `date` / `time` / `week` / `datetime` / `timestamp` / `datezh` / `dateen` | 同左                    | 輸出標準日期, 時段時間, 星期, ISO 8601, Unix 時間戳與中英文日期格式                                                                                            |
| 數字／金額大小寫     | `R<數字>`                                                                   | `R<數字>`               | 轉換為中文數字大小寫與人民幣大寫金額 (例: `R1234.56`)                                                                                                      |
| Unicode 碼點輸入 | `U+<十六進位>`                                                                | `U+<十六進位>`            | 依碼點直接輸入字符並展開後續 16 碼位 (例: `U+62fc` → `拼`), 內建代理區與超限保護                                                                                    |

## `rime-schema-compare` 評測表現

以下數據使用萬象評測框架 [`amzxyz/rime-wanxiang-data`](https://github.com/amzxyz/rime-wanxiang-data) (`tools/benchmark/rime-schema-compare`), 在 Arch Linux `librime 1.19.0` 隔離環境中執行官方 5 語料 `news`、`novel`、`prose`、`tech`、`test`，合計 **246 句 / 2,772 字** 得出: 

| 方案                                      |  整句正確率 |      命中句數 |      文字正確率 |  平均單句延遲 | 碼長（鍵/字） |
| --------------------------------------- | -----: | --------: | ---------: | ------: | ------: |
| 八景詩齋 (龍)                                | 80.08% | 197 / 246 |     96.86% | 0.71 ms |   2.000 |
| 八景梅雪 (龍)                                | 79.67% | 196 / 246 | **97.04%** | 0.73 ms |   2.000 |
| 小鶴雙拼                                    | 76.83% | 189 / 246 |     95.60% | 1.75 ms |   2.000 |
| 八景河圖                                    | 76.83% | 189 / 246 |     95.60% | 1.06 ms |   2.000 |
| 八景星輝                                    | 76.83% | 189 / 246 |     95.60% | 0.84 ms |   2.000 |
| 全拼                                      | 76.42% | 188 / 246 |     95.49% | 5.45 ms |   2.983 |
| 對照：全拼 (關閉語法模型)                          | 58.13% | 143 / 246 |     91.49% |       — |   2.983 |
| 對照：八景詩齋 (關閉語法模型)                        | 60.16% | 148 / 246 |     92.86% |       — |   2.000 |
| 參考：`rime_wubi_sentens_wubi86_with_gram` | 69.92% | 172 / 246 |     95.85% |       — |       — |
| 參考: `rime_frost_with_gram`              | 68.70% | 169 / 246 |     94.91% |       — |       — |
| 參考: `rime_wanxiang_with_gram`           | 66.67% | 164 / 246 |     94.84% |       — |       — |
| 參考: `rime_ice_with_gram`                | 64.23% | 158 / 246 |     94.23% |       — |       — |

## 自動維護腳本（`scripts/`）

### 總控更新腳本: `scripts/update_rime.py`

```bash
# 預覽全部外部詞庫、聲調標註、倉頡清洗、錯音清洗與語法模型更新 (不寫入檔案)
./scripts/update_rime.py --all --dry-run

# 執行完整外部同步並於完成後自動呼叫 rime_deployer 部署
./scripts/update_rime.py --all --deploy

# 僅更新指定上游 (可任意組合)
./scripts/update_rime.py --frost --cell --wanxiang-dicts --gram
./scripts/update_rime.py --zhwiki --moe --radical --onion-dicts --jaroomaji --kaomoji
./scripts/update_rime.py --cangjie --clean-cuoyin --tone-local --offline
```

旗標說明：
- `--all`: 執行全部外部詞庫同步 (白霜核心 + 細胞, 萬象三詞庫, 維基百科/詞典, 萌娘百科, 部件拆字, 洋蔥英漢/空格, 日文假名, 顏文字), 本地詞庫聲調標註, 倉頡清洗, 錯音清洗與萬象語法模型更新.
- `--clean-cuoyin`: 獨立呼叫 `scripts/cuoyin_cleaner.py` 清洗 `dicts/cuoyin.dict.yaml` (支援 `--offline` 離線執行, 亦于 `--wanxiang-dicts` 與 `--all` 中自動觸發).
- `--scrape-touhou` / `--scrape-minecraft` / `--scrape-pokemon` / `--scrape-all`: 執行特定 Wiki 爬蟲 (與 `--all` 分離，避免頻繁對 Wiki 站點發起大量請求).
- `--dry-run` / `--force` / `--offline` / `--deploy`: 分別對應僅預覽不落盤, 無視快取強制重抓, 僅用 `scripts/.cache/` 離線建構, 以及更新後自動執行 `rime_deployer --build`.

### 專責工具腳本

| 腳本                              | 用途                                                                                                                                                                       |
| ------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `scripts/tone_annotator.py`     | 分層 Unicode 聲調標註引擎: 整合精確詞組查表, 最大覆蓋 DP 子詞分詞, 高頻單字查表與單字多音展開, 並強制校驗去調回環一致性                                                                                                   |
| `scripts/cangjie_cleaner.py`    | 採明確非漢字 Unicode 區塊黑名單清洗 `cangjie5.dict.yaml` (可選同步上游), 確保 CJKV 擴展 A–J 及未來平面漢字不被誤刪                                                                                         |
| `scripts/cuoyin_cleaner.py`     | 純標準庫清洗 `dicts/cuoyin.dict.yaml`, 過濾分類/來源/網路語等非讀音標籤與無注音純錯字 (預設 198 → 185 條), 支援 `--dry-run`, `--in-place`, `--report`, `--keep-typo-corrections`, `--json`, `--self-test` |
| `scripts/kaomoji_opencc.py`     | 自 `aoguai/rime_kaomoji_dict` 生成 `opencc/kaomoji.{txt,json}                                                                                                               |
| `scripts/scrape_touhou.py`      | 抓取 THBWiki 生成 `dicts/touhou.dict.yaml` (官方 + 精選同人) 與 `dicts/touhou_full.dict.yaml` (未篩選全量存檔), 支援 `--dry-run` / `--force` / `--offline`                                   |
| `scripts/scrape_minecraft.py`   | 抓取 `zh.minecraft.wiki` 生成 `dicts/minecraft.dict.yaml`                                                                                                                    |
| `scripts/scrape_pokemon.py`     | 抓取 `wiki.52poke.com` 生成 `dicts/pokemon.dict.yaml`                                                                                                                        |
| `scripts/benchmark_wanxiang.py` | 於隔離 `/tmp` 沙盒直接呼叫 `librime.so.1` 執行多方案語法模型評測與調參（如 `--preset current` / `--preset compare-baseline` / `--schemas` / `--mode both`）                                        |

## 後續計劃

- 暫無

## 注意事項

- 本方案預設之 `繁` (`S2SMTGTCL.json`) 與 `䋣` (`S2SMTGTC.json`) 係依作者個人偏好維護, 不符合任何地區標準. 如需規範地區字形, 可透過方案選單切換至 `臺` (臺灣正體), `日` (日本新字體) 或 `简` (简体).

## 特別感謝

- **基本框架與核心配置**: [iDvel/rime-ice](https://github.com/iDvel/rime-ice)
- **核心詞庫**: [gaboolic/rime-frost](https://github.com/gaboolic/rime-frost)
- **萬象詞庫, 組件, 語法模型與評測**: [amzxyz/rime_wanxiang](https://github.com/amzxyz/rime_wanxiang), [amzxyz/rime-wanxiang-data](https://github.com/amzxyz/rime-wanxiang-data), [amzxyz/RIME-LMDG](https://github.com/amzxyz/RIME-LMDG)
- **英漢詞庫**: [BlindingDark/rime-easy-en](https://github.com/BlindingDark/rime-easy-en), [oniondelta/Onion_Rime_Files](https://github.com/oniondelta/Onion_Rime_Files)
- **部件拆字與倉頡反査**: [mirtlecn/rime-radical-pinyin](https://github.com/mirtlecn/rime-radical-pinyin), [Fitzgerald-Porthmouth-Koenigsegg/Cangjie5_Integration](https://github.com/Fitzgerald-Porthmouth-Koenigsegg/Cangjie5_Integration)
- **假名與工具腳本**: [BlindingDark/rime-lua-select-character](https://github.com/BlindingDark/rime-lua-select-character), [lazyfoxchan/rime-jaroomaji](https://github.com/lazyfoxchan/rime-jaroomaji)
- **百科與顏文字詞庫**: [felixonmars/fcitx5-pinyin-zhwiki](https://github.com/felixonmars/fcitx5-pinyin-zhwiki), [suiginko/moetype](https://github.com/suiginko/moetype), [aoguai/rime_kaomoji_dict](https://github.com/aoguai/rime_kaomoji_dict)
- **專題與曆法資料來源**: [THBWiki](https://thwiki.cc), [Minecraft 中文 Wiki](https://zh.minecraft.wiki), [神奇寶貝百科](https://wiki.52poke.com), 香港天文台（農曆基準數據）

## AI 使用說朙 (兼致謝)

本方案在優化, 調整, 兼容, 除錯等方面大量使用了 `Gemini-4-Neon`. 八景系列雙拼/龍碼由 `GPT-6.3-Astra` 設計並取名 (註: 名字中有 `GPT-6.3-Astra` 的小巧思). AI 完成的部分沒有全部經過人工審査.

---

## 授權協議

本專案整體依據 [GNU General Public License v3.0](LICENSE) 授權；所整合之第三方詞庫、OpenCC 資料表與 Lua 組件均保留其原始著作權並遵循原上游授權協議。
