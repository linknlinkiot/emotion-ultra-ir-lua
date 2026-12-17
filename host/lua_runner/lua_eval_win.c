#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lauxlib.h"
#include "lua.h"
#include "lualib.h"

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: lua_eval.exe <script.lua> <info|eval ...|decode ...>\n");
        return 2;
    }

    lua_State *L = luaL_newstate();
    if (!L) return 1;
    luaL_openlibs(L);
    if (luaL_dofile(L, argv[1]) != LUA_OK) {
        fprintf(stderr, "load error: %s\n", lua_tostring(L, -1));
        lua_close(L);
        return 1;
    }

    if (strcmp(argv[2], "info") == 0) {
        lua_getglobal(L, "rmac_information");
        if (!lua_isfunction(L, -1) || lua_pcall(L, 0, 1, 0) != LUA_OK) {
            fprintf(stderr, "info error: %s\n", lua_tostring(L, -1));
            lua_close(L);
            return 1;
        }
        printf("%s\n", lua_tostring(L, -1));
        lua_close(L);
        return 0;
    }

    if (strcmp(argv[2], "eval") == 0 && argc >= 10) {
        lua_getglobal(L, "rmac_output");
        if (!lua_isfunction(L, -1)) {
            lua_close(L);
            return 1;
        }
        for (int i = 0; i < 7; ++i) {
            lua_pushinteger(L, strtoll(argv[3 + i], NULL, 10));
        }
        if (lua_pcall(L, 7, 1, 0) != LUA_OK || !lua_istable(L, -1)) {
            fprintf(stderr, "eval error: %s\n", lua_tostring(L, -1));
            lua_close(L);
            return 1;
        }
        lua_rawgeti(L, -1, 1);
        long long freq = (long long)lua_tointeger(L, -1);
        lua_pop(L, 1);
        lua_rawgeti(L, -1, 2);
        long long len = (long long)lua_tointeger(L, -1);
        lua_pop(L, 1);
        printf("{\"freq\":%lld,\"len\":%lld,\"pulses\":[", freq, len);
        for (long long i = 0; i < len; ++i) {
            lua_rawgeti(L, -1, (lua_Integer)(3 + i));
            long long v = (long long)lua_tointeger(L, -1);
            lua_pop(L, 1);
            printf("%s%lld", i == 0 ? "" : ",", v);
        }
        printf("]}\n");
        lua_close(L);
        return 0;
    }

    lua_close(L);
    return 2;
}
