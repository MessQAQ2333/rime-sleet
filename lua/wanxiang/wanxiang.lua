---@diagnostic disable: undefined-global

-- 万象共用工具函数（适配 rime_sleet 系列方案与 Lua 5.5.1 / Unicode 17.0）
local wanxiang = {}

wanxiang.version = "v18.4.2-sleet"

wanxiang.RIME_PROCESS_RESULTS = {
    kRejected = 0,
    kAccepted = 1,
    kNoop = 2,
}

local frontends = {
    ["wanxiang.pinyin.ime"] = { "万象输入法", true },
    ["中州鹅"] = { "中州鹅", true },
    trime = { "同文输入法", true },
    lyraime = { "灵韵输入法", true },
    hamster = { "仓输入法", true },
    hamster3 = { "元书输入法", true },
    xime = { "曦码输入法" }, kime = { "曦码输入法", true },
    ["xime yao"] = { "曦码·曜" }, ximeche = { "曦码·澈" },
    rimes = { "犀术输入法" }, rimes_ios = { "犀术输入法", true },
    rabbit = { "玉兔毫" },
    weasel = { "小狼毫" }, squirrel = { "鼠须管" }, cobra = { "元书输入法（桌面）" },
    ["fcitx-rime"] = { "小企鹅输入法" }, ["ibus-rime"] = { "IBus Rime" },
}

local function mobile_path(path)
    return path:match("^/data/user/%d+/") or path:match("^/data/user_de/%d+/")
        or path:match("^/data/data/") or path:match("^/data/storage/") or path:match("^/data/media/%d+/")
        or path:match("^/sdcard/") or path:match("^/mnt/sdcard/") or path:match("^/storage/emulated/")
        or path:match("^/storage/self/primary/") or path:match("^/storage/%x%x%x%x%-%x%x%x%x/")
        or path:match("^/private/var/mobile/") or path:match("^/var/mobile/")
        or path:match("^/private/var/containers/") or path:match("^/var/containers/")
        or path:find("/library/developer/coresimulator/devices/", 1, true)
end

local frontend

function wanxiang.get_frontend_info()
    if frontend then return frontend end
    local raw = (rime_api and rime_api.get_distribution_code_name and rime_api.get_distribution_code_name()) or ""
    local code = raw:lower():gsub("\226\128\139", ""):match("^%s*(.-)%s*$")
    local declared = (rime_api and rime_api.get_distribution_name and rime_api.get_distribution_name()) or ""
    local user = ((rime_api and rime_api.get_user_data_dir and rime_api.get_user_data_dir()) or ""):lower()
    local shared = ((rime_api and rime_api.get_shared_data_dir and rime_api.get_shared_data_dir()) or ""):lower()
    local entry = frontends[code] or frontends[declared:lower()]
    local system = jit and jit.os and jit.os:lower()
    local mobile = (entry and entry[2]) or mobile_path(user) or mobile_path(shared)
        or system == "android" or system == "ios" or (os.getenv and os.getenv("ANDROID_ROOT") == "/system")
    local name = entry and entry[1]
    if not name then
        if declared ~= "" and declared:lower() ~= "rime" and declared:lower() ~= "default" then
            name = declared
        elseif user:find("app.flytype.hmos.bim", 1, true) or shared:find("app.flytype.hmos.bim", 1, true) then
            name = "超越输入法"
        else
            name = code ~= "" and code ~= "default" and raw or "Rime"
        end
    end
    frontend = {
        name = name,
        mobile = not not mobile,
        special_desktop = not mobile and (code == "squirrel" or code == "cobra"
            or (code == "fcitx-rime" and shared:find("/library/", 1, true) ~= nil)),
    }
    return frontend
end

function wanxiang.is_mobile_device()
    return wanxiang.get_frontend_info().mobile
end

function wanxiang.is_special_desktop()
    return wanxiang.get_frontend_info().special_desktop
end

function wanxiang.key_digit(code)
    if code >= 0x30 and code <= 0x39 then return code - 0x30 end
    if code >= 0xffb0 and code <= 0xffb9 then return code - 0xffb0 end
    return nil
end

function wanxiang.handle_prediction_key(key, env, ctx, seg)
    local result = wanxiang.RIME_PROCESS_RESULTS
    local mods = key.modifier
    if mods ~= 0 and mods ~= 2 and mods ~= 16 and mods ~= 18 then return result.kNoop end
    local digit = wanxiang.key_digit(key.keycode)
    if key.keycode == 0x20 then
        if wanxiang.is_mobile_device() and env.enable_predict_space then
            env.engine:commit_text(" ")
            ctx:clear()
            return result.kAccepted
        end
    elseif digit then
        if wanxiang.is_mobile_device() then
            ctx.composition:pop_back()
        else
            local size = env.engine.schema.page_size
            local offset = (digit + 9) % 10
            if offset < size then
                ctx:select(seg.selected_index - seg.selected_index % size + offset)
            end
            return result.kAccepted
        end
    end
    return result.kNoop
end

