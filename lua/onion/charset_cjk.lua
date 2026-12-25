-- CJK 字符集滤镜（改编自 oniondelta/Onion_Rime_Files filter_charset_cjk.lua）
-- 更新至 Unicode 17.0（支持 Ext A–J 与兼容汉字），并通过 tag 限定范围，绝不误伤 easy_en / jaroomaji.kana。
--
-- 用法：
--   - lua_filter@*onion.charset_cjk                       # 默认为带开关版（开关名：only_cjk_filter）
--   - lua_filter@*onion.charset_cjk*charset_cjk_filter    # 无开关强制过滤扩展区
--   - lua_filter@*onion.charset_cjk*charset_comment_filter # 为候选附加 Unicode 区块注释
--
-- 可选 YAML 配置：
-- charset_cjk:
--   tags: [abc]

local H = require("onion/helpers")

local CHARSET = {
    CJK        = { first = 0x4E00,  last = 0x9FFF  }, -- CJK Unified Ideographs
    ExtA       = { first = 0x3400,  last = 0x4DBF  }, -- Extension A
    ExtB       = { first = 0x20000, last = 0x2A6DF }, -- Extension B
    ExtC       = { first = 0x2A700, last = 0x2B73F }, -- Extension C
    ExtD       = { first = 0x2B740, last = 0x2B81F }, -- Extension D
    ExtE       = { first = 0x2B820, last = 0x2CEAF }, -- Extension E
    ExtF       = { first = 0x2CEB0, last = 0x2EBEF }, -- Extension F
    ExtI       = { first = 0x2EBF0, last = 0x2EE5F }, -- Extension I (Unicode 15.1)
    ExtG       = { first = 0x30000, last = 0x3134F }, -- Extension G (Unicode 13.0)
    ExtH       = { first = 0x31350, last = 0x323AF }, -- Extension H (Unicode 15.0)
    ExtJ       = { first = 0x323B0, last = 0x3347F }, -- Extension J (Unicode 17.0)
    Compat     = { first = 0xF900,  last = 0xFAFF  }, -- CJK Compatibility Ideographs
    CompatSupp = { first = 0x2F800, last = 0x2FA1F }, -- CJK Compatibility Ideographs Supplement
}

local BLOCK_ORDER = {
    "CJK", "ExtA", "ExtB", "ExtC", "ExtD", "ExtE",
    "ExtF", "ExtI", "ExtG", "ExtH", "ExtJ", "Compat", "CompatSupp",
}

local function is_cjk_ext(cp)
    return (cp >= 0x3400 and cp <= 0x4DBF)   -- Ext A
        or (cp >= 0x20000 and cp <= 0x2A6DF) -- Ext B
        or (cp >= 0x2A700 and cp <= 0x2EE5F) -- Ext C, D, E, F, I
        or (cp >= 0x30000 and cp <= 0x3347F) -- Ext G, H, J (Unicode 17.0)
        or (cp >= 0xF900 and cp <= 0xFAFF)   -- Compatibility
        or (cp >= 0x2F800 and cp <= 0x2FA1F) -- Compatibility Supplement
end

-- 判断文本中是否包含任意 CJK 扩展区 / 兼容区字符。
-- 非汉字文本（英文、假名、标点、Emoji、空串）均返回 false，绝不误伤外语或符号候选。
local function contains_cjk_ext(text)
    if not text or text == "" then
        return false
    end
    for _, cp in utf8.codes(text) do
        if is_cjk_ext(cp) then
            return true
        end
    end
    return false
end

local function detect_block(cp)
    for i = 1, #BLOCK_ORDER do
        local name = BLOCK_ORDER[i]
        local r = CHARSET[name]
        if cp >= r.first and cp <= r.last then
            return name
        end
    end
    return nil
end

local function init_common(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    local ns = (env.name_space or "charset_cjk"):gsub("^%*", "")
    if ns == "onion.charset_cjk" or ns == "onion/charset_cjk" then
        ns = "charset_cjk"
    end
    env.tags = H.load_tags(config, ns .. "/tags", { "abc" })
end

local function tags_match_common(seg, env)
    return H.seg_has_any_tag(seg, env.tags or { "abc" })
end

local function fini_common(env)
    env.tags = nil
end

local function filter_always(input)
    for cand in input:iter() do
        if not contains_cjk_ext(cand.text) then
            yield(cand)
        end
    end
end

local function filter_plus(input, env)
    local context = env.engine.context
    if context:get_option("only_cjk_filter") then
        for cand in input:iter() do
            if not contains_cjk_ext(cand.text) then
                yield(cand)
            end
        end
    else
        for cand in input:iter() do
            yield(cand)
        end
    end
end

local function filter_comment(input)
    for cand in input:iter() do
        local text = cand.text or ""
        if text ~= "" then
            local ok, cp = pcall(utf8.codepoint, text)
            if ok and cp then
                local blk = detect_block(cp)
                if blk then
                    local genuine = cand.get_genuine and cand:get_genuine() or cand
                    local old = genuine.comment or ""
                    genuine.comment = old ~= "" and (old .. " " .. blk) or blk
                end
            end
        end
        yield(cand)
    end
end

local M = {
    init = init_common,
    func = filter_plus,
    tags_match = tags_match_common,
    fini = fini_common,
    charset_cjk_filter = {
        init = init_common,
        func = filter_always,
        tags_match = tags_match_common,
        fini = fini_common,
    },
    charset_cjk_filter_plus = {
        init = init_common,
        func = filter_plus,
        tags_match = tags_match_common,
        fini = fini_common,
    },
    charset_comment_filter = {
        init = init_common,
        func = filter_comment,
        tags_match = tags_match_common,
        fini = fini_common,
    },
    -- Export helpers for unit tests
    is_cjk_ext = is_cjk_ext,
    contains_cjk_ext = contains_cjk_ext,
    detect_block = detect_block,
}

return M
