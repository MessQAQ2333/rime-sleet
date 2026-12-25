-- Unicode
-- 复制自： https://github.com/shewer/librime-lua-script/blob/main/lua/component/unicode.lua
-- 示例：输入 U62fc 得到「拼」
-- 触发前缀默认为 recognizer/patterns/unicode 的第 2 个字符，即 U
-- 2024.02.26: 限定编码最大值
-- 2024.06.01: 部分变量初始化，条件语句调整。
-- 2026.01.19: 現在衹會匹配 "U+" 開頭的字符串

-- local path = 'recognizer/patterns/unicode'
local function unicode(input, seg, env)
    if not seg:has_tag("unicode") or input == '' then return end
    -- 获取 recognizer/patterns/unicode 的第 2 个字符作为触发前缀
    -- config:get_string(path) 可能取得 nil 造成error
    -- if not env.unicode_keyword then
    --     local pattern = env.engine.schema.config:get_string(path) or "UU"
    --     env.unicode_keyword = pattern:sub(2,2)
    -- end

    -- local ucodestr = input:match(env.unicode_keyword .. "(%x+)")
    local ucodestr = input:match("U%+(%x+)")
    if ucodestr and #ucodestr > 1 then
        local trimmed = ucodestr:gsub("^0+", "")
        local code = tonumber(ucodestr, 16)
        if #trimmed > 6 or not code or code < 0 or code > 0x10FFFF then
           yield(Candidate("unicode", seg.start, seg._end, "数值超限！", ""))
           return
        end
        if code >= 0xD800 and code <= 0xDFFF then
           yield(Candidate("unicode", seg.start, seg._end, "无效码点（代理区）", string.format("U+%x", code)))
           return
        end
        local text = utf8.char(code)
        yield(Candidate("unicode", seg.start, seg._end, text, string.format("U+%x", code)))
        if code < 0x10000 then
           for i = 0, 15 do
               local sub_code = code * 16 + i
               if sub_code <= 0x10FFFF and not (sub_code >= 0xD800 and sub_code <= 0xDFFF) then
                   local sub_text = utf8.char(sub_code)
                   yield(Candidate("unicode", seg.start, seg._end, sub_text, string.format("U+%x~%x", code, i)))
               end
           end
        end
    end
end

return unicode