function wanxiang.is_pro_scheme(env)
    return env and env.engine and env.engine.schema and env.engine.schema.schema_id == "wanxiang_pro" or false
end

-- 以 tag 检测是否处于拆字 / 仓颉 / 反查模式（适配 rime_sleet）
function wanxiang.is_in_radical_mode(env)
    local comp = env and env.engine and env.engine.context and env.engine.context.composition
    if not comp or comp:empty() then
        return false
    end
    local seg = comp:back()
    return seg and (
        seg:has_tag("radical_lookup")
        or seg:has_tag("cangjie_lookup")
        or seg:has_tag("wanxiang_reverse")
    ) or false
end

-- 判断是否处于命令/功能模式（数字、Unicode、计算器、农历日期等）
function wanxiang.is_function_mode(context)
    if not context or not context.composition or context.composition:empty() then
        return false
    end

    local seg = context.composition:back()
    if not seg then return false end

    return seg:has_tag("number")
        or seg:has_tag("unicode")
        or seg:has_tag("calculator")
        or seg:has_tag("gregorian_to_lunar")
        or seg:has_tag("shijian")
end

-- 判断是否处于任意非主中文拼音的特殊分段模式
function wanxiang.is_special_mode(context)
    if not context or not context.composition or context.composition:empty() then
        return false
    end

    local seg = context.composition:back()
    if not seg then return false end

    return wanxiang.is_function_mode(context)
        or seg:has_tag("punct")
        or seg:has_tag("super_symbol")
        or seg:has_tag("radical_lookup")
        or seg:has_tag("cangjie_lookup")
        or seg:has_tag("easy_en")
        or seg:has_tag("jaroomaji.kana")
        or seg:has_tag("wanxiang_reverse")
end

function wanxiang.clone_candidate(candidate)
    local copy = Candidate(candidate.type, candidate.start, candidate._end, candidate.text, candidate.comment or "")
    copy.preedit = candidate.preedit
    copy.quality = candidate.quality
    return copy
end

function wanxiang.clear_array(items)
    if not items then return end
    for i = #items, 1, -1 do items[i] = nil end
end

function wanxiang.clear_map(items)
    if not items then return end
    for key in pairs(items) do items[key] = nil end
end

function wanxiang.file_exists(filename)
    local file = io.open(filename, "r")
    if not file then return false end
    file:close()
    return true
end

-- Unicode 17.0 CJK 汉字码位判断（支持至 Ext J U+323B0–U+3347F）
function wanxiang.is_han_codepoint(codepoint, include_radicals)
    return (codepoint >= 0x4E00 and codepoint <= 0x9FFF)    -- Basic
        or (codepoint >= 0x3400 and codepoint <= 0x4DBF)    -- Ext A
        or (codepoint >= 0x20000 and codepoint <= 0x2A6DF)  -- Ext B
        or (codepoint >= 0x2A700 and codepoint <= 0x2EE5F)  -- Ext C, D, E, F, I
        or (codepoint >= 0x30000 and codepoint <= 0x3347F)  -- Ext G, H, J (Unicode 17.0)
        or (codepoint >= 0xF900 and codepoint <= 0xFAFF)    -- Compatibility
        or (codepoint >= 0x2F800 and codepoint <= 0x2FA1F)  -- Compatibility Supplement
        or (include_radicals == true and codepoint >= 0x2E80 and codepoint <= 0x2FDF)
end

function wanxiang.IsChineseCharacter(text)
    if not text or text == "" then return false end
    local ok, cp = pcall(utf8.codepoint, text)
    if not ok or not cp then return false end
    return wanxiang.is_han_codepoint(cp, true)
end

local function is_absolute_path(path)
    if not path or path == "" then return false end
    local first = path:sub(1, 1)
    return first == "/" or first == "\\" or path:match("^[a-zA-Z]:[\\/]") ~= nil
end

function wanxiang.get_filename_with_fallback(filename)
    local _path = filename:gsub("^[\\/]+", "")
    local user_dir = rime_api and rime_api.get_user_data_dir and rime_api.get_user_data_dir() or ""

    if not is_absolute_path(user_dir) then
        return wanxiang.file_exists(filename) and filename or nil
    end

    local user_path = user_dir .. "/" .. _path
    if wanxiang.file_exists(user_path) then
        return user_path
    end

    local shared_dir = rime_api and rime_api.get_shared_data_dir and rime_api.get_shared_data_dir() or ""
    if not is_absolute_path(shared_dir) then
        return nil
    end
    local shared_path = shared_dir .. "/" .. _path
    if wanxiang.file_exists(shared_path) then
        return shared_path
    end
    return nil
end

function wanxiang.load_file_with_fallback(filename, mode)
    mode = mode or "r"
    local _filename = wanxiang.get_filename_with_fallback(filename)

    local file, err
    local function close()
        if not file then return end
        file:close()
        file = nil
    end

    if _filename then
        file, err = io.open(_filename, mode)
    end

    return file, close, err
end

