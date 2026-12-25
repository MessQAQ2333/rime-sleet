-- Unicode 17.0 多源反查与连续辅码筛选滤镜
-- 改编自 amzxyz/rime_wanxiang lua/wanxiang/super_lookup.lua（适配 rime_sleet 系列方案并取代旧 search.lua）
--
-- 配置示例：
-- wanxiang_lookup:
--   tags: [abc, add_user_dict]
--   key: "`"
--   lookup: [radical_pinyin, cangjie5]
--   projection_schema: radical_pinyin   # 小鹤双拼方案设为 radical_flypy；仅作用于首库（部件拆字），不污染仓颉码
--   data_source: [db]
--   enable_tone: true                   # 支持 `7/`8/`9/`0 声调筛选（自动结合主词库反查表，兼容简繁 s2t 模式）
--   enable_direct: false

local wanxiang = require("wanxiang/wanxiang")

local EXPLICIT_SCAN_LIMIT = 100
local clear_table = wanxiang.clear_map

-- 1. 基础工具函数 (UTF-8 / 字符串 / 声调)
local function alt_lua_punc(s)
    if not s then return "" end
    return (s:gsub("([%.%+%-%*%?%[%]%^%$%(%)%%])", "%%%1"))
end

local TONES_MAP = {
    ["ā"] = "7", ["á"] = "8", ["ǎ"] = "9", ["à"] = "0",
    ["ō"] = "7", ["ó"] = "8", ["ǒ"] = "9", ["ò"] = "0",
    ["ē"] = "7", ["é"] = "8", ["ě"] = "9", ["è"] = "0",
    ["ī"] = "7", ["í"] = "8", ["ǐ"] = "9", ["ì"] = "0",
    ["ū"] = "7", ["ú"] = "8", ["ǔ"] = "9", ["ù"] = "0",
    ["ǖ"] = "7", ["ǘ"] = "8", ["ǚ"] = "9", ["ǜ"] = "0",
    ["ń"] = "8", ["ň"] = "9", ["ǹ"] = "0",
    ["ḿ"] = "8", ["m̀"] = "0",
}

local function get_utf8_len(s)
    if not s or s == "" then return 0 end
    if utf8 and utf8.len then
        return utf8.len(s)
    end
    local _, count = string.gsub(s, "[^\128-\193]", "")
    return count
end

local function get_tone_from_pinyin(pinyin)
    if not pinyin or #pinyin == 0 then
        return nil
    end
    for char, tone in pairs(TONES_MAP) do
        if string.find(pinyin, char, 1, true) then
            return tone
        end
    end
    return "0"
end

