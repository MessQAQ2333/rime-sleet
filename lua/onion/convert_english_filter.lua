-- Easy English 大小写后缀转换模块（改编自 oniondelta/Onion_Rime_Files filter_convert_english_filter.lua）
-- 支持 rime_sleet 挂载的 easy_en（小写前缀 i 与大写前缀 I 均可自动适配）及独立 easy_en 方案。
--
-- 同时导出：
--   - lua_translator@*onion.convert_english_filter*T  （关键：当 ; / ;; / ;/ / ;' 无词典命中时，仍由 translator 产出候选）
--   - lua_filter@*onion.convert_english_filter        （当存在词典候选或独立挂载时生效，自动去重不重复产出）
--
-- 后缀规则：
--   ;   → 〔開頭大寫〕（例：ihello; / iice; → Hello / Ice）
--   ;;  → 〔全大寫〕  （例：ihello;; → HELLO）
--   ;/  → 〔全小寫〕  （例：ihello;/ → hello）
--   ;'  → 〔間隔後大寫〕（例：ihello./world;' → Hello World）
--   无后缀且词典无候选 → 〔補空〕

local H = require("onion/helpers")

local ENGLISH_PATTERNS = {
    [";;"] = { comment = "〔全大寫〕", func = H.english_u_all },
    [";/"] = { comment = "〔全小寫〕", func = H.english_s },
    [";'"] = { comment = "〔間隔後大寫〕", func = H.english_s2u },
    [";"]  = { comment = "〔開頭大寫〕", func = H.english_u1 },
    [""]   = { comment = "〔補空〕", func = H.english_s },
}

-- 提取去除了外层挂载前缀的纯英文段（正确处理 affix_segmentor 已剥离 prefix 的情况，不误删 iice; 首字母 i）
local function extract_body(c_input, seg, prefix)
    local seg_input = c_input:sub(seg.start + 1, seg._end)
    local plen = #(prefix or "")
    if plen == 0 then
        return seg_input
    end
    -- affix_segmentor 已把 seg.start 移至 prefix 之后
    if seg.start >= plen and c_input:sub(seg.start - plen + 1, seg.start) == prefix then
        return seg_input
    end
    -- 未被 affix_segmentor 剥离时，手动剥离起始 prefix
    if seg_input:sub(1, plen) == prefix then
        return seg_input:sub(plen + 1)
    end
    return nil
end

local function build_converted_cand(body, seg, tips_en, allow_empty_cp)
    if not body or body == "" then
        return nil
    end
    local mstr, cp, sp = body:match("^([-/a-zA-Z.,']+)([;/']*)( ?)$")
    if not mstr then
        return nil
    end
    if cp == "" and not allow_empty_cp then
        return nil
    end
    local cp_tab = ENGLISH_PATTERNS[cp]
    if not cp_tab then
        return nil
    end
    local converted = cp_tab.func(mstr) .. (sp or "")
    local e_cand = Candidate("simp_en", seg.start, seg._end, converted, cp_tab.comment)
    local preedit = (tips_en or "") .. mstr .. (cp or "") .. (sp or "")
    return H.change_preedit(e_cand, preedit)
end

local function init_common(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    local schema_id = config and config:get_string("schema/schema_id") or ""
    local is_standalone = (schema_id == "easy_en" or schema_id == "easy_en_lower")
    local default_tags = is_standalone and { "abc" } or { "easy_en" }

    env.tags = H.load_tags(config, "convert_english_filter/tags", default_tags)
    env.prefix = is_standalone and "" or (config and config:get_string("easy_en/prefix") or "")
    local tips = (not is_standalone) and (config and config:get_string("easy_en/tips")) or ""
    if tips ~= "" and tips:sub(-1) ~= " " then
        tips = tips .. " "
    end
    env.tips_en = tips
end

local function fini_common(env)
    env.tags = nil
    env.prefix = nil
    env.tips_en = nil
end

-- Translator：当输入含 ; / ;; / ;/ / ;' 后缀且词典无条目时，确保产出转换候选
local T = {
    init = init_common,
    fini = fini_common,
}

function T.func(input, seg, env)
    if not H.seg_has_any_tag(seg, env.tags or { "easy_en" }) then
        return
    end
    if not input or input == "" or not input:find(";", 1, true) then
        return
    end
    local cand = build_converted_cand(input, seg, env.tips_en, false)
    if cand then
        yield(cand)
    end
end

-- Filter：兜底处理无后缀补空，以及在未挂载 *T 但上游已有候选时追加转换候选
local F = {
    init = init_common,
    fini = fini_common,
}

function F.tags_match(seg, env)
    return H.seg_has_any_tag(seg, env.tags or { "easy_en" })
end

function F.func(inp, env)
    local context = env.engine.context
    local c_input = context.input or ""
    local comp = context.composition
    local seg = (comp and not comp:empty()) and comp:back() or nil

    local yielded_count = 0
    local has_simp_en = false
    for cand in inp:iter() do
        yielded_count = yielded_count + 1
        if cand.type == "simp_en" then
            has_simp_en = true
        end
        yield(cand)
    end

    if has_simp_en or not seg or seg._end ~= #c_input then
        return
    end

    local body = extract_body(c_input, seg, env.prefix)
    local cand = build_converted_cand(body, seg, env.tips_en, yielded_count == 0)
    if cand then
        yield(cand)
    end
end

return {
    init = F.init,
    func = F.func,
    tags_match = F.tags_match,
    fini = F.fini,
    F = F,
    T = T,
}