local USER_ID_DEFAULT = "unknown"
function wanxiang.get_user_id()
    local user_id = (rime_api and rime_api.get_user_id and rime_api.get_user_id()) or USER_ID_DEFAULT
    if user_id ~= USER_ID_DEFAULT then return user_id end

    local user_data_dir = (rime_api and rime_api.get_user_data_dir and rime_api.get_user_data_dir()) or ""
    if user_data_dir == "" then return user_id end
    local installation_path = user_data_dir .. "/installation.yaml"
    local installation_file = io.open(installation_path, "r")
    if not installation_file then return user_id end

    for line in installation_file:lines() do
        local key, value = line:match('^([^#:]+):%s+"?([^"]%S+[^"])"?')
        if key == "installation_id" then
            user_id = value
            break
        end
    end

    installation_file:close()
    return user_id
end

local REGEX_DELIMITERS = { "#", "%", ";", "~", "|", "@", "/", "!", ",", "=", "_" }

function wanxiang.compile_regex(pattern)
    if type(pattern) ~= "string" or pattern == "" then
        return nil, "pattern must be a non-empty string"
    end

    if not Projection then
        return nil, "Projection unavailable"
    end

    local delimiter = nil
    for _, candidate in ipairs(REGEX_DELIMITERS) do
        if not pattern:find(candidate, 1, true) then
            delimiter = candidate
            break
        end
    end

    if not delimiter then
        return nil, "pattern contains every supported projection delimiter"
    end

    local projection = Projection()
    local rule = "erase" .. delimiter .. pattern .. delimiter
    local ok, loaded = pcall(function()
        return projection:load({ rule })
    end)

    if not ok then
        return nil, tostring(loaded)
    end
    if not loaded then
        return nil, "projection rejected pattern: " .. pattern
    end

    return {
        projection = projection,
        pattern = pattern,
    }
end

function wanxiang.regex_matches(matcher, input)
    if not matcher or not matcher.projection or type(input) ~= "string" then
        return false
    end
    if input == "" then
        return false
    end
    return matcher.projection:apply(input, true) == ""
end

wanxiang.INPUT_METHOD_MARKERS = {
    ["Ⅰ"] = "pinyin",
    ["Ⅱ"] = "zrm",
    ["Ⅲ"] = "flypy",
    ["Ⅳ"] = "mspy",
    ["Ⅴ"] = "sogou",
    ["Ⅵ"] = "abc",
    ["Ⅶ"] = "ziguang",
    ["Ⅷ"] = "pyjj",
    ["Ⅸ"] = "gbpy",
    ["Ⅺ"] = "zrlong",
    ["Ⅻ"] = "hxlong",
    ["Ⅿ"] = "ltsp",
    ["Ⅼ"] = "lxsq",
    ["Ⅽ"] = "dnsp",
    ["Ⅾ"] = "sdpy",
    ["ⅲ"] = "ⅲ",
    ["ⅱ"] = "t9",
    ["Ⅹ"] = "wxsp",
}

local INPUT_METHOD_MARKER_ORDER = {
    "Ⅰ", "Ⅱ", "Ⅲ", "Ⅳ", "Ⅴ", "Ⅵ", "Ⅶ", "Ⅷ",
    "Ⅸ", "Ⅹ", "Ⅺ", "Ⅻ", "Ⅿ", "Ⅼ", "Ⅽ", "Ⅾ", "ⅱ",
}

local INPUT_METHOD_MD_MARKER = "ⅲ"

local SLEET_DVORAK_SCHEMAS = {
    rime_sleet_hetu = true,
    rime_sleet_suhe = true,
    rime_sleet_xinghui = true,
    rime_sleet_yedu = true,
    rime_sleet_shizhai = true,
    rime_sleet_shane = true,
    rime_sleet_meixue = true,
    rime_sleet_chenxia = true,
}

function wanxiang.get_input_method_type(env)
    local schema_id = env and env.engine and env.engine.schema and env.engine.schema.schema_id or ""
    if schema_id == "rime_sleet" then
        return "pinyin"
    elseif schema_id == "rime_sleet_flypy" then
        return "flypy"
    elseif SLEET_DVORAK_SCHEMAS[schema_id] then
        return "dvorak"
    end

    local config = env and env.engine and env.engine.schema and env.engine.schema.config
    local algebra = config and config:get_list("speller/algebra")
    if not algebra then return "unknown" end

    local result_id = "unknown"
    local md = nil

    for i = 0, algebra.size - 1 do
        local value = algebra:get_value_at(i)
        local rule = value and value:get_string()

        if rule then
            if not md and rule:find(INPUT_METHOD_MD_MARKER, 1, true) then
                md = INPUT_METHOD_MD_MARKER
            end

            if result_id == "unknown" then
                for j = 1, #INPUT_METHOD_MARKER_ORDER do
                    local symbol = INPUT_METHOD_MARKER_ORDER[j]
                    if rule:find(symbol, 1, true) then
                        result_id = wanxiang.INPUT_METHOD_MARKERS[symbol]
                        break
                    end
                end
            end

            if result_id ~= "unknown" and md then break end
        end
    end

    if md then return result_id, md end
    return result_id
end

return wanxiang
