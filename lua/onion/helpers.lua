-- Shared helper utilities adapted from oniondelta/Onion_Rime_Files
-- Clean Lua 5.5.1 implementation with zero global leaks.

local H = {}

function H.escape_pattern(s)
    if not s or s == "" then
        return ""
    end
    return (s:gsub("([%%%^%$%(%)%.%[%]%*%+%-%?])", "%%%1"))
end

function H.change_comment(cand, comment)
    local genuine = cand.get_genuine and cand:get_genuine() or cand
    genuine.comment = comment
    return cand
end

function H.change_preedit(cand, preedit)
    cand.preedit = preedit
    return cand
end

function H.utf8_sub(str, si, ei)
    if not str or str == "" then
        return ""
    end
    local total = utf8.len(str)
    if not total then
        return str:sub(si or 1, ei or #str)
    end

    si = si or 1
    ei = ei or total
    if si < 0 then si = total + si + 1 end
    if ei < 0 then ei = total + ei + 1 end
    if si < 1 then si = 1 end
    if ei > total then ei = total end
    if si > ei then return "" end

    local start_byte = utf8.offset(str, si)
    local next_byte = utf8.offset(str, ei + 1)
    if not start_byte then
        return ""
    end
    return str:sub(start_byte, (next_byte or (#str + 1)) - 1)
end

function H.get_os_name()
    if os.getenv("USERPROFILE") then
        return "Windows"
    end
    local home = os.getenv("HOME")
    if home then
        if home:sub(1, 7) == "/Users/" then
            return "Mac"
        elseif home:sub(1, 6) == "/home/" or home == "/root" then
            return "Linux"
        end
    end
    return "unknown"
end

function H.load_tags(config, key, defaults)
    local tags = {}
    local list = config and config:get_list(key) or nil
    if list and list.size > 0 then
        for i = 0, list.size - 1 do
            local item = list:get_value_at(i)
            local val = item and item.value
            if val and val ~= "" then
                tags[#tags + 1] = val
            end
        end
    end
    if #tags == 0 and defaults then
        for i = 1, #defaults do
            tags[i] = defaults[i]
        end
    end
    return tags
end

function H.seg_has_any_tag(seg, tags)
    if not seg or not tags then
        return false
    end
    for i = 1, #tags do
        if seg:has_tag(tags[i]) then
            return true
        end
    end
    return false
end

-- English case conversion helpers (from f_components/f_english_style.lua)
function H.english_s(en)
    if not en or en == "" then
        return ""
    end
    return (en:gsub("%./", " "))
end

function H.english_u_all(en)
    if not en or en == "" then
        return ""
    end
    local spaced = H.english_s(en)
    return (spaced:gsub("%l", string.upper))
end

function H.english_u1(en)
    if not en or en == "" then
        return ""
    end
    local spaced = H.english_s(en)
    return (spaced:gsub("^%l", string.upper))
end

function H.english_s2u(en)
    if not en or en == "" then
        return ""
    end
    local s = H.english_u1(en)
    s = s:gsub("^['.]%l", string.upper)
    s = s:gsub("[/-]%l", string.upper)
    s = s:gsub(" %l", string.upper)
    return s
end

-- Safe UTF-8 comment truncation (used by Onion filters when needed)
function H.truncate_comment(comment, max_chars, suffix)
    if not comment or comment == "" then
        return ""
    end
    max_chars = max_chars or 50
    suffix = suffix or "……《略》"
    local len = utf8.len(comment)
    if len and len > max_chars then
        return H.utf8_sub(comment, 1, max_chars) .. suffix
    elseif not len and #comment > max_chars then
        return comment:sub(1, max_chars) .. suffix
    end
    return comment
end

-- Semicolon-aware line-break helper (fixed local variables, zero globals)
function H.linebreak_comment(comment, max_chars, max_seg_len)
    if not comment or comment == "" then
        return ""
    end
    max_chars = max_chars or 50
    max_seg_len = max_seg_len or 10
    local total = utf8.len(comment)
    if not total or total <= max_chars then
        return comment
    end

    local text = comment
    local count = 0
    while true do
        local a, b = text:find("\n[^\n;]+;")
        if not a or not b then
            break
        end
        local front_part = text:sub(1, b)
        local back_part = text:sub(b + 1)
        local seg_len = utf8.len(front_part:sub(a + 1, b)) or 0
        if seg_len == 0 then
            break
        elseif seg_len > max_seg_len then
            text = front_part:gsub(";$", "\1\n") .. back_part
        else
            text = front_part:gsub(";$", "\1") .. back_part
        end
        count = count + 1
        if count > 7 then
            break
        end
    end

    if count > 0 then
        text = text:gsub("\1", ";")
    end
    return text
end

return H
