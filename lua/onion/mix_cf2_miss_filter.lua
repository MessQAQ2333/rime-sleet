-- 合并滤镜：charset_filter2 + missing_mark_filter
-- 改编自 oniondelta/Onion_Rime_Files filter_mix_cf2_miss_filter.lua
--
-- 功能：
--   1. 非 punct 段落（abc / radical_lookup / cangjie_lookup / add_user_dict）：
--      过滤 OpenCC 转换后残留的删除标记「᰼᰼」（character_range_bhjm 开启或默认清理标记）。
--   2. punct 段落：
--      补回因直上/OpenCC 丢失的标点注释（。→〔句點〕、〔/〕→〔六角括號〕、\t→〔Tab製表符〕），
--      以及 ascii_punct 开启时单引号 ' 强制输出半角候选。
--   3. 严格通过 tags_match 排除 easy_en 与 jaroomaji.kana；修复上游全局 seg_punct 泄漏。

local H = require("onion/helpers")

local DELETE_MARKER = "᰼᰼"
local DEFAULT_TAGS = { "abc", "punct", "radical_lookup", "cangjie_lookup", "add_user_dict" }

local PUNCT_MARKS = {
    ["。"] = "〔句點〕",
    ["〔"] = "〔六角括號〕",
    ["〕"] = "〔六角括號〕",
    ["\t"] = "〔Tab製表符〕",
}

local M = {}

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    env.tags = H.load_tags(config, "mix_cf2_miss_filter/tags", DEFAULT_TAGS)
    local always = config and config:get_bool("mix_cf2_miss_filter/always_strip_marker")
    env.always_strip_marker = (always == nil) and true or always
end

function M.tags_match(seg, env)
    return H.seg_has_any_tag(seg, env.tags or DEFAULT_TAGS)
end

function M.func(inp, env)
    local context = env.engine.context
    local comp = context.composition
    local seg = (comp and not comp:empty()) and comp:back() or nil
    local is_punct = seg ~= nil and seg:has_tag("punct")

    if not is_punct then
        local strip_enabled = env.always_strip_marker or context:get_option("character_range_bhjm")
        if strip_enabled then
            for cand in inp:iter() do
                local text = cand.text or ""
                if not text:find(DELETE_MARKER, 1, true) then
                    yield(cand)
                end
            end
        else
            for cand in inp:iter() do
                yield(cand)
            end
        end
        return
    end

    local c_input = context.input or ""
    local o_ascii_punct = context:get_option("ascii_punct")

    for cand in inp:iter() do
        local text = cand.text or ""
        local mark = PUNCT_MARKS[text]
        if mark then
            if not cand.comment or cand.comment == "" then
                yield(H.change_comment(cand, mark))
            else
                yield(cand)
            end
        elseif o_ascii_punct and c_input == "'" and text ~= "'" then
            yield(Candidate("simp_apostrophe", cand.start, cand._end, "'", "〔半角〕"))
        else
            yield(cand)
        end
    end
end

function M.fini(env)
    env.tags = nil
    env.always_strip_marker = nil
end

return M
