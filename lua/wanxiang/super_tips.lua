-- 万象家族 Lua：超级提示、表情、化学式、方程式、简码等直接上屏，不占用候选位置
-- 改编自 amzxyz/rime_wanxiang lua/wanxiang/super_tips.lua（适配 rime_sleet 与 Lua 5.5.1）
--
-- 配置示例：
-- super_tips:
--   tips_key: "slash"
--   cycle_key: "Control+slash"
--   prev_key: "Control+Shift+slash"
--   disabled_types: []
--   files:
--     - lua/data/tips_show.txt
--     - lua/data/tips_kaomoji.txt

local wanxiang = require("wanxiang/wanxiang")
local userdb = require("wanxiang/userdb")

local DB_NAME = "build/tips"
local DB_FORMAT_VERSION = "3"

local DEFAULT_PRESET = "lua/data/tips_show.txt"
local DEFAULT_USER = "lua/data/tips_user.txt"

local runtime_load_state = false

local META_KEY = {
    version = "db_format_version",
    disabled_types = "disabled_types_fingerprint",
    files_sig = "files_signature",
}

local function bytes_to_hex(data)
    local parts = {}
    for i = 1, #data do
        parts[i] = string.format("%02x", data:byte(i))
    end
    return table.concat(parts)
end

local function generate_files_signature(paths)
    local parts = {}

    for _, path in ipairs(paths) do
        local file, close = wanxiang.load_file_with_fallback(path, "rb")

        if file then
            local size = file:seek("end") or 0
            local head, middle, tail = "", "", ""

            if size > 0 then
                file:seek("set", 0)
                head = file:read(64) or ""

                file:seek("set", math.floor(size / 2))
                middle = file:read(64) or ""

                file:seek("set", math.max(0, size - 64))
                tail = file:read(64) or ""
            end

            close()
            parts[#parts + 1] = table.concat({
                tostring(size),
                bytes_to_hex(head),
                bytes_to_hex(middle),
                bytes_to_hex(tail),
            }, ":")
        end
    end

    return table.concat(parts, "|")
end

local function split_tip(value)
    local first, last = value:find("：", 1, true)
    local ascii = value:find(":", 1, true)
    if ascii and (not first or ascii < first) then first, last = ascii, ascii end
    if first then return value:sub(1, first - 1), value:sub(last + 1) end
end

local function is_disabled(value, disabled_types)
    -- Use the first separator; kaomoji payloads can themselves contain colons.
    local tip_type = split_tip(value)
    return tip_type and disabled_types[tip_type] == true or false
end