local function get_tones_from_lookup_string(code_str)
    if not code_str or code_str == "" then
        return nil
    end
    local seen = {}
    local tones = {}
    for syl in code_str:gmatch("%S+") do
        local t = get_tone_from_pinyin(syl)
        if t and not seen[t] then
            seen[t] = true
            tones[#tones + 1] = t
        end
    end
    return #tones > 0 and tones or nil
end

local function list_contains(list, target)
    if not list then return false end
    for i = 1, #list do
        if list[i] == target then return true end
    end
    return false
end

-- 2. 核心解析逻辑 (输入拆分 / 辅码提取 / 音节切分)
local function split_lookup_input(input, key, bypass_prefix)
    if not input or input == "" or not key or key == "" then
        return nil
    end

    local scan_from = 1
    if bypass_prefix and bypass_prefix ~= "" and input:sub(1, #bypass_prefix) == bypass_prefix then
        scan_from = #bypass_prefix + 1
    end

    local input_body = input:sub(scan_from)
    if input_body:sub(1, #key) == key and not key:match("^%w+$") then
        return nil
    end

    local s_start, s_end = nil, nil
    local from = scan_from

    while true do
        local s, e = input:find(key, from, true)
        if not s then break end
        s_start = s
        s_end = e
        from = s + 1
    end

    if not s_start then return nil end
    return input:sub(1, s_start - 1), input:sub(s_end + 1), s_start, s_end
end

local function parse_fuma_rules(fuma)
    local tone_filter_seq = {}
    local fuma_chunks = {}
    local clean_fuma = ""

    for i = 1, #fuma do
        local char = fuma:sub(i, i)
        if char == "7" or char == "8" or char == "9" or char == "0" then
            tone_filter_seq[#tone_filter_seq + 1] = char
        else
            clean_fuma = clean_fuma .. char
        end
    end

    for code, digit in fuma:gmatch("(%a%a?)(%d*)") do
        fuma_chunks[#fuma_chunks + 1] = string.upper(code) .. digit
    end

    return clean_fuma, tone_filter_seq, fuma_chunks
end

local function parse_comment_part(part, enable_tone)
    local p1, p2 = part:find(";")
    local pinyin_part = p1 and part:sub(1, p1 - 1) or part
    local codes_part = p1 and part:sub(p2 + 1) or ""
    local codes_list = {}

    if #codes_part > 0 then
        for c in codes_part:gmatch("[^,]+") do
            local trimmed = c:gsub("^%s+", ""):gsub("%s+$", "")
            if #trimmed > 0 then
                codes_list[#codes_list + 1] = trimmed
            end
        end
    end

    if enable_tone then
        local tone = get_tone_from_pinyin(pinyin_part)
        if tone then
            codes_list[#codes_list + 1] = tone
        end
    end

    return codes_list
end

local function parse_comment_codes(comment, pattern, target_len, enable_tone)
    if not comment or comment == "" then return nil end

    if target_len == 1 then
        return { parse_comment_part(comment, enable_tone) }
    end

    local result = {}
    local count = 0
    for part in comment:gmatch(pattern) do
        count = count + 1
        result[count] = parse_comment_part(part, enable_tone)
    end

    if count ~= target_len then return nil end
    return result
end

local function get_script_text_parts(ctx, reverse_key)
    local parts = {}
    if not ctx or not ctx.composition or ctx.composition:empty() then
        return parts
    end

    local spans = ctx.composition:spans()
    if not spans then return parts end

    local count = type(spans.count) == "function" and spans:count() or spans.count
    if count == 0 then return parts end

    local vertices = type(spans.vertices) == "function" and spans:vertices() or spans.vertices
    if not vertices or #vertices < 2 then return parts end

    local raw_in = ctx.input or ""
    for i = 1, #vertices - 1 do
        local start_byte = vertices[i] + 1
        local end_byte = vertices[i + 1]
        local raw_syl = raw_in:sub(start_byte, end_byte)

        if raw_syl and raw_syl ~= "" then
            if reverse_key and reverse_key ~= "" then
                local split_pos = raw_syl:find(reverse_key, 1, true)
                if split_pos then
                    raw_syl = raw_syl:sub(1, split_pos - 1)
                end
            end
            raw_syl = raw_syl:gsub("['%s]", "")
            if raw_syl ~= "" then
                parts[#parts + 1] = raw_syl
            end
        end
    end

    return parts
end

local function has_three_single_spans(parts)
    if not parts or #parts < 3 then return false end
    local run = 0
    for i = 1, #parts do
        if parts[i]:match("^%a$") then
            run = run + 1
            if run >= 3 then return true end
        else
            run = 0
        end
    end
    return false
end

local function explicit_scan_limit(env, pure_code)
    local parts = (pure_code == env.history_input) and env.history_parts or nil
    if parts and #parts == 1 then return nil end
    local code_len = #(pure_code or ""):gsub("['%s]", "")
    if (parts and has_three_single_spans(parts)) or code_len > 6 then
        return EXPLICIT_SCAN_LIMIT
    end
    return nil
end

-- 3. 数据库反查与展开算法 (Algebra/Projection，按库独立隔离避免污染仓颉码)
local function parse_and_separate_rules(schema_id)
    if not schema_id or #schema_id == 0 or not Schema then
        return nil, nil
    end

    local ok, schema = pcall(Schema, schema_id)
    if not ok or not schema then
        return nil, nil
    end

    local algebra_list = schema.config and schema.config:get_list("speller/algebra")
    if not algebra_list or algebra_list.size == 0 then
        return nil, nil
    end

    local main_rules = {}
    local xlit_rules = {}

    for i = 0, algebra_list.size - 1 do
        local val = algebra_list:get_value_at(i)
        local rule = val and val.value
        if rule and #rule > 0 then
            if rule:match("^xlit/HSPZN/") then
                xlit_rules[#xlit_rules + 1] = rule
            else
                main_rules[#main_rules + 1] = rule
            end
        end
    end

    return (#main_rules > 0 and main_rules or nil), (#xlit_rules > 0 and xlit_rules or nil)
end

local function ensure_lookup_resources(env)
    if not env.has_db or env.db_entries then
        return
    end

    env.db_entries = {}
    if not ReverseLookup then
        return
    end

    for i = 1, #env.db_names do
        local db_name = env.db_names[i]
        local ok, db_obj = pcall(ReverseLookup, db_name)
        if ok and db_obj then
            local main_proj, xlit_proj = nil, nil
            -- 仅对首个拆字库（或显式指定的 projection_schema）加载 speller/algebra，避免把双拼/拆字规则误套用到仓颉等形码库
            local proj_schema = (i == 1) and (env.projection_schema or db_name) or nil
            if proj_schema and Projection then
                local main_rules, xlit_rules = parse_and_separate_rules(proj_schema)
                if main_rules then
                    main_proj = Projection()
                    main_proj:load(main_rules)
                end
                if xlit_rules then
                    xlit_proj = Projection()
                    xlit_proj:load(xlit_rules)
                end
            end
            env.db_entries[#env.db_entries + 1] = {
                name = db_name,
                db = db_obj,
                main_projection = main_proj,
                xlit_projection = xlit_proj,
            }
        elseif log and log.warning then
            log.warning("super_lookup: ReverseLookup unavailable for '" .. tostring(db_name) .. "'")
        end
    end
end

local function ensure_tone_db(env)
    if env.tone_db_checked then
        return env.tone_db
    end
    env.tone_db_checked = true
    if env.tone_dict_name and env.tone_dict_name ~= "" and ReverseLookup then
        local ok, db = pcall(ReverseLookup, env.tone_dict_name)
        if ok and db then
            env.tone_db = db
        end
    end
    return env.tone_db
end

local function add_unique(list, seen, value)
    if value and #value > 0 and not seen[value] then
        seen[value] = true
        list[#list + 1] = value
    end
end

local function extract_odd_positions(s)
    if not s or not s:match("^%l+$") or #s % 2 ~= 0 then
        return nil
    end
    local chars = {}
    for i = 1, #s, 2 do
        chars[#chars + 1] = s:sub(i, i)
    end
    return table.concat(chars)
end

local function get_v_variant(s)
    if not s or not s:match("^%l+$") or #s % 2 ~= 0 then
        return nil
    end
    local parts = {}
    local has_change = false
    for i = 1, #s, 2 do
        local odd = s:sub(i, i)
        local even = s:sub(i + 1, i + 1)
        if (odd == "j" or odd == "q" or odd == "x" or odd == "y") and even == "v" then
            parts[#parts + 1] = odd .. "u"
            has_change = true
        else
            parts[#parts + 1] = odd .. even
        end
    end
    return has_change and table.concat(parts) or nil
end

local function expand_code_variant(main_projection, xlit_projection, part, need_main, need_xlit)
    local out = need_main and {} or nil
    local seen = need_main and {} or nil
    local out_xlit = need_xlit and {} or nil
    local seen_xlit = need_xlit and {} or nil

    if need_main then
        -- 部件拆字如 ren'er → 除完整拼音/双拼外，同时生成两部件首字母简码 re
        if part:find("'", 1, true) then
            local groups = {}
            local valid = true
            for block in (part .. "'"):gmatch("(.-)'") do
                if block == "" then
                    valid = false
                    break
                end
                if not block:match("^%d+$") then
                    groups[#groups + 1] = block
                    if #groups > 2 then break end
                end
            end
            if valid and #groups == 2 then
                add_unique(out, seen, groups[1]:sub(1, 1) .. groups[2]:sub(1, 1))
            end
        end

        if part:match("^%l+$") then
            add_unique(out, seen, part)
        end

        add_unique(out, seen, extract_odd_positions(part))

        if main_projection and not part:match("^%u+$") then
            local projected = main_projection:apply(part, true)
            if projected and #projected > 0 then
                add_unique(out, seen, projected)
                add_unique(out, seen, get_v_variant(projected))
                add_unique(out, seen, extract_odd_positions(projected))
            end
        end
    end

    if need_xlit and part:match("^%u+$") and xlit_projection then
        local xlit_result = xlit_projection:apply(part, true)
        if xlit_result and #xlit_result > 0 then
            add_unique(out_xlit, seen_xlit, xlit_result)
        end
    end

    return out, out_xlit
end

local function build_reverse_group(db_entries, text, need_main, need_xlit)
    local group_main = need_main and {} or nil
    local seen_main = need_main and {} or nil
    local group_xlit = need_xlit and {} or nil
    local seen_xlit = need_xlit and {} or nil

    for idx = 1, #db_entries do
        local entry = db_entries[idx]
        local code = entry.db:lookup(text)
        if code and #code > 0 then
            for part in code:gmatch("%S+") do
                local main_variants, xlit_variants = expand_code_variant(
                    entry.main_projection, entry.xlit_projection, part, need_main, need_xlit
                )
                if need_main and main_variants then
                    for _, value in ipairs(main_variants) do
                        add_unique(group_main, seen_main, value)
                    end
                end
                if need_xlit and xlit_variants then
                    for _, value in ipairs(xlit_variants) do
                        add_unique(group_xlit, seen_xlit, value)
                    end
                end
            end
        end
    end

    return group_main, group_xlit
end

-- 4. 匹配判定引擎
local function group_match(group, fuma)
    if not group then return false end
    if fuma == "" then return true end
    for i = 1, #group do
        if string.find(group[i], fuma, 1, true) == 1 then return true end
    end
    return false
end

local function match_direct_word(codes_seq, idx, target, is_db)
    if target == "" then return true end
    if not codes_seq[idx] then return false end
    for _, code in ipairs(codes_seq[idx]) do
        local skip = false
        if is_db and #code > 5 then
            -- 保留常见 2~5 码（如仓颉 1~5 码与拆字首码/双拼码），跳过超长全拼串用于多字子序列模糊匹配
            skip = true
        end
        if code:match("^%d+$") then
            skip = true
        end

        if not skip then
            local i, j = 1, 1
            while i <= #target and j <= #code do
                if target:byte(i) == code:byte(j) then
                    i = i + 1
                end
                j = j + 1
            end
            if i > #target then return true end
        end
    end
    return false
end

local function match_fuzzy_recursive(codes_sequence, idx, input_str, input_idx, memo, is_phrase_mode)
    if input_idx > #input_str then return true end
    if idx > #codes_sequence then return false end

    local state_key = idx * 1000 + input_idx
    if memo[state_key] ~= nil then return memo[state_key] end

    local codes = codes_sequence[idx]
    local result = false

    if codes then
        for _, code in ipairs(codes) do
            local skip = false
            if is_phrase_mode and #code > 5 then skip = true end
            if code:match("^%d+$") then skip = true end

            if not skip then
                local i_curr = input_idx
                local c_curr = 1
                while i_curr <= #input_str and c_curr <= #code do
                    if input_str:byte(i_curr) == code:byte(c_curr) then
                        i_curr = i_curr + 1
                    end
                    c_curr = c_curr + 1
                end
                if match_fuzzy_recursive(codes_sequence, idx + 1, input_str, i_curr, memo, is_phrase_mode) then
                    result = true
                    break
                end
            end
        end
    else
        if match_fuzzy_recursive(codes_sequence, idx + 1, input_str, input_idx, memo, is_phrase_mode) then
            result = true
        end
    end

    memo[state_key] = result
    return result
end

-- 5. 候选项数据构建与缓存
local function ensure_db_cache_entry(env, codepoint, need_xlit)
    local db_cache = env._db_cache
    local entry = db_cache[codepoint]

    if not entry then
        local char_str = utf8.char(codepoint)
        local main_codes, xlit_codes = build_reverse_group(env.db_entries, char_str, true, need_xlit)
        entry = { main = main_codes or {}, xlit = need_xlit and (xlit_codes or {}) or nil, combined = nil }
        db_cache[codepoint] = entry
        env.cache_size = env.cache_size + 1
    elseif need_xlit and entry.xlit == nil then
        local _, xlit_codes = build_reverse_group(env.db_entries, utf8.char(codepoint), false, true)
        entry.xlit = xlit_codes or {}
    end

    if need_xlit and entry.combined == nil then
        local combined = {}
        local count = 0
        for _, value in ipairs(entry.main) do count = count + 1; combined[count] = value end
        for _, value in ipairs(entry.xlit or {}) do count = count + 1; combined[count] = value end
        entry.combined = combined
    end

    return entry
end

local function lookup_char_tones(env, text_char, genuine_char)
    local tone_db = ensure_tone_db(env)
    if not tone_db then return nil end

    local tone_cache = env._tone_cache
    local cached = tone_cache[text_char]
    if cached ~= nil then
        return cached or nil
    end

    local raw = tone_db:lookup(text_char)
    if (not raw or raw == "") and genuine_char and genuine_char ~= text_char then
        raw = tone_db:lookup(genuine_char)
    end
    local tones = get_tones_from_lookup_string(raw)
    tone_cache[text_char] = tones or false
    env.cache_size = env.cache_size + 1
    return tones
end

local function build_raw_data(cand_text, genuine_text, comment_text, cand_len, env, raw_data, need_tone_db)
    raw_data = raw_data or {}
    raw_data.aux = nil
    raw_data._comment_internal = nil
    raw_data._tone_fallback = nil

    if env.has_comment and comment_text and comment_text ~= "" then
        local comment_cache = env._comment_cache
        local len_cache = comment_cache[cand_len]
        if not len_cache then
            len_cache = {}
            comment_cache[cand_len] = len_cache
        end

        local parsed_comment = len_cache[comment_text]
        if parsed_comment == nil then
            parsed_comment = parse_comment_codes(comment_text, env.comment_split_ptrn, cand_len, env.enable_tone) or false
            len_cache[comment_text] = parsed_comment
            env.cache_size = env.cache_size + 1
        end
        if parsed_comment then
            raw_data.aux = parsed_comment
            raw_data._comment_internal = parsed_comment
        end
    end

    -- 当 rime_sleet 未开启 spelling_hints（cand.comment 为空）但用户输入了 7/8/9/0 声调筛选时，
    -- 延迟使用主词库反查表（兼容简繁 s2t）获取每字声调。
    if need_tone_db and not raw_data._comment_internal then
        local tones_seq = {}
        local g_chars = {}
        if genuine_text and genuine_text ~= "" and genuine_text ~= cand_text then
            for _, cp in utf8.codes(genuine_text) do
                g_chars[#g_chars + 1] = utf8.char(cp)
            end
        end
        local idx = 0
        for _, cp in utf8.codes(cand_text) do
            idx = idx + 1
            local ch = utf8.char(cp)
            tones_seq[idx] = lookup_char_tones(env, ch, g_chars[idx])
        end
        raw_data._tone_fallback = tones_seq
    end

    if env.has_db and env.db_entries and #env.db_entries > 0 then
        local db_codes = raw_data.db
        if db_codes then
            clear_table(db_codes)
        else
            db_codes = {}
            raw_data.db = db_codes
        end

        local g_codepoints = nil
        if genuine_text and genuine_text ~= "" and genuine_text ~= cand_text then
            g_codepoints = {}
            for _, gcp in utf8.codes(genuine_text) do
                g_codepoints[#g_codepoints + 1] = gcp
            end
        end

        local i = 0
        local need_xlit = (cand_len == 1)
        for _, code_point in utf8.codes(cand_text) do
            i = i + 1
            local entry = ensure_db_cache_entry(env, code_point, need_xlit)
            local codes = need_xlit and entry.combined or entry.main
            local gcp = g_codepoints and g_codepoints[i] or nil
            if gcp and gcp ~= code_point then
                local g_entry = ensure_db_cache_entry(env, gcp, need_xlit)
                local g_codes = need_xlit and g_entry.combined or g_entry.main
                if g_codes and #g_codes > 0 then
                    local merged = {}
                    local seen = {}
                    if codes then
                        for _, v in ipairs(codes) do add_unique(merged, seen, v) end
                    end
                    for _, v in ipairs(g_codes) do add_unique(merged, seen, v) end
                    db_codes[i] = #merged > 0 and merged or nil
                else
                    db_codes[i] = (codes and #codes > 0) and codes or nil
                end
            else
                db_codes[i] = (codes and #codes > 0) and codes or nil
            end
        end
    else
        raw_data.db = nil
    end

    return raw_data
end

local function check_explicit_tone_match(codes_seq, tone_filter_seq, comment_internal, tone_fallback, source_type)
    local seq_len = 0
    if codes_seq and #codes_seq > seq_len then seq_len = #codes_seq end
    if comment_internal and #comment_internal > seq_len then seq_len = #comment_internal end
    if tone_fallback and #tone_fallback > seq_len then seq_len = #tone_fallback end
    if #tone_filter_seq > seq_len then
        return false
    end

    for k, tone_input in ipairs(tone_filter_seq) do
        local has_tone = codes_seq and list_contains(codes_seq[k], tone_input)
        if not has_tone and source_type == "db" and comment_internal then
            has_tone = list_contains(comment_internal[k], tone_input)
        end
        if not has_tone and tone_fallback then
            has_tone = list_contains(tone_fallback[k], tone_input)
        end
        if not has_tone then
            return false
        end
    end
    return true
end

local function match_explicit(
    raw_data, cand_len, clean_fuma, fuma1, fuma2,
    tone_filter_seq, apply_tone_filter, env, need_rank, memo, single_prefix_match
)
    local rank_source, rank_level

    -- 纯声调筛选（例如 ma`7），无需字符拆字码匹配，直接检查声调
    if clean_fuma == "" and apply_tone_filter then
        local ok = check_explicit_tone_match(
            raw_data.aux or raw_data.db, tone_filter_seq,
            raw_data._comment_internal, raw_data._tone_fallback, "db"
        )
        if ok then
            return true, 1, 1
        end
        return false, math.huge, math.huge
    end

    for index, source_type in ipairs(env.data_sources) do
        local codes_seq = raw_data[source_type]
        if codes_seq then
            local is_db = (source_type == "db")
            local fuzzy_known = false
            local fuzzy_result = false

            local single_level
            if cand_len == 1 then
                if group_match(codes_seq[1], clean_fuma) then
                    single_level = 1
                elseif single_prefix_match and match_direct_word(codes_seq, 1, clean_fuma, is_db) then
                    single_level = 2
                end
            end

            if need_rank and not rank_source then
                if cand_len == 1 then
                    if single_level then
                        rank_source, rank_level = index, single_level
                    end
                else
                    for i = 1, cand_len do
                        if match_direct_word(codes_seq, i, clean_fuma, is_db) then
                            rank_source, rank_level = index, 1
                            break
                        end
                    end

                    if not rank_source and #clean_fuma >= 2 then
                        for i = 1, cand_len - 1 do
                            if match_direct_word(codes_seq, i, fuma1, is_db)
                                and match_direct_word(codes_seq, i + 1, fuma2, is_db)
                            then
                                rank_source, rank_level = index, 2
                                break
                            end
                        end
                    end

                    if not rank_source then
                        clear_table(memo)
                        fuzzy_result = match_fuzzy_recursive(codes_seq, 1, clean_fuma, 1, memo, is_db)
                        fuzzy_known = true
                        if fuzzy_result then rank_source, rank_level = index, 2 end
                    end
                end
            end

            local tone_match_pass = (not apply_tone_filter)
                or check_explicit_tone_match(
                    codes_seq, tone_filter_seq,
                    raw_data._comment_internal, raw_data._tone_fallback, source_type
                )

            if tone_match_pass and (source_type == "aux" or source_type == "db") then
                local matched
                if cand_len == 1 then
                    matched = (single_level ~= nil)
                else
                    if not fuzzy_known then
                        clear_table(memo)
                        fuzzy_result = match_fuzzy_recursive(codes_seq, 1, clean_fuma, 1, memo, is_db)
                    end
                    matched = fuzzy_result
                end

                if matched then
                    if need_rank then
                        return true, rank_source or math.huge, rank_level or math.huge
                    end
                    return true
                end
            end
        end
    end

    return false, rank_source or math.huge, rank_level or math.huge
end

local function lookup_item_less(a, b)
    if a.source ~= b.source then return a.source < b.source end
    if a.level ~= b.level then return a.level < b.level end
    return a.order < b.order
end

local function copy_candidate(cand, text)
    local out = Candidate(cand.type, cand.start, cand._end, text or cand.text, cand.comment or "")
    if cand.quality ~= nil then out.quality = cand.quality end
    if cand.preedit and cand.preedit ~= "" then out.preedit = cand.preedit end
    return out
end

-- 引导模式 (Explicit Mode)
local function handle_explicit_mode(input, env, ctx_input, pure_code, explicitly_fuma, s_end)
    ensure_lookup_resources(env)

    local ctx = env.engine.context
    local clean_fuma, tone_filter_seq = parse_fuma_rules(explicitly_fuma)
    local apply_tone_filter = env.enable_tone and #tone_filter_seq > 0
    -- 兼容 rime_sleet 现有开关 search_single_char 及万象 char_priority
    local if_single_char_first = ctx:get_option("search_single_char") or ctx:get_option("char_priority")

    local buckets = nil
    local long_words = nil
    local match_seq = 0
    local max_len = 0
    local filtered_match_found = false
    local raw_scratch = {}
    local fuzzy_memo = {}
    local scan_limit = explicit_scan_limit(env, pure_code)
    local scanned = 0
    local flushed = false
    local passthrough_started = false
    local tone_prefix_cache = {}

    local function yield_collected()
        if flushed then return end
        flushed = true

        if buckets then
            for len, bucket in pairs(buckets) do
                if len > 1 then table.sort(bucket, lookup_item_less) end
            end
            if if_single_char_first then
                local singles = buckets[1]
                if singles then
                    for i = 1, #singles do yield(singles[i].cand) end
                end
                for l = max_len, 2, -1 do
                    local bucket = buckets[l]
                    if bucket then
                        for i = 1, #bucket do yield(bucket[i].cand) end
                    end
                end
            else
                for l = max_len, 1, -1 do
                    local bucket = buckets[l]
                    if bucket then
                        for i = 1, #bucket do yield(bucket[i].cand) end
                    end
                end
            end
        end

        if long_words then
            for i = 1, #long_words do yield(long_words[i]) end
        end
    end

    for cand in input:iter() do
        scanned = scanned + 1
        if scan_limit and scanned > scan_limit then
            passthrough_started = true
            yield_collected()
            yield(cand)
            goto skip
        end

        local cand_len = get_utf8_len(cand.text)
        if cand.type == "sentence" or not cand_len or cand_len == 0 then goto skip end
        if string.byte(cand.text, 1) and string.byte(cand.text, 1) < 128 then goto skip end

        local genuine = cand.get_genuine and cand:get_genuine() or cand
        local genuine_text = (genuine and genuine.text) or cand.text
        local genuine_comment = (env.has_comment and genuine and genuine.comment) or ""

        local raw_data = build_raw_data(
            cand.text, genuine_text, genuine_comment, cand_len, env, raw_scratch, apply_tone_filter
        )
        local need_rank = not (if_single_char_first and cand_len > 1)

        local match_fuma, match_tones = clean_fuma, tone_filter_seq
        if cand._end < #pure_code then
            if #match_fuma > cand_len then
                match_fuma = match_fuma:sub(1, cand_len)
            end
            if #match_tones > cand_len then
                local prefix = tone_prefix_cache[cand_len]
                if not prefix then
                    prefix = {}
                    for i = 1, cand_len do prefix[i] = tone_filter_seq[i] end
                    tone_prefix_cache[cand_len] = prefix
                end
                match_tones = prefix
            end
        end

        local matched, source_index, level = match_explicit(
            raw_data, cand_len, match_fuma, match_fuma:sub(1, 1), match_fuma:sub(2, 2),
            match_tones, apply_tone_filter, env, need_rank, fuzzy_memo,
            cand_len == 1 and #match_fuma < #clean_fuma
        )

        if matched then
            filtered_match_found = true
            local out = copy_candidate(cand)

            if need_rank then
                if not buckets then buckets = {} end
                match_seq = match_seq + 1
                local bucket = buckets[cand_len] or {}
                buckets[cand_len] = bucket
                bucket[#bucket + 1] = { cand = out, source = source_index, level = level, order = match_seq }
                if cand_len > max_len then max_len = cand_len end
            else
                if not long_words then long_words = {} end
                long_words[#long_words + 1] = out
            end
        end

        ::skip::
    end

    yield_collected()

    if not filtered_match_found
        and not passthrough_started
        and apply_tone_filter
        and #clean_fuma > 0
        and env.has_db
        and env.db_entries
    then
        for _, entry in ipairs(env.db_entries) do
            local res_str = entry.db:lookup(clean_fuma)
            if res_str and #res_str > 0 then
                for word in res_str:gmatch("%S+") do
                    local cand = Candidate("wanxiang_shadow", s_end, #ctx_input, word, "")
                    cand.quality = 1
                    yield(cand)
                end
            end
        end
    end
end

-- 6. Rime 暴露接口
local f = {}

function f.init(env)
    local config = env.engine.schema.config

    local et = config:get_bool("wanxiang_lookup/enable_tone")
    env.enable_tone = (et == nil) and true or et

    local ed = config:get_bool("wanxiang_lookup/enable_direct")
    env.enable_direct = (ed == nil) and false or ed

    local sources_list = config:get_list("wanxiang_lookup/data_source")
    env.data_sources = {}
    local config_has_aux_source = false
    env.has_db = false

    if sources_list and sources_list.size > 0 then
        for i = 0, sources_list.size - 1 do
            local s = sources_list:get_value_at(i).value
            env.data_sources[#env.data_sources + 1] = s
            if s == "aux" then config_has_aux_source = true end
            if s == "db" then env.has_db = true end
        end
    else
        env.data_sources = { "db" }
        env.has_db = true
    end

    env.has_comment = config_has_aux_source or env.enable_tone

    env.db_names = {}
    env.db_entries = nil
    env.projection_schema = config:get_string("wanxiang_lookup/projection_schema")
    env.tone_dict_name = config:get_string("wanxiang_lookup/tone_dict")
        or config:get_string("translator/dictionary")
        or "rime_sleet"
    env.tone_db = nil
    env.tone_db_checked = false

    if env.has_db then
        local db_list = config:get_list("wanxiang_lookup/lookup")
        if db_list and db_list.size > 0 then
            for i = 0, db_list.size - 1 do
                env.db_names[#env.db_names + 1] = db_list:get_value_at(i).value
            end
        else
            env.db_names = { "radical_pinyin", "cangjie5" }
        end
    end

    if env.has_comment then
        local delimiter = config:get_string("speller/delimiter") or " '"
        if delimiter == "" then delimiter = " " end
        env.comment_split_ptrn = "[^" .. alt_lua_punc(delimiter) .. "]+"
    end

    env.reverse_key = config:get_string("wanxiang_lookup/key")
        or config:get_string("key_binder/search")
        or "`"
    env.reverse_key_alt = alt_lua_punc(env.reverse_key)
    env.bypass_prefix = config:get_string("add_user_dict/prefix")

    local tag = config:get_list("wanxiang_lookup/tags")
    if tag and tag.size > 0 then
        env.tag = {}
        for i = 0, tag.size - 1 do
            env.tag[#env.tag + 1] = tag:get_value_at(i).value
        end
    else
        env.tag = { "abc", "add_user_dict" }
    end

    env.notifier = env.engine.context.select_notifier:connect(function(ctx)
        local input = ctx.input
        local code = split_lookup_input(input, env.reverse_key, env.bypass_prefix)
        if not code or #code == 0 then return end

        local preedit = ctx:get_preedit()
        local preedit_text = (preedit and preedit.text) or ""
        local edit = select(1, split_lookup_input(preedit_text, env.reverse_key, env.bypass_prefix))
        if edit and edit:match("[%w/]") then
            ctx.input = code .. env.reverse_key
        else
            ctx.input = code
            ctx:commit()
        end
    end)

    env._db_cache = {}
    env._comment_cache = {}
    env._tone_cache = {}
    env.cache_size = 0
    env.history_parts = {}
    env.history_input = ""

    env.update_conn = env.engine.context.update_notifier:connect(function(ctx)
        if not ctx:is_composing() then
            env.history_parts = {}
            env.history_input = ""
            return
        end
        local raw_in = ctx.input or ""
        if raw_in == "" then return end
        if env.reverse_key and raw_in:find(env.reverse_key, 1, true) then
            return
        end
        local parts = get_script_text_parts(ctx, env.reverse_key)
        if parts and #parts > 0 then
            env.history_parts = parts
            env.history_input = raw_in
        end
    end)
end

function f.tags_match(seg, env)
    if not env.tag then return false end
    for i = 1, #env.tag do
        if seg.tags[env.tag[i]] then return true end
    end
    return false
end

function f.func(input, env)
    local context = env.engine.context
    local comp = context.composition
    local seg = (comp and not comp:empty()) and comp:back() or nil

    if not seg or not f.tags_match(seg, env) or #env.data_sources == 0 then
        for cand in input:iter() do yield(cand) end
        return
    end

    if env.cache_size > 2000 then
        clear_table(env._db_cache)
        clear_table(env._comment_cache)
        clear_table(env._tone_cache)
        env.cache_size = 0
    end

    local ctx_input = context.input or ""
    local pure_code, explicitly_fuma, s_start, s_end = split_lookup_input(
        ctx_input, env.reverse_key, env.bypass_prefix
    )

    if s_start then
        if not explicitly_fuma or #explicitly_fuma == 0 then
            for cand in input:iter() do yield(cand) end
            return
        end
        return handle_explicit_mode(input, env, ctx_input, pure_code, explicitly_fuma, s_end)
    end

    for cand in input:iter() do yield(cand) end
end

function f.fini(env)
    if env.update_conn then
        env.update_conn:disconnect()
        env.update_conn = nil
    end
    if env.notifier then
        env.notifier:disconnect()
        env.notifier = nil
    end
    env.db_names = nil
    env.db_entries = nil
    env.tone_db = nil
    env.tone_db_checked = nil
    env._db_cache = nil
    env._comment_cache = nil
    env._tone_cache = nil
    env.cache_size = nil
    env.history_parts = nil
    env.history_input = nil
    env.data_sources = nil
    env.tag = nil
    collectgarbage("collect")
end

-- 导出纯辅助函数供单元测试验证
f.split_lookup_input = split_lookup_input
f.parse_fuma_rules = parse_fuma_rules
f.expand_code_variant = expand_code_variant
f.get_tone_from_pinyin = get_tone_from_pinyin

return f
