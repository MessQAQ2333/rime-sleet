-- 日文罗马字/全形罗马字/半形片假名/片假名/平假名转换模块
-- 改编自 oniondelta/Onion_Rime_Files filter_convert_japan_filter.lua
-- 自动适配 rime_sleet 挂载的 jaroomaji.kana（小写预设前缀 I / 大写预设前缀 II）及独立 jaroomaji.kana 方案。
--
-- 同时导出：
--   - lua_translator@*onion.convert_japan_filter*T  （关键：末尾附加 // 时由 translator 产出五种日文格式候选）
--   - lua_filter@*onion.convert_japan_filter        （与 *T 配合去重，或在独立挂载过滤场景下生效）
--
-- 用法：在假名输入末尾附加 `//`（例如 Ikonnichiha// 或 IIkonnichiha//）。

local H = require("onion/helpers")
local K = require("onion/convert_kana")

local function extract_body(c_input, seg, prefix)
    local seg_input = c_input:sub(seg.start + 1, seg._end)
    local plen = #(prefix or "")
    if plen == 0 then
        return seg_input
    end
    if seg.start >= plen and c_input:sub(seg.start - plen + 1, seg.start) == prefix then
        return seg_input
    end
    if seg_input:sub(1, plen) == prefix then
        return seg_input:sub(plen + 1)
    end
    return nil
end

local function yield_japan_candidates(body, suffix, seg, tips_jp)
    local jp_p = (tips_jp or "《日-固列》") .. body:upper() .. suffix
    local roma = Candidate("simp_jp", seg.start, seg._end, K.revise_t(body), "〔羅馬字〕")
    local roma_f = Candidate("simp_jp", seg.start, seg._end, K.fullshape_t(body), "〔全形羅馬字〕")
    yield(H.change_preedit(roma, jp_p))
    yield(H.change_preedit(roma_f, jp_p))

    local hw = K.halfwidth_kata_t(body)
    if not hw:match("%l") then
        local hwkata = Candidate("simp_jp", seg.start, seg._end, hw, "〔半形片假名〕")
        local kata = Candidate("simp_jp", seg.start, seg._end, K.kata_t(hw), "〔片假名〕")
        local hira = Candidate("simp_jp", seg.start, seg._end, K.hira_t(hw), "〔平假名〕")
        yield(H.change_preedit(hwkata, jp_p))
        yield(H.change_preedit(kata, jp_p))
        yield(H.change_preedit(hira, jp_p))
    else
        local no_kana = Candidate("simp_jp", seg.start, seg._end, "", "〔該拼寫無假名〕")
        yield(H.change_preedit(no_kana, jp_p))
    end
end

local function init_common(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    local schema_id = config and config:get_string("schema/schema_id") or ""
    local is_standalone = (schema_id == "jaroomaji.kana") or (schema_id:match("^jpnin1") ~= nil)
    local default_tags = is_standalone and { "abc" } or { "jaroomaji.kana", "japan" }

    env.tags = H.load_tags(config, "convert_japan_filter/tags", default_tags)
    if is_standalone then
        env.prefix = ""
    else
        env.prefix = (config and (config:get_string("jaroomaji.kana/prefix")
            or config:get_string("japan/prefix"))) or ""
    end
    env.tips_jp = (config and config:get_string("convert_japan_filter/tips")) or "《日-固列》"
end

local function fini_common(env)
    env.tags = nil
    env.prefix = nil
    env.tips_jp = nil
end

-- Translator：捕获末尾 // 或 //' 触发五种日文格式输出
local T = {
    init = init_common,
    fini = fini_common,
}

function T.func(input, seg, env)
    if not H.seg_has_any_tag(seg, env.tags or { "jaroomaji.kana", "japan" }) then
        return
    end
    if not input or not input:find("//", 1, true) then
        return
    end
    local body, suffix = input:match("^([-/a-zA-Z.,;']+)(//'?)$")
    if not body or body == "" then
        return
    end
    yield_japan_candidates(body, suffix, seg, env.tips_jp)
end

-- Filter：若 *T 已产出 simp_jp 候选则透传（保留纯净的五项列表），否则按需生成
local F = {
    init = init_common,
    fini = fini_common,
}

function F.tags_match(seg, env)
    return H.seg_has_any_tag(seg, env.tags or { "jaroomaji.kana", "japan" })
end

function F.func(inp, env)
    local context = env.engine.context
    local c_input = context.input or ""
    local comp = context.composition
    local seg = (comp and not comp:empty()) and comp:back() or nil

    if not seg or seg._end ~= #c_input then
        for cand in inp:iter() do yield(cand) end
        return
    end

    local seg_input = extract_body(c_input, seg, env.prefix)
    if not seg_input then
        for cand in inp:iter() do yield(cand) end
        return
    end
    local body, suffix = seg_input:match("^([-/a-zA-Z.,;']+)(//'?)$")
    if not body or body == "" then
        for cand in inp:iter() do yield(cand) end
        return
    end

    local has_simp_jp = false
    for cand in inp:iter() do
        if cand.type == "simp_jp" then
            has_simp_jp = true
            yield(cand)
        end
    end

    if not has_simp_jp then
        yield_japan_candidates(body, suffix, seg, env.tips_jp)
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