local function load_data_from_files(files, db, disabled_types)
    local values, seen, keys = {}, {}, {}
    for _, file_path in ipairs(files) do
        local file, close = wanxiang.load_file_with_fallback(file_path, "r")

        if file then
            for line in file:lines() do
                local pos = line:find("\t", 1, true)

                if pos and pos > 1 and pos < #line then
                    local value = line:sub(1, pos - 1)
                    local key = line:sub(pos + 1)

                    if key:sub(-1) == "\r" then key = key:sub(1, -2) end

                    if key ~= "" and not is_disabled(value, disabled_types) then
                        if not values[key] then
                            values[key], seen[key] = {}, {}
                            keys[#keys + 1] = key
                        end
                        if not seen[key][value] then
                            seen[key][value] = true
                            values[key][#values[key] + 1] = value
                        end
                    end
                end
            end

            close()
        end
    end

    for _, key in ipairs(keys) do
        if not db:update(key, table.concat(values[key], "\n")) then
            return false
        end
    end
    return true
end

local function init_database(config)
    local disabled_types = {}
    local disabled_keys = {}
    local disabled_list = config and config:get_list("super_tips/disabled_types")

    if disabled_list then
        for i = 0, disabled_list.size - 1 do
            local item = disabled_list:get_value_at(i)
            local value = item and item.value

            if value and value ~= "" then
                disabled_types[value] = true
                disabled_keys[#disabled_keys + 1] = value
            end
        end
    end

    table.sort(disabled_keys)
    local disabled_fingerprint = table.concat(disabled_keys, "|")

    local files = {}
    local files_list = config and config:get_list("super_tips/files")
    if files_list then
        for i = 0, files_list.size - 1 do
            local entry = files_list:get_value_at(i)
            local value = entry and entry:get_string()
            if value and value ~= "" then
                files[#files + 1] = value
            end
        end
    elseif config then
        local file_str = config:get_string("super_tips/files")
        if file_str and file_str ~= "" then
            files[#files + 1] = file_str
        end
    end

    if #files == 0 then files = { DEFAULT_PRESET, DEFAULT_USER } end

    local db = userdb.LevelDb(DB_NAME)
    if not db then return nil end

    if not db:loaded() and not db:open() then
        return nil
    end

    if runtime_load_state then
        return db
    end

    local signature = generate_files_signature(files)
    local db_version = db:meta_fetch(META_KEY.version) or ""
    local db_disabled = db:meta_fetch(META_KEY.disabled_types) or ""
    local db_signature = db:meta_fetch(META_KEY.files_sig) or ""

    local needs_rebuild = db_version ~= DB_FORMAT_VERSION
        or db_disabled ~= disabled_fingerprint
        or db_signature ~= signature

    if not needs_rebuild then
        runtime_load_state = true
        return db
    end

    local cleared = db:empty(true)

    if cleared == false
        or not load_data_from_files(files, db, disabled_types)
        or not db:meta_update(META_KEY.version, DB_FORMAT_VERSION)
        or not db:meta_update(META_KEY.disabled_types, disabled_fingerprint)
        or not db:meta_update(META_KEY.files_sig, signature)
    then
        return nil
    end
    runtime_load_state = true
    return db
end

local function release_database(env)
    env.tips_db = nil
    collectgarbage()
end

local function fetch_tip(db, key)
    local value = db:fetch(key)
    return (value and value ~= "") and value or nil
end

local function get_tip(env, key1, key2)
    local db = env.tips_db
    if not db then return nil end

    if key1 and key1 ~= "" then
        local value = fetch_tip(db, key1)
        if value then return value, key1 end
    end

    if key2 and key2 ~= "" and key2 ~= key1 then
        local value = fetch_tip(db, key2)
        if value then return value, key2 end
    end

    return nil
end

local function clear_current_tips(env)
    env.current_tips_key = nil
    env.current_tips = nil
    env.current_tip_idx = nil
    env.current_tips_candidate = nil
    env.current_tips_selection = nil
end

local function show_tip(segment, env)
    local tips = env.current_tips
    local idx = env.current_tip_idx
    local counter = #tips > 1 and (" " .. idx .. "/" .. #tips) or ""
    segment.prompt = "〔" .. tips[idx] .. counter .. "〕"
    env.last_prompt = segment.prompt
end

local function update_tips_prompt(context, env)
    local segment = context.composition:back()
    if not context:get_option("super_tips")
        or not context.input or context.input == "" or context.input:find("^›")
        or wanxiang.is_special_mode(context)
    then
        clear_current_tips(env)
        if segment and segment.prompt == env.last_prompt then segment.prompt = "" end
        env.last_prompt = ""
        return
    end
    -- 特殊模式（easy_en / jaroomaji.kana / radical_lookup / cangjie_lookup / calculator / punct 等）不覆写原 prompt
    if not segment then
        clear_current_tips(env)
        return
    end

    local candidate = context:get_selected_candidate()
    local cand_text = candidate and candidate.text or nil
    local genuine = candidate and candidate.get_genuine and candidate:get_genuine() or nil
    local genuine_text = genuine and genuine.text or nil

    local value, matched_key
    if segment.selected_index < env.engine.schema.page_size then
        value, matched_key = get_tip(env, context.input, cand_text)
        if not value and genuine_text and genuine_text ~= cand_text then
            value, matched_key = get_tip(env, genuine_text, nil)
        end
    else
        value, matched_key = get_tip(env, cand_text, genuine_text)
    end

    if value then
        local tips = {}
        for tip in value:gmatch("[^\n]+") do tips[#tips + 1] = tip end
        if matched_key ~= env.current_tips_key
            or cand_text ~= env.current_tips_candidate
            or segment.selected_index ~= env.current_tips_selection
        then
            env.current_tip_idx = 1
        end
        env.current_tips_key = matched_key
        env.current_tips = tips
        env.current_tips_candidate = cand_text
        env.current_tips_selection = segment.selected_index
        env.current_tip_idx = math.max(1, math.min(env.current_tip_idx or 1, #tips))
        show_tip(segment, env)
    else
        clear_current_tips(env)
        if segment.prompt == env.last_prompt then segment.prompt = "" end
        env.last_prompt = ""
    end
end

local P = {}

function P.init(env)
    local config = env.engine.schema.config
    env.tips_db = init_database(config)
    -- Rime canonicalizes modifier order (e.g. Shift+Control+slash).
    env.tips_key = KeyEvent(config:get_string("super_tips/tips_key") or "slash"):repr()
    env.cycle_key = KeyEvent(config:get_string("super_tips/cycle_key") or "Control+slash"):repr()
    env.prev_key = KeyEvent(config:get_string("super_tips/prev_key") or "Control+Shift+slash"):repr()
    env.last_prompt = env.last_prompt or ""

    env.tips_update_connection =
        env.engine.context.update_notifier:connect(function(context)
            update_tips_prompt(context, env)
        end)
end

function P.fini(env)
    if env.tips_update_connection then
        env.tips_update_connection:disconnect()
        env.tips_update_connection = nil
    end

    clear_current_tips(env)
    env.last_prompt = nil
    env.tips_key = nil
    env.cycle_key = nil
    env.prev_key = nil

    release_database(env)
end

function P.func(key, env)
    local noop = wanxiang.RIME_PROCESS_RESULTS.kNoop
    if key.release and key:release() then
        return noop
    end

    local context = env.engine.context

    if not context:get_option("super_tips")
        or wanxiang.is_special_mode(context)
    then
        return noop
    end

    local repr = key:repr()
    if repr ~= env.tips_key and repr ~= env.cycle_key and repr ~= env.prev_key then
        return noop
    end
    update_tips_prompt(context, env)
    local tips = env.current_tips
    local segment = context.composition:back()
    if not tips or not segment then return noop end

    if repr == env.cycle_key or repr == env.prev_key then
        if #tips < 2 then return noop end
        local step = repr == env.cycle_key and 1 or -1
        env.current_tip_idx = (env.current_tip_idx - 1 + step) % #tips + 1
        show_tip(segment, env)
        -- Notify the engine without clearing/retranslating the selected composition.
        context.caret_pos = context.caret_pos
        return wanxiang.RIME_PROCESS_RESULTS.kAccepted
    end

    local value = tips[env.current_tip_idx]
    local _, text = split_tip(value)
    -- Current presets have no separator padding; 空格 deliberately has a space payload.

    if not text or text == "" then
        return noop
    end

    env.engine:commit_text(text)
    context:clear()
    return wanxiang.RIME_PROCESS_RESULTS.kAccepted
end

return P
