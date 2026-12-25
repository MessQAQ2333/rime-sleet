-- Shared UserDb / LevelDb wrapper from amzxyz/rime_wanxiang (Lua 5.5.1 clean)
local META_KEY_PREFIX = "\001" .. "/"

local db_pool = setmetatable({}, { __mode = "v" })

local extends = {}

function extends:meta_fetch(key)
    return self._db:fetch(META_KEY_PREFIX .. key)
end

function extends:meta_update(key, value)
    return self._db:update(META_KEY_PREFIX .. key, value)
end

function extends:meta_erase(key)
    return self._db:erase(META_KEY_PREFIX .. key)
end

function extends:meta_query(prefix)
    return self._db:query(META_KEY_PREFIX .. prefix)
end

function extends:query_with(prefix, handler)
    local da = self._db:query(prefix)
    if da then
        for key, value in da:iter() do
            handler(key, value)
        end
    end
    da = nil
    collectgarbage()
end

function extends:empty(include_metafield)
    self:query_with("", function(key, _)
        local is_metafield = key:find(META_KEY_PREFIX, 1, true) == 1
        if include_metafield or not is_metafield then
            self._db:erase(key)
        end
    end)
end

local mt = {
    __index = function(wrapper, key)
        if extends[key] then
            return extends[key]
        end

        local real_db = wrapper._db
        local value = real_db[key]

        if type(value) == "function" then
            local method = function(_, ...)
                return value(real_db, ...)
            end
            rawset(wrapper, key, method)
            return method
        end

        return value
    end,
}

local userdb = {}

function userdb.UserDb(db_name, db_class)
    db_class = db_class or "userdb"
    local key = db_name .. "." .. db_class

    local db = db_pool[key]
    if not db then
        if UserDb then
            db = UserDb(db_name, db_class)
        elseif LevelDb then
            db = LevelDb(db_name)
        else
            return nil
        end
        db_pool[key] = db
    end

    local wrapper = {
        _db = db,
        _pool_key = key,
    }

    return setmetatable(wrapper, mt)
end

function userdb.LevelDb(db_name)
    return userdb.UserDb(db_name, "userdb")
end

function userdb.TableDb(db_name)
    return userdb.UserDb(db_name, "plain_userdb")
end

return userdb
