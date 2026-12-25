-- 超级注释与安全截断滤镜（改编自 amzxyz/rime_wanxiang lua/wanxiang/super_comment_preedit.lua）
-- 专为 rime_sleet 系列方案定制：
--   1. 不对常规 abc 候选滥用/刷屏原始拼音或辅助码注释（rime_sleet 不使用万象形码辅助码）。
--   2. 保留并格式化 dicts/cuoyin.dict.yaml 错音错字提示（同时支持简体与 s2t 繁体模式，无需开启 spelling_hints）。
--   3. 为 radical_lookup / cangjie_lookup 保留拼音反查注释并附加 Unicode 17.0 区块标注（含扩 J）。
--   4. 为 easy_en（eng_chi 反查）与全部候选提供 UTF-8 安全的超长注释截断与行数上限保护，根治 eng_chi 超长注释崩溃。
--   5. 支持可选的 tone_hint / toneless_hint / tone_display / full_pinyin 开关。

local wanxiang = require("wanxiang/wanxiang")

local COMMENT_CLEAR = 0
local COMMENT_TONE = 1
local COMMENT_TONELESS = 2

local TONE_MAP = {
    ["ā"] = "a", ["á"] = "a", ["ǎ"] = "a", ["à"] = "a",
    ["ē"] = "e", ["é"] = "e", ["ě"] = "e", ["è"] = "e",
    ["ī"] = "i", ["í"] = "i", ["ǐ"] = "i", ["ì"] = "i",
    ["ō"] = "o", ["ó"] = "o", ["ǒ"] = "o", ["ò"] = "o",
    ["ū"] = "u", ["ú"] = "u", ["ǔ"] = "u", ["ù"] = "u",
    ["ǖ"] = "ü", ["ǘ"] = "ü", ["ǚ"] = "ü", ["ǜ"] = "ü",
    ["ń"] = "en", ["ň"] = "en", ["ǹ"] = "en",
    ["ḿ"] = "m", ["m̀"] = "m",
}

local PRESERVE_CAND_TYPES = {
    shijian = true,
    compose = true,
    super_sym = true,
    super_emoji = true,
    random_tools = true,
    url = true,
    version = true,
    lunar = true,
    number = true,
    unicode = true,
    calculator = true,
    punct = true,
    simp_en = true,
    simp_jp = true,
    simp_semicolon = true,
    simp_colon = true,
    simp_apostrophe = true,
}

