-- 全能按键处理器（改编自 amzxyz/rime_wanxiang lua/wanxiang/super_processor.lua）
-- 整合：KP小键盘、字母选词、超强分词循环(')、重复限制、退格限制、声调回退、可选符号快打
-- 兼容 rime_sleet（全拼）、rime_sleet_flypy（小鹤双拼）及 8 个 Dvorak 八景双拼方案与 Lua 5.5.1。
--
-- 用法：在 engine/processors 列表首位添加 - lua_processor@*wanxiang.super_processor

local wanxiang = require("wanxiang/wanxiang")
local M = {}

local DOUBLE_PINYIN_TYPES = {
    zrm = true, flypy = true, mspy = true, sogou = true, abc = true,
    ziguang = true, pyjj = true, gbpy = true, wxsp = true,
    ltsp = true, lxsq = true, dnsp = true, sdpy = true, dvorak = true,
}

local KP_MAP = {
    [0xFFB1] = 1, [0xFFB2] = 2, [0xFFB3] = 3,
    [0xFFB4] = 4, [0xFFB5] = 5, [0xFFB6] = 6,
    [0xFFB7] = 7, [0xFFB8] = 8, [0xFFB9] = 9,
    [0xFFB0] = 0,
}

local LETTER_SEL_MAP = {
    [0x71] = 1, [0x77] = 2, [0x65] = 3, [0x72] = 4, [0x74] = 5,
    [0x79] = 6, [0x75] = 7, [0x69] = 8, [0x6F] = 9, [0x70] = 10,
}

local SYMBOL_DEFAULT = {
    q = "：", w = "？", e = "（", r = "）", t = "\t", y = "·", u = "『", i = "』", o = "〖", p = "〗",
    a = "！", s = "……", d = "、", f = "“", g = "”", h = "‘", j = "’", k = "【", l = "】",
    z = "。", x = "？", c = "！", v = "——", b = "%", n = "《", m = "》",
}

local INITIALS = "[bpmfdtnlgkhjqxrzcsywiu]"

local SEG_PATTERNS = {
    [3] = { all = { {2, 1}, {1, 2} } },
    [4] = { all = { {2, 2}, {1, 3}, {3, 1} } },
    [5] = { all = { {2, 3}, {3, 2} } },
    [6] = { all = { {2, 2, 2}, {3, 3} } },
    [7] = { all = { {2, 2, 3}, {2, 3, 2}, {3, 2, 2} } },
    [8] = { all = { {2, 2, 2, 2}, {2, 3, 3}, {3, 2, 3}, {3, 3, 2} } },
    [10] = { all = { {2, 2, 2, 2, 2} } },
}

-- 2. 核心辅助函数

local function escp(ch) return ch:gsub("(%W)", "%%%1") end
local function sum(a) local s = 0; for _, v in ipairs(a) do s = s + v end; return s end
local function key_of(a) return table.concat(a, ",") end
local function find_idx(list, key) for i, t in ipairs(list) do if key_of(t) == key then return i end end end

local function count_trailing(s, ch)
    local n = 0
    for i = #s, 1, -1 do
        if s:sub(i, i) == ch then n = n + 1 else break end
    end
    return n
end

local function strip_trailing(s, ch)
    return (s:gsub(escp(ch) .. "+$", ""))
end

local function strip_delims(s, md, ad)
    if md and md ~= "" then s = s:gsub(escp(md), "") end
    if ad and ad ~= "" then s = s:gsub(escp(ad), "") end
    return s
end

local function build_by_groups(core, ch_manual, groups)
    if not groups or #groups == 0 or sum(groups) ~= #core then return core end
    local out, i = {}, 1
    for gi, g in ipairs(groups) do
        out[#out + 1] = core:sub(i, i + g - 1)
        i = i + g
        if gi < #groups then out[#out + 1] = ch_manual end
    end
    return table.concat(out)
end

local function lens_from_string(s, md, ad)
    if not s or s == "" then return nil end
    local segs, buf = {}, {}
    local function flush()
        if #buf > 0 then
            segs[#segs + 1] = table.concat(buf)
            buf = {}
        end
    end
    for i = 1, #s do
        local c = s:sub(i, i)
        if c == md or c == ad or c == " " then
            flush()
        else
            local b = string.byte(c)
            if b and ((b >= 65 and b <= 90) or (b >= 97 and b <= 122)) then
                buf[#buf + 1] = string.char(b):lower()
            end
        end
    end
    flush()
    if #segs == 0 then return nil end
    local L = {}
    for _, seg in ipairs(segs) do L[#L + 1] = #seg end
    return L
end

local function get_cached_lens(env, ctx, md, ad)
    local L = env.seg_last_preedit_lens
    if L and type(L) == "table" and #L > 0 then return L end
    local seg = ctx.composition:back()
    local cand = seg and seg:get_selected_candidate() or nil
    return lens_from_string(cand and cand.preedit or nil, md, ad)
end

local function ulen(s)
    if not s or s == "" then return 0 end
    if utf8 and utf8.len then
        local ok, n = pcall(utf8.len, s)
        if ok and n then return n end
    end
    return #s
end

local function load_rime_regex_matchers(config, path)
    local matchers, seen = {}, {}
    local map = config and config:get_map(path)
    if not map then return matchers end

    local keys = map:keys()
    if not keys then return matchers end

    for i = 1, #keys do
        local value = map:get_value(keys[i])
        local regex = value and value.value
        if type(regex) == "string" and regex ~= "" and not seen[regex] then
            local matcher, err = wanxiang.compile_regex(regex)
            if matcher then
                seen[regex] = true
                matchers[#matchers + 1] = matcher
            elseif log and log.error then
                log.error(
                    "super_processor: failed to compile recognizer pattern '"
                    .. tostring(regex) .. "': " .. tostring(err)
                )
            end
        end
    end

    return matchers
end

local function is_function_code_after_digit(env, context, digit_char)
    if not context or not digit_char or digit_char == "" then return false end

    local input = (context.input or "") .. digit_char
    local matchers = env.kp_func_matchers
    if not matchers then return false end

    for _, matcher in ipairs(matchers) do
        if wanxiang.regex_matches(matcher, input) then
            return true
        end
    end

    return false
end

local function tail_rep(s)
    local last, n = s:sub(-1), 1
    for i = #s - 1, 1, -1 do
        if s:sub(i, i) == last then n = n + 1 else break end
    end
    return last, n
end

local function prompt(ctx, msg)
    local comp = ctx.composition
    if comp and not comp:empty() then comp:back().prompt = msg end
end

-- 压缩连续声调数字，保留最后一个（默认 7890，支持自定义 tone_digits）
local function compress_runs_keep_last(text, tone_digits)
    local digits = tone_digits or "7890"
    local pattern = "([" .. digits .. "])([" .. digits .. "]+)"
    local changed = false
    local out = text:gsub(pattern, function(_, tail)
        changed = true
        return tail:sub(-1)
    end)
    return out, changed
end

local function execute_quick_symbol(env, ctx, text)
    if not env.enable_quick_symbol then return false end
    if wanxiang.is_special_mode(ctx) then return false end
    local qkey = string.match(text, env.qs_trigger)
    if qkey then
        local symbol = env.qs_mapping[qkey]
        if symbol and symbol ~= "" then
            if type(symbol) == "string" and symbol:lower() == "repeat" then
                if env.qs_last_commit ~= "" then
                    env.engine:commit_text(env.qs_last_commit)
                end
            else
                env.engine:commit_text(symbol)
            end
            ctx:clear()
            return true
        end
    end
    return false
end

-- 3. 初始化与资源管理

function M.init(env)
    local engine = env.engine
    local config = engine.schema.config
    local context = engine.context

    env.enable_backspace_limit = true
    env.enable_seg_loop = true
    env.enable_tone_fallback = true
    env.enable_limit_repeated = true
    env.enable_predict_space = true
    env.enable_letter_select = true
    env.enable_quick_symbol = false
    env.tone_digits = "7890"
    env.max_repeat = 8
    env.max_segments = 40
    env.is_t9 = false
    env.is_double_pinyin = false
    env.even_code_pair_pattern = "^[a-z][a-z]$"
    env.speller_has_digit = {}

    if wanxiang.get_input_method_type then
        local im_type = wanxiang.get_input_method_type(env)
        env.is_t9 = (im_type == "t9")
        env.is_double_pinyin = (DOUBLE_PINYIN_TYPES[im_type] == true)
        if im_type == "mspy" or im_type == "sogou" or im_type == "ziguang" then
            env.even_code_pair_pattern = "^[a-z][a-z;]$"
        end
    end

    env.even_code_non_greedy = wanxiang.is_pro_scheme(env)

    if config then
        local alphabet = config:get_string("speller/alphabet") or ""
        for d = 0, 9 do
            local ds = tostring(d)
            if alphabet:find(ds, 1, true) then
                env.speller_has_digit[ds] = true
            end
        end

        local ok_bs, bs_val = pcall(function() return config:get_bool("super_processor/enable_backspace_limit") end)
        if ok_bs and bs_val ~= nil then env.enable_backspace_limit = bs_val end

        local ok_seg, seg_val = pcall(function() return config:get_bool("super_processor/enable_seg_loop") end)
        if ok_seg and seg_val ~= nil then env.enable_seg_loop = seg_val end

        local ok_tf, tf_val = pcall(function() return config:get_bool("super_processor/enable_tone_fallback") end)
        if ok_tf and tf_val ~= nil then env.enable_tone_fallback = tf_val end

        local ok_it, it_val = pcall(function() return config:get_bool("super_processor/enable_inline_tone") end)
        env.enable_inline_tone = (ok_it and it_val == true) or false

        local ok_td, td_val = pcall(function() return config:get_string("super_processor/tone_digits") end)
        if ok_td and td_val and td_val:match("^[0-9]+$") then env.tone_digits = td_val end

        local ok_ec, ec_val = pcall(function() return config:get_bool("super_processor/even_code_non_greedy") end)
        if ok_ec and ec_val ~= nil then env.even_code_non_greedy = env.even_code_non_greedy and ec_val end

        local ok_ps, ps_val = pcall(function() return config:get_bool("super_processor/enable_predict_space") end)
        if ok_ps and ps_val ~= nil then env.enable_predict_space = ps_val end

        local ok_ls, ls_val = pcall(function() return config:get_bool("super_processor/enable_letter_select") end)
        if ok_ls and ls_val ~= nil then env.enable_letter_select = ls_val end

        local ok_qs, qs_val = pcall(function() return config:get_bool("super_processor/enable_quick_symbol") end)
        if ok_qs and qs_val ~= nil then env.enable_quick_symbol = qs_val end

        local ok_lr_bool, lr_bool = pcall(function() return config:get_bool("super_processor/limit_repeated") end)
        local ok_lr_str, lr_str = pcall(function() return config:get_string("super_processor/limit_repeated") end)

        if ok_lr_bool and lr_bool == false then
            env.enable_limit_repeated = false
        elseif ok_lr_str and type(lr_str) == "string" then
            local str_trim = lr_str:match("^%s*(.-)%s*$")
            if str_trim == "" or str_trim:lower() == "false" then
                env.enable_limit_repeated = false
            else
                local p1, p2 = str_trim:match("^(%d+)%s*,%s*(%d+)$")
                if p1 and p2 then
                    env.max_repeat = tonumber(p1)
                    env.max_segments = tonumber(p2)
                end
            end
        end
    end

    -- [BackspaceLimit]
    env.bs_prev_len = -1
    env.bs_sequence = false

    -- [KpNumber]
    env.kp_page_size = (config and config:get_int("menu/page_size")) or engine.schema.page_size or 7
    local m = config and config:get_string("super_processor/kp_number_mode") or "select"
    env.kp_mode = (m == "auto" or m == "compose" or m == "select") and m or "select"
    env.kp_func_matchers = load_rime_regex_matchers(config, "recognizer/patterns")

    -- [LetterSelector]
    env.ls_active = false
    env.ls_schema_id = engine.schema.schema_id
    env.ls_page_size = engine.schema.page_size or env.kp_page_size
    env.ls_select_keys = ("qwertyuiop"):sub(1, env.ls_page_size)

    -- [ToneFallback]
    env.tone_state = "idle"
    env.lookup_key = (config and (config:get_string("wanxiang_lookup/key") or config:get_string("key_binder/search"))) or "`"

    -- [QuickSymbol]
    env.qs_trigger = "^([a-z])/$"
    if config then
        local ok, s = pcall(function() return config:get_string("quick_symbol_text/trigger") end)
        if ok and type(s) == "string" and #s > 0 then env.qs_trigger = s end
    end
    env.qs_mapping = {}
    for k, v in pairs(SYMBOL_DEFAULT) do env.qs_mapping[k] = v end
    local ok_map, map = pcall(function() return config and config:get_map("quick_symbol_text/symkey") end)
    if ok_map and map then
        local ok_keys, keys = pcall(function() return map:keys() end)
        if ok_keys and keys then
            for _, key in ipairs(keys) do
                local v = config:get_string("quick_symbol_text/symkey/" .. key)
                if v then env.qs_mapping[tostring(key)] = v end
            end
        end
    end
    env.qs_last_commit = ""

    -- [SuperSegmentation]
    local delim = (config and config:get_string("speller/delimiter")) or " '"
    env.seg_auto_delim = delim:sub(1, 1)
    env.seg_manual_delim = delim:sub(2, 2)
    env.seg_core = nil
    env.seg_start_idx = nil
    env.seg_N = nil
    env.seg_base = nil

    -- 统一 Update Notifier
    env.conn_update = context.update_notifier:connect(function(ctx)
        local input = ctx.input or ""

        -- A. [ToneFallback] 执行连续声调压缩
        if env.enable_tone_fallback then
            local t_state = env.tone_state or "idle"
            env.tone_state = "idle"

            if t_state == "compress" and input ~= "" then
                local caret = (ctx.caret_pos ~= nil) and ctx.caret_pos or #input
                if caret < 0 then caret = 0 end
                if caret > #input then caret = #input end

                local left = (caret > 0) and input:sub(1, caret) or ""
                local left_new, changed = compress_runs_keep_last(left, env.tone_digits)

                if changed then
                    if caret > 0 then ctx:pop_input(caret) end
                    if #left_new > 0 then ctx:push_input(left_new) end
                    input = ctx.input or ""
                end
            end
        end

        -- B. [SuperSegmentation] 缓存分段长度
        local seg = (not ctx.composition:empty()) and ctx.composition:back() or nil
        local cand = seg and seg:get_selected_candidate() or nil
        local pre = cand and cand.preedit or nil
        env.seg_last_preedit_lens = lens_from_string(pre, env.seg_manual_delim, env.seg_auto_delim)
        env.seg_last_input_caret = input
        env.seg_last_caret_pos = ctx.caret_pos

        -- C. [LetterSelector] 仅在数字金额、农历日期 N+数字、v/V+数字 符号时启用字母选词
        local was_active = env.ls_active
        env.ls_active = false
        if env.enable_letter_select and seg then
            local numeric_symbol = seg:has_tag("punct")
                and (input:match("^[vV]%d+$") ~= nil or input:match("^/%d+$") ~= nil)
            local ndate_input = (seg:has_tag("gregorian_to_lunar") or seg:has_tag("shijian"))
                and #input >= 2 and #input <= 9
                and input:match("^N%d+$") ~= nil

            if seg:has_tag("number") or ndate_input or numeric_symbol then
                env.ls_active = true
            end
        end

        if env.ls_active ~= was_active then
            local schema = env.engine.schema
            if schema.schema_id == env.ls_schema_id then
                if env.ls_active then
                    env.ls_default_select_keys = schema.select_keys
                    schema.select_keys = env.ls_select_keys
                elseif schema.select_keys == env.ls_select_keys then
                    schema.select_keys = env.ls_default_select_keys
                end
            end
        end

        -- D. [KpNumber]
        env.kp_is_composing = ctx:is_composing()
        env.kp_has_menu = ctx:has_menu()

        -- E. [QuickSymbol]
        execute_quick_symbol(env, ctx, input)
    end)

    env.conn_commit = context.commit_notifier:connect(function(ctx)
        local t = ctx:get_commit_text()
        if t ~= "" then env.qs_last_commit = t end
    end)
end

function M.fini(env)
    if env.conn_update then env.conn_update:disconnect(); env.conn_update = nil end
    if env.conn_commit then env.conn_commit:disconnect(); env.conn_commit = nil end
    env.kp_func_matchers = nil
    env.qs_mapping = nil
    env.speller_has_digit = nil
end

-- 4. 逻辑分发处理

local function handle_quick_symbol_intercept(key, env, ctx)
    if not env.enable_quick_symbol then return false end
    local kc = key.keycode
    if kc < 0x20 or kc > 0x7E then return false end

    local input = ctx.input or ""
    local next_input = input .. string.char(kc)
    return execute_quick_symbol(env, ctx, next_input)
end

local function handle_segmentation(key, env, ctx)
    if not env.enable_seg_loop then return false end
    if not env.seg_manual_delim or env.seg_manual_delim == "" then return false end

    if key.keycode ~= string.byte(env.seg_manual_delim) then
        env.seg_core, env.seg_start_idx, env.seg_N, env.seg_base = nil, nil, nil, nil
        return false
    end
    if ctx.composition:empty() then return false end

    -- 非主中文拼音模式（如 easy_en 的 don't、radical_lookup / cangjie_lookup 的后缀 '）不拦截 '
    if wanxiang.is_special_mode(ctx) then
        env.seg_core, env.seg_start_idx, env.seg_N, env.seg_base = nil, nil, nil, nil
        return false
    end

    local last_input = env.seg_last_input_caret or ctx.input or ""
    local last_caret = env.seg_last_caret_pos
    if not last_caret or last_caret ~= ulen(last_input) then
        env.seg_core, env.seg_start_idx, env.seg_N, env.seg_base = nil, nil, nil, nil
        return false
    end

    local md = env.seg_manual_delim
    local before = ctx.input or ""
    local after = before .. md
    local tlen = count_trailing(after, md)
    local head = strip_trailing(after, md)
    local core = strip_delims(head, md, env.seg_auto_delim)
    local N = #core
    local conf = SEG_PATTERNS[N]
    if N > 10 then
        local groups_2 = {}
        for _ = 1, math.floor(N / 2) do groups_2[#groups_2 + 1] = 2 end
        if N % 2 ~= 0 then groups_2[#groups_2 + 1] = N % 2 end

        local groups_3 = {}
        for _ = 1, math.floor(N / 3) do groups_3[#groups_3 + 1] = 3 end
        if N % 3 ~= 0 then groups_3[#groups_3 + 1] = N % 3 end

        conf = { all = { groups_2, groups_3 } }
    end
    if env.seg_core ~= core or env.seg_N ~= N then
        env.seg_core = core
        env.seg_N = N
        env.seg_start_idx = nil
        env.seg_base = nil
    end

    if env.seg_base == nil then env.seg_base = head end

    if conf and env.seg_start_idx == nil then
        local start_idx = 0
        local L = get_cached_lens(env, ctx, md, env.seg_auto_delim)
        if not (L and sum(L) == N) then L = lens_from_string(head, md, env.seg_auto_delim) end
        if L and sum(L) == N then
            local idx = find_idx(conf.all, key_of(L))
            if idx then start_idx = idx end
        end
        env.seg_start_idx = start_idx
    end

    if tlen == 1 then
        ctx.input = after
        return true
    end

    if not conf then
        ctx.input = after
        return true
    end

    local m = #conf.all
    local k = tlen - 1

    local function restore()
        ctx.input = (env.seg_base or head) .. md
        env.seg_core, env.seg_start_idx, env.seg_N, env.seg_base = core, nil, N, nil
    end

    if env.seg_start_idx and env.seg_start_idx ~= 0 then
        local r = k % m
        if r == 0 then restore(); return true end
        local idx = ((env.seg_start_idx - 1 + r) % m) + 1
        local rebuilt = build_by_groups(core, md, conf.all[idx])
        ctx.input = rebuilt .. md:rep(tlen)
        return true
    else
        local r = k % (m + 1)
        if r == 0 then restore(); return true end
        local idx = ((r - 1) % m) + 1
        local rebuilt = build_by_groups(core, md, conf.all[idx])
        ctx.input = rebuilt .. md:rep(tlen)
        return true
    end
end

local function handle_backspace(key, env, ctx)
    if not env.enable_backspace_limit then return false end

    local kc = key.keycode
    if kc ~= 0xFF08 or key:release() then
        env.bs_sequence = false
        env.bs_prev_len = -1
        return false
    end

    local cur_len = ctx.input and #ctx.input or 0
    if env.bs_sequence then
        if not wanxiang.is_mobile_device() and not wanxiang.is_special_desktop() then
            if env.bs_prev_len == 1 and cur_len == 0 then
                return true
            end
        end
        env.bs_prev_len = cur_len
        return false
    end
    env.bs_sequence = true
    env.bs_prev_len = cur_len
    return false
end

local function handle_limit_repeat(key, env, ctx)
    if not env.enable_limit_repeated then return false end
    if wanxiang.is_special_mode(ctx) then return false end

    local kc = key.keycode
    if not (kc >= 0x61 and kc <= 0x7A) then return false end

    local cand = ctx:get_selected_candidate()
    local preedit = cand and (cand.preedit or (cand.get_genuine and cand:get_genuine().preedit)) or ""
    local segs = 1
    for _ in preedit:gmatch("[%'%s]") do segs = segs + 1 end

    local ch = string.char(kc)
    local input = ctx.input or ""
    local nxt = input .. ch
    local last, rep_n = tail_rep(nxt)

    if last:match(INITIALS) and rep_n > env.max_repeat then
        prompt(ctx, " 〔已超最大重复声母〕")
        return true
    end

    if segs >= env.max_segments then
        prompt(ctx, " 〔已超最大输入长度〕")
        return true
    end
    return false
end

local function even_code_boundary(env, ctx, cand)
    if not env.even_code_non_greedy or not env.is_double_pinyin or not cand then return nil end
    local input, sep = ctx.input or "", env.seg_manual_delim
    if not sep or #sep ~= 1 or ctx.caret_pos ~= #input or ctx.composition:empty() then return nil end

    local seg = ctx.composition:back()
    if cand.start ~= seg.start or cand._end >= #input or cand.type == "completion" then return nil end

    local raw = input:sub(seg.start + 1)
    local lead = raw:sub(1, 1) == sep and 1 or 0
    local letters = raw:sub(lead + 1)
    if #letters == 0 or #letters % 2 ~= 0 then return nil end
    for i = 1, #letters, 2 do
        if not letters:sub(i, i + 1):match(env.even_code_pair_pattern) then return nil end
    end

    local txt = cand.text or ""
    local syllables = utf8.len(txt)
    if not syllables or syllables == 0 or txt:match("[%w%p]") then return nil end
    local spans = cand:spans()
    if not spans or spans:count_between(cand.start, cand._end) ~= syllables then return nil end

    local boundary = seg.start + lead + syllables * 2
    if cand._end ~= boundary + 1 then return nil end
    return boundary
end

local function apply_even_code_protection(env, ctx, cand, confirm)
    local boundary = even_code_boundary(env, ctx, cand)
    if not boundary then return false end

    local input, old_end = ctx.input, cand._end
    cand._end = boundary
    if not confirm() then
        cand._end = old_end
        return false
    end
    if ctx.input == input then
        ctx.input = input:sub(1, boundary) .. env.seg_manual_delim .. input:sub(boundary + 1)
    end
    return true
end

local function select_with_even_code_protection(env, ctx, seg, index, only_protected)
    local cand = seg and seg:get_candidate_at(index)
    if cand and apply_even_code_protection(env, ctx, cand, function() return ctx:select(index) end) then
        return true
    end
    return (not only_protected) and ctx:select(index) or false
end

local function handle_even_code_space(key, env, ctx)
    if key:shift() or key:ctrl() or key:alt() or key:super() or not ctx:has_menu() then return false end
    local cand = ctx:get_selected_candidate()
    return cand and apply_even_code_protection(env, ctx, cand,
        function() return ctx:confirm_current_selection() end) or false
end

local function handle_letter_select(key, env, ctx)
    if not env.ls_active then return false end
    if key:ctrl() or key:alt() or key:super() then return false end
    local idx = LETTER_SEL_MAP[key.keycode]
    if not idx then return false end

    if ctx.composition:empty() then return false end
    local seg = ctx.composition:back()
    if not seg or not seg.menu then return false end

    local page_size = env.ls_page_size
    if idx > page_size then return false end

    local sel_index = seg.selected_index or 0
    local page_start = math.floor(sel_index / page_size) * page_size
    local count = seg.menu:prepare(page_start + idx)
    local index = page_start + idx - 1
    if index >= count then return false end

    return select_with_even_code_protection(env, ctx, seg, index)
end

local function handle_number_logic(key, env, ctx)
    local kc = key.keycode
    local input = ctx.input or ""
    local r = key:repr() or ""
    local kp_num = KP_MAP[kc]

    -- A. 小键盘数字键
    if kp_num ~= nil then
        if key:ctrl() or key:alt() or key:super() or key:shift() then return false end

        if env.enable_tone_fallback then
            env.tone_state = "skip"
        end
        local ch = tostring(kp_num)
        if is_function_code_after_digit(env, ctx, ch) then
            if ctx.push_input then ctx:push_input(ch) else ctx.input = input .. ch end
            return true
        end

        if env.kp_mode == "select" then
            if ctx:has_menu() and kp_num >= 1 and kp_num <= env.kp_page_size then
                local seg = ctx.composition:back()
                local page_start = math.floor((seg.selected_index or 0) / env.kp_page_size)
                    * env.kp_page_size
                local index = page_start + kp_num - 1
                if select_with_even_code_protection(env, ctx, seg, index, true) then
                    return true
                end
            end
            return false
        end

        if env.kp_mode == "auto" then
            if env.kp_is_composing then
                if ctx.push_input then ctx:push_input(ch) else ctx.input = input .. ch end
                return true
            else
                return false
            end
        else
            if ctx.push_input then ctx:push_input(ch) else ctx.input = input .. ch end
            return true
        end
    end

    -- B. 主键盘数字键
    local digit_str = r:match("^[0-9]$") and r or nil
    if digit_str then
        if key:ctrl() or key:alt() or key:super() then return false end

        if env.is_t9 then
            if env.enable_tone_fallback then env.tone_state = "idle" end
            return false
        end

        local is_postfix_lookup = input:find(env.lookup_key, 1, true)
            and not wanxiang.is_in_radical_mode(env)

        -- 后置反查（如 ma`7 / nihao`99）中的声调数字键：允许输入 7/8/9/0 进入 super_lookup 声调筛选
        if is_postfix_lookup and env.enable_tone_fallback and env.tone_digits:find(digit_str, 1, true) then
            local lk_esc = escp(env.lookup_key)
            local after_lk = input:match(lk_esc .. "([^" .. lk_esc .. "]*)$") or ""
            local d_num = tonumber(digit_str)
            local exceeds_page = (d_num == 0) or (d_num > env.kp_page_size)
            if after_lk == "" or after_lk:match("^[" .. env.tone_digits .. "]+$") or exceeds_page then
                env.tone_state = "idle"
                if ctx.push_input then ctx:push_input(digit_str) else ctx.input = input .. digit_str end
                return true
            end
        end

        if env.enable_tone_fallback then
            local is_func_mode = wanxiang.is_function_mode(ctx)
            local cand = ctx:get_selected_candidate()
            local is_first_cand_has_eng = cand and (cand.text:match("[a-zA-Z]") ~= nil) or false

            if is_postfix_lookup or is_func_mode or is_first_cand_has_eng then
                env.tone_state = "idle"
            else
                env.tone_state = "compress"
                local caret = (ctx.caret_pos ~= nil) and ctx.caret_pos or #input
                if caret > #input then caret = #input end
                local left = (caret > 0) and input:sub(1, caret) or ""
                local _, changed = compress_runs_keep_last(left, env.tone_digits)
                if changed then return true end
            end
        end

        if is_function_code_after_digit(env, ctx, digit_str) then
            if ctx.push_input then ctx:push_input(digit_str) else ctx.input = input .. digit_str end
            return true
        end

        -- 若方案启用了行内数字声调（enable_inline_tone=true）且 speller/alphabet 含该数字，交由 speller 处理
        if env.enable_inline_tone and env.speller_has_digit and env.speller_has_digit[digit_str] then
            return false
        end

        -- 常规候选选词（仅当该候选索引实际存在时才接管，避免吞键）
        if env.kp_has_menu then
            local d = tonumber(digit_str)
            if d == 0 then d = 10 end
            if d and d >= 1 and d <= env.kp_page_size then
                local comp = ctx.composition
                if comp and not comp:empty() then
                    local seg = comp:back()
                    local menu = seg and seg.menu
                    if menu and not menu:empty() then
                        local sel_index = seg.selected_index or 0
                        local page_start = math.floor(sel_index / env.kp_page_size) * env.kp_page_size
                        local index = page_start + (d - 1)
                        local count = menu:prepare(index + 1)
                        if index < count then
                            return select_with_even_code_protection(env, ctx, seg, index)
                        end
                    end
                end
            end
            -- 当 alphabet 为支持后置声调反查(`7/`8/`9/`0)而包含数字、但当前未处于反查且未开启行内数字声调时，
            -- 避免 8/9/0 被 speller 当成拼音码吞入组成无效编码，直接上屏当前候选并输出该数字。
            if env.speller_has_digit and env.speller_has_digit[digit_str] and not is_postfix_lookup then
                ctx:commit()
                env.engine:commit_text(digit_str)
                return true
            end
            return false
        end
    else
        if env.enable_tone_fallback then
            env.tone_state = "idle"
        end
    end

    return false
end

-- 5. 主入口函数
function M.func(key, env)
    local ctx = env.engine.context
    local noop = wanxiang.RIME_PROCESS_RESULTS.kNoop
    local accepted = wanxiang.RIME_PROCESS_RESULTS.kAccepted

    if key:release() then
        handle_backspace(key, env, ctx)
        return noop
    end

    local kc = key.keycode
    if ctx.caret_pos == 0 and ctx.input == "" then
        local seg = (not ctx.composition:empty()) and ctx.composition:back() or nil
        if seg and seg:has_tag("prediction") then
            return wanxiang.handle_prediction_key(key, env, ctx, seg)
        end
    end

    if kc == 0x20 and handle_even_code_space(key, env, ctx) then
        return accepted
    end

    if handle_quick_symbol_intercept(key, env, ctx) then
        return accepted
    end

    if kc == 0xFF08 then
        if handle_backspace(key, env, ctx) then return accepted end
    end

    if kc == 0x27 then
        if handle_segmentation(key, env, ctx) then return accepted end
    end

    if kc >= 0x61 and kc <= 0x7A then
        if handle_limit_repeat(key, env, ctx) then return accepted end
    end

    if env.ls_active and (LETTER_SEL_MAP[kc] ~= nil) then
        if handle_letter_select(key, env, ctx) then return accepted end
    end

    if (kc >= 0xFFB0 and kc <= 0xFFB9) or (kc >= 0x30 and kc <= 0x39) then
        if handle_number_logic(key, env, ctx) then return accepted end
    else
        if env.enable_tone_fallback then
            env.tone_state = "idle"
        end
    end

    return noop
end

-- 导出纯辅助函数供单元测试验证
M.compress_runs_keep_last = compress_runs_keep_last
M.build_by_groups = build_by_groups

return M
