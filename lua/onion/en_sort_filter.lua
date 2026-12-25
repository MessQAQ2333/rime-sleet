-- Easy English 字母序排滤镜（改编自 oniondelta/Onion_Rime_Files filter_en_sort_filter.lua）
-- 仅对 easy_en tag（或独立 easy_en 方案的 abc tag）生效；由 en_sort 开关控制：
--   - en_sort = false（默认）：保持词典原序（词频/长度序）
--   - en_sort = true：输入 >= 3 个英文字母时按英汉词典字母顺序（不区分大小写，稳定严格弱序）重排
--
-- 可选 YAML 配置：
-- en_sort_filter:
--   tags: [easy_en]
--   min_length: 3
--   show_mode_tip: true   # 仅在 en_sort 开启时于 preedit 附加序排提示

local H = require("onion/helpers")

local M = {}

local function dict_order_less(a, b)
    local ta = a.text or ""
    local tb = b.text or ""
    local la = ta:lower()
    local lb = tb:lower()
    if la ~= lb then
        return la < lb
    end
    if ta ~= tb then
        return ta < tb
    end
    return false
end

-- 计算该分段内实际输入的英文长度：
-- affix_segmentor 已将 seg.start 移到 prefix 之后，此时无需再扣除 #prefix；
-- 仅当 seg 自身仍包含 prefix 时才扣除。
local function compute_typed_len(c_input, seg, prefix)
    local seg_len = seg._end - seg.start
    local plen = #(prefix or "")
    if plen == 0 then
        return seg_len
    end
    if seg.start >= plen and c_input:sub(seg.start - plen + 1, seg.start) == prefix then
        return seg_len
    end
    if c_input:sub(seg.start + 1, seg.start + plen) == prefix then
        return seg_len - plen
    end
    return seg_len
end

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    local schema_id = config and config:get_string("schema/schema_id") or ""
    local default_tags = (schema_id == "easy_en" or schema_id == "easy_en_lower")
        and { "abc" } or { "easy_en" }

    env.tags = H.load_tags(config, "en_sort_filter/tags", default_tags)
    env.prefix = (schema_id == "easy_en" or schema_id == "easy_en_lower")
        and "" or (config and config:get_string("easy_en/prefix") or "")
    env.min_length = (config and config:get_int("en_sort_filter/min_length")) or 3
    local show_tip = config and config:get_bool("en_sort_filter/show_mode_tip")
    env.show_mode_tip = (show_tip == nil) and true or show_tip
end

function M.tags_match(seg, env)
    return H.seg_has_any_tag(seg, env.tags or { "easy_en" })
end

function M.func(inp, env)
    local context = env.engine.context
    if not context:get_option("en_sort") then
        for cand in inp:iter() do
            yield(cand)
        end
        return
    end

    local comp = context.composition
    local seg = (comp and not comp:empty()) and comp:back() or nil
    if not seg then
        for cand in inp:iter() do
            yield(cand)
        end
        return
    end

    local typed_len = compute_typed_len(context.input or "", seg, env.prefix)
    if typed_len < (env.min_length or 3) then
        for cand in inp:iter() do
            if env.show_mode_tip and cand.preedit then
                yield(H.change_preedit(cand, cand.preedit .. "\t（序排：二字母以下按個排）"))
            else
                yield(cand)
            end
        end
        return
    end

    local cands = {}
    for cand in inp:iter() do
        cands[#cands + 1] = cand
    end

    if #cands > 1 then
        table.sort(cands, dict_order_less)
    end

    for i = 1, #cands do
        local cand = cands[i]
        if env.show_mode_tip and cand.preedit then
            yield(H.change_preedit(cand, cand.preedit .. "\t（序排：a~z）"))
        else
            yield(cand)
        end
    end
end

function M.fini(env)
    env.tags = nil
    env.prefix = nil
    env.min_length = nil
    env.show_mode_tip = nil
end

return M