local function remove_pinyin_tone(s)
    if not s or s == "" then return "" end
    local result = {}
    for uchar in s:gmatch("[%z\1-\127\194-\244][\128-\191]*") do
        result[#result + 1] = TONE_MAP[uchar] or uchar
    end
    return table.concat(result)
end

local function normalize_toneless_key(s)
    if not s or s == "" then return "" end
    local plain = remove_pinyin_tone(s):lower()
    plain = plain:gsub("ü", "v")
    plain = plain:gsub("[%s']+", "")
    return plain
end

local function escape_pattern_class(s)
    return (s:gsub("([%%%^%[%]%-])", "%%%1"))
end

local function escape_pattern_literal(s)
    return (s:gsub("([^%w])", "%%%1"))
end

local function normalize_comment_delimiter(comment, delimiter_pattern)
    if not delimiter_pattern or not comment or comment == "" then return comment end
    return (comment:gsub(delimiter_pattern, " "))
end

local function utf8_within(text, limit)
    if not text or text == "" then return true end
    if not limit or limit < 1 then return false end
    local pos = utf8.offset(text, limit + 1)
    return not pos or pos > #text
end

local function utf8_prefix(text, n)
    if not text or text == "" or not n or n <= 0 then return "" end
    local next_pos = utf8.offset(text, n + 1)
    if next_pos then
        return text:sub(1, next_pos - 1)
    end
    return text
end

-- 安全截断超长注释（UTF-8 字符边界 + 行数上限），避免 eng_chi 等长释义引发前端崩溃或溢出。
local function truncate_comment(comment, max_chars, max_lines, suffix)
    if not comment or comment == "" then
        return ""
    end

    local do_chars = max_chars and max_chars > 0
    local do_lines = max_lines and max_lines > 0
    if not do_chars and not do_lines then
        return comment
    end

    suffix = suffix or "…"
    local truncated = false
    local text = comment

    -- 清理 eng_chi 释义首部的纯空白换行及连续超长缩进空格，节省有效展示空间
    if text:find("\n", 1, true) then
        local lines = {}
        local raw_lines = {}
        local pos = 1
        while true do
            local nl = text:find("\n", pos, true)
            if nl then
                raw_lines[#raw_lines + 1] = text:sub(pos, nl - 1)
                pos = nl + 1
            else
                raw_lines[#raw_lines + 1] = text:sub(pos)
                break
            end
        end

        for i = 1, #raw_lines do
            local cleaned = raw_lines[i]:gsub("^%s+", ""):gsub("%s+$", ""):gsub("%s%s+", " ")
            if cleaned ~= "" then
                if do_lines and #lines >= max_lines then
                    truncated = true
                    break
                end
                lines[#lines + 1] = cleaned
            end
        end

        if #lines == 0 then
            return ""
        end
        text = table.concat(lines, " ; ")
    else
        text = text:gsub("^%s+", ""):gsub("%s+$", ""):gsub("%s%s+", " ")
    end

    if do_chars then
        local ulen = utf8.len(text)
        if ulen then
            if ulen > max_chars then
                text = utf8_prefix(text, max_chars):gsub("%s+$", "")
                truncated = true
            end
        elseif #text > max_chars then
            text = text:sub(1, max_chars)
            truncated = true
        end
    end

    if truncated and suffix ~= "" then
        if text:sub(-#suffix) ~= suffix then
            text = text .. suffix
        end
    end

    return text
end

-- ----------------------
-- Unicode 17.0 汉字区块标签
-- ----------------------
local function get_charset_label(text)
    if not text or text == "" then
        return nil
    end
    local ok, cp = pcall(utf8.codepoint, text)
    if not ok or not cp then
        return nil
    end

    if cp >= 0x4E00 and cp <= 0x9FFF then return "基本" end
    if cp >= 0x3400 and cp <= 0x4DBF then return "扩A" end
    if cp >= 0x20000 and cp <= 0x2A6DF then return "扩B" end
    if cp >= 0x2A700 and cp <= 0x2B73F then return "扩C" end
    if cp >= 0x2B740 and cp <= 0x2B81F then return "扩D" end
    if cp >= 0x2B820 and cp <= 0x2CEAF then return "扩E" end
    if cp >= 0x2CEB0 and cp <= 0x2EBEF then return "扩F" end
    if cp >= 0x2EBF0 and cp <= 0x2EE5F then return "扩I" end
    if cp >= 0x30000 and cp <= 0x3134F then return "扩G" end
    if cp >= 0x31350 and cp <= 0x323AF then return "扩H" end
    if cp >= 0x323B0 and cp <= 0x3347F then return "扩J" end
    if (cp >= 0xF900 and cp <= 0xFAFF) or (cp >= 0x2F800 and cp <= 0x2FA1F) then
        return "兼容"
    end

    return nil
end

-- ----------------------
-- 错音错字提示模块 (dicts/cuoyin.dict.yaml)
-- ----------------------
local CR = {}
local correction_dict_cache = {}

function CR.init(env)
    local style = env.settings.corrector_type or "〔comment〕"
    env.corrector_style_left, env.corrector_style_right = style:match("^(.-)comment(.-)$")

    local auto_delimiter = env.settings.auto_delimiter
    local path = env.settings.cuoyin_path or "dicts/cuoyin.dict.yaml"
    local cache_key = path .. "\0" .. auto_delimiter
    local cached = correction_dict_cache[cache_key]

    if cached then
        env.corrections_toned = cached.toned
        env.corrections_toneless = cached.toneless
        return
    end

    local file, close_file = wanxiang.load_file_with_fallback(path)
    if not file then
        env.corrections_toned = nil
        env.corrections_toneless = nil
        return
    end

    local toned = {}
    local toneless = {}
    local in_header = false
    for raw_line in file:lines() do
        local line = (raw_line:sub(-1) == "\r") and raw_line:sub(1, -2) or raw_line
        if line == "---" then
            in_header = true
        elseif line == "..." then
            in_header = false
        elseif not in_header and not line:match("^#") then
            local text, code, _, comment = line:match("^(.-)\t(.-)\t(.-)\t(.-)$")
            if text and code then
                text = text:match("^%s*(.-)%s*$")
                code = code:match("^%s*(.-)%s*$")
                comment = comment and comment:match("^%s*(.-)%s*$") or ""
                comment = comment:gsub("%s+", " ")
                if text ~= "" and code ~= "" and comment ~= "" then
                    local norm_code = code:gsub("%s+", auto_delimiter)
                    local bucket = toned[norm_code]
                    if not bucket then
                        bucket = {}
                        toned[norm_code] = bucket
                    end
                    bucket[text] = comment

                    local tl_key = text .. "\0" .. normalize_toneless_key(code)
                    if not toneless[tl_key] then
                        toneless[tl_key] = comment
                    end
                end
            end
        end
    end
    close_file()

    correction_dict_cache[cache_key] = { toned = toned, toneless = toneless }
    env.corrections_toned = toned
    env.corrections_toneless = toneless
end

local function format_correction(comment, env)
    if env.corrector_style_left then
        return env.corrector_style_left .. comment .. env.corrector_style_right
    end
    return comment
end

function CR.get_comment(cand, genuine_cand, env)
    local cand_text = cand.text or ""
    local genuine_text = (genuine_cand and genuine_cand.text) or cand_text
    local raw_comment = (genuine_cand and genuine_cand.comment) or cand.comment or ""

    -- 1) 优先按带调 comment 精确匹配（当上游暴露带调拼音时）
    if env.corrections_toned and raw_comment ~= "" then
        local bucket = env.corrections_toned[raw_comment]
        if bucket then
            local hit = bucket[genuine_text] or bucket[cand_text]
            if hit then
                return format_correction(hit, env)
            end
        end
    end

    -- 2) 其次按 (简体/显示词条 + 去调 preedit) 匹配（兼容 rime_sleet 默认无 spelling_hints 模式及 s2t 繁体模式）
    if env.corrections_toneless then
        local preedit = cand.preedit or (genuine_cand and genuine_cand.preedit) or ""
        if preedit ~= "" then
            local tl = normalize_toneless_key(preedit)
            if tl ~= "" then
                local hit = env.corrections_toneless[genuine_text .. "\0" .. tl]
                    or (cand_text ~= genuine_text and env.corrections_toneless[cand_text .. "\0" .. tl])
                if hit then
                    return format_correction(hit, env)
                end
            end
        end
    end

    return nil
end

-- ----------------------
-- 辅助码剥离与 preedit 渲染
-- ----------------------
local function strip_aux_comment(initial_comment, split_pattern)
    if not initial_comment or initial_comment == "" then return "" end
    local first_segment = initial_comment:match(split_pattern) or ""
    if not first_segment:find(";", 1, true) then return initial_comment end
    return (initial_comment:gsub(split_pattern, function(segment)
        return segment:match("^(.-);") or ""
    end))
end

local function split_preedit_parts(preedit, auto_delimiter, manual_delimiter)
    local parts = {}
    local current = ""
    for char in preedit:gmatch("[%z\1-\127\194-\244][\128-\191]*") do
        if char == auto_delimiter or char == manual_delimiter then
            if current ~= "" then
                parts[#parts + 1] = current
                current = ""
            end
            parts[#parts + 1] = char
        else
            current = current .. char
        end
    end
    if current ~= "" then
        parts[#parts + 1] = current
    end
    return parts
end

local function extract_pinyin_segments(initial_comment, split_pattern)
    local pinyins = {}
    for segment in initial_comment:gmatch(split_pattern) do
        local pinyin = segment:match("^[^;]+") or segment
        pinyins[#pinyins + 1] = pinyin:gsub("[%[%]]", "")
    end
    return pinyins
end

local function convert_preedit(preedit, initial_comment, state)
    local parts = split_preedit_parts(preedit, state.auto_delimiter, state.manual_delimiter)
    local pinyins = extract_pinyin_segments(initial_comment, state.comment_split_pattern)
    local pinyin_index = 1

    for i = 1, #parts do
        local part = parts[i]
        if part ~= state.auto_delimiter and part ~= state.manual_delimiter then
            local py = pinyins[pinyin_index]
            if py then
                local _, tone = part:match("([%a]+)([^%a]+)")
                if state.tone_isolate then
                    parts[i] = py .. (tone or "")
                else
                    parts[i] = py
                end
            end
            pinyin_index = pinyin_index + 1
        end
    end

    local result = table.concat(parts)
    if state.is_full_pinyin then
        result = remove_pinyin_tone(result)
    end
    return result
end

-- ----------------------
-- 主滤镜接口
-- ----------------------
local M = {}

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    local delimiter = (config and config:get_string("speller/delimiter")) or " '"
    local auto_delimiter = delimiter:sub(1, 1)
    local manual_delimiter = delimiter:sub(2, 2)
    local escaped_delimiters = escape_pattern_class(delimiter)

    local max_len = config and config:get_int("super_comment/max_comment_length")
    if max_len == nil then max_len = 60 end

    local max_lines = config and config:get_int("super_comment/max_comment_lines")
    if max_lines == nil then max_lines = 3 end

    local show_charset = config and config:get_bool("super_comment/show_charset_label")
    if show_charset == nil then show_charset = true end

    local enable_cuoyin = config and config:get_bool("super_comment/enable_cuoyin")
    if enable_cuoyin == nil then enable_cuoyin = true end

    local cand_len = config and config:get_int("super_comment/candidate_length")
    if cand_len == nil then cand_len = 2 end

    local tone_isolate = config and config:get_bool("super_comment/tone_isolate")
    if tone_isolate == nil then tone_isolate = true end

    local clear_raw = config and config:get_bool("super_comment/clear_raw_comment")
    if clear_raw == nil then clear_raw = true end

    env.settings = {
        auto_delimiter = auto_delimiter,
        manual_delimiter = manual_delimiter,
        comment_delimiter_pattern = auto_delimiter ~= " "
            and escape_pattern_literal(auto_delimiter) or nil,
        corrector_type = (config and config:get_string("super_comment/corrector_type")) or "〔comment〕",
        cuoyin_path = (config and config:get_string("super_comment/cuoyin_path")) or "dicts/cuoyin.dict.yaml",
        candidate_length = cand_len,
        tone_isolate = tone_isolate,
        comment_split_pattern = "[^" .. escaped_delimiters .. "]+",
        max_comment_length = max_len,
        max_comment_lines = max_lines,
        truncate_suffix = (config and config:get_string("super_comment/truncate_suffix")) or "…",
        show_charset_label = show_charset,
        enable_cuoyin = enable_cuoyin,
        clear_raw_comment = clear_raw,
    }

    if enable_cuoyin then
        CR.init(env)
    end
end

function M.fini(env)
    env.settings = nil
    env.corrections_toned = nil
    env.corrections_toneless = nil
    env.corrector_style_left = nil
    env.corrector_style_right = nil
end

function M.func(input, env)
    local context = env.engine.context
    if not context.input or context.input == "" then
        for cand in input:iter() do yield(cand) end
        return
    end

    local settings = env.settings
    local max_len = settings.max_comment_length
    local max_lines = settings.max_comment_lines
    local suffix = settings.truncate_suffix

    local comp = context.composition
    local seg = (comp and not comp:empty()) and comp:back() or nil
    local is_radical_mode = wanxiang.is_in_radical_mode(env)
    local is_preserve_seg = seg ~= nil and (
        seg:has_tag("easy_en")
        or seg:has_tag("jaroomaji.kana")
        or seg:has_tag("punct")
        or wanxiang.is_function_mode(context)
    )

    local preedit_state = nil
    if not is_radical_mode and not is_preserve_seg then
        local is_full_pinyin = context:get_option("full_pinyin")
        local is_tone_display = context:get_option("tone_display")
        if is_full_pinyin or is_tone_display then
            preedit_state = {
                is_full_pinyin = is_full_pinyin,
                tone_isolate = settings.tone_isolate,
                auto_delimiter = settings.auto_delimiter,
                manual_delimiter = settings.manual_delimiter,
                comment_split_pattern = settings.comment_split_pattern,
            }
        end
    end

    local comment_mode = COMMENT_CLEAR
    if not is_radical_mode and not is_preserve_seg then
        if context:get_option("tone_hint") then
            comment_mode = COMMENT_TONE
        elseif context:get_option("toneless_hint") then
            comment_mode = COMMENT_TONELESS
        end
    end

    local candidate_length = settings.candidate_length
    local comment_split_pattern = settings.comment_split_pattern
    local comment_delimiter_pattern = settings.comment_delimiter_pattern

    for cand in input:iter() do
        local genuine_cand = cand.get_genuine and cand:get_genuine() or cand
        local cand_type = genuine_cand.type or ""
        local initial_comment = genuine_cand.comment or ""

        -- 1) 保留模式段落（easy_en / jaroomaji.kana / punct / number / calculator / lunar / unicode）
        --    以及特殊类型候选（lunar / date 等）：保留原有释义/提示注释，仅执行安全长度截断。
        if is_preserve_seg or PRESERVE_CAND_TYPES[cand_type] then
            if initial_comment ~= "" then
                local safe_comment = truncate_comment(initial_comment, max_len, max_lines, suffix)
                if safe_comment ~= initial_comment then
                    genuine_cand.comment = safe_comment
                end
            end
            yield(cand)
            goto continue
        end

        -- 2) 部件拆字 / 仓颉反查模式：保留拼音反查注释并附加 Unicode 17 区块标签，执行安全截断。
        if is_radical_mode then
            local final_comment = initial_comment
            if settings.show_charset_label and cand.text and utf8.len(cand.text) == 1 then
                local label = get_charset_label(cand.text)
                if label and not final_comment:find(label, 1, true) then
                    if final_comment ~= "" then
                        final_comment = final_comment .. " 〔" .. label .. "〕"
                    else
                        final_comment = "〔" .. label .. "〕"
                    end
                end
            end
            final_comment = normalize_comment_delimiter(final_comment, comment_delimiter_pattern)
            final_comment = truncate_comment(final_comment, max_len, max_lines, suffix)
            if final_comment ~= initial_comment then
                genuine_cand.comment = final_comment
            end
            yield(cand)
            goto continue
        end

        -- 3) 常规中文 abc / add_user_dict 候选
        if preedit_state and initial_comment ~= "" then
            genuine_cand.preedit = convert_preedit(
                genuine_cand.preedit or "", initial_comment, preedit_state
            )
        end

        local final_comment = initial_comment
        if initial_comment:find("~", 1, true) then
            -- 保留补全尾码提示
            final_comment = initial_comment
        elseif comment_mode ~= COMMENT_CLEAR and utf8_within(cand.text, candidate_length) then
            if comment_mode == COMMENT_TONE then
                final_comment = strip_aux_comment(initial_comment, comment_split_pattern)
            elseif comment_mode == COMMENT_TONELESS then
                final_comment = remove_pinyin_tone(strip_aux_comment(initial_comment, comment_split_pattern))
            end
        elseif settings.clear_raw_comment then
            -- 默认关闭注释时不刷屏原始拼音/辅助码注释
            final_comment = ""
        end

        -- 错音错字提示覆盖
        if settings.enable_cuoyin then
            local correction = CR.get_comment(cand, genuine_cand, env)
            if correction and correction ~= "" then
                final_comment = correction
            end
        end

        final_comment = normalize_comment_delimiter(final_comment, comment_delimiter_pattern)
        final_comment = truncate_comment(final_comment, max_len, max_lines, suffix)

        if final_comment ~= initial_comment then
            genuine_cand.comment = final_comment
        end

        yield(cand)
        ::continue::
    end
end

-- 导出辅助函数供单元测试直接验证
M.truncate_comment = truncate_comment
M.get_charset_label = get_charset_label
M.remove_pinyin_tone = remove_pinyin_tone

return M
