-- 标点 preedit 与 ascii_punct 修正滤镜
-- 改编自 oniondelta/Onion_Rime_Files filter_punct_preedit_revise_filter.lua
--
-- 功能（仅作用于 punct tag）：
--   1. 在 ascii_punct 开启时，修正部分场景下分号（；）与冒号（：）未转为半角 ; / : 的问题。
--   2. 为缺少注释的 Tab 候选补齐「〔Tab製表符〕」注释。
--   3. 支持通过 YAML 配置自定义 punct preedit 后缀提示（可选）。

local H = require("onion/helpers")

local M = {}

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    env.tags = H.load_tags(config, "punct_preedit_revise_filter/tags", { "punct" })
end

function M.tags_match(seg, env)
    return H.seg_has_any_tag(seg, env.tags or { "punct" })
end

function M.func(inp, env)
    local context = env.engine.context
    local c_input = context.input or ""
    local o_ascii_punct = context:get_option("ascii_punct")

    local check_semi = o_ascii_punct and (c_input:match(";$") ~= nil) and (c_input:match(";;$") == nil)
    local check_colon = o_ascii_punct and ((c_input:match(":$") ~= nil) or (c_input:match(";;$") ~= nil))

    for cand in inp:iter() do
        local text = cand.text or ""
        if check_semi and text == "；" then
            yield(Candidate("simp_semicolon", cand.start, cand._end, ";", "〔半角〕"))
        elseif check_colon and text == "：" then
            yield(Candidate("simp_colon", cand.start, cand._end, ":", "〔半角〕"))
        elseif text == "\t" and (not cand.comment or cand.comment == "") then
            yield(H.change_comment(cand, "〔Tab製表符〕"))
        else
            yield(cand)
        end
    end
end

function M.fini(env)
    env.tags = nil
end

return M
