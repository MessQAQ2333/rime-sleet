-- v / V 模式符号单字符优先滤镜（改编自 iDvel/rime-ice lua/v_filter.lua）
-- 兼容全拼小写 v（symbols_v.yaml）与双拼 / Dvorak 大写 V（symbols_caps_v.yaml），并兼容 Lua 5.5.1。
--
-- 可选 YAML 配置：
-- v_filter:
--   prefix: "v"   # 或 "V"；省略时自动从 recognizer/patterns/punct 推断

local V_SPEC_SET = {
    ["0️⃣"] = true,
    ["1️⃣"] = true,
    ["2️⃣"] = true,
    ["3️⃣"] = true,
    ["4️⃣"] = true,
    ["5️⃣"] = true,
    ["6️⃣"] = true,
    ["7️⃣"] = true,
    ["8️⃣"] = true,
    ["9️⃣"] = true,
    ["Vs."] = true,
}

local M = {}

local function detect_prefix(config)
    if not config then
        return nil
    end

    local explicit = config:get_string("v_filter/prefix")
    if explicit and #explicit > 0 then
        return explicit
    end

    local punct_pat = config:get_string("recognizer/patterns/punct")
    if punct_pat then
        local ch = punct_pat:match("^%^([vV])")
        if ch then
            return ch
        end
    end

    return nil
end

function M.init(env)
    local config = env.engine and env.engine.schema and env.engine.schema.config or nil
    env.prefix = detect_prefix(config)
    env.v_spec_set = V_SPEC_SET
end

function M.func(input, env)
    local context = env.engine.context
    local code = context.input or ""
    local prefix = env.prefix
    local matched = false

    if prefix and #prefix > 0 then
        matched = (#code == #prefix + 1) and (code:sub(1, #prefix) == prefix)
    else
        local comp = context.composition
        local seg = (comp and not comp:empty()) and comp:back() or nil
        if seg and seg:has_tag("punct") and #code == 2 and code:find("^[vV]") then
            matched = true
        end
    end

    if matched then
        local spec = env.v_spec_set or V_SPEC_SET
        local deferred = {}
        for cand in input:iter() do
            local text = cand.text or ""
            if spec[text] then
                yield(cand)
            elseif utf8.len(text) == 1 then
                yield(cand)
            else
                deferred[#deferred + 1] = cand
            end
        end
        for i = 1, #deferred do
            yield(deferred[i])
        end
    else
        for cand in input:iter() do
            yield(cand)
        end
    end
end

function M.fini(env)
    env.prefix = nil
    env.v_spec_set = nil
end

return M
