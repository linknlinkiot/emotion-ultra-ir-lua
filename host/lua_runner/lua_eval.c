#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "lauxlib.h"
#include "lua.h"
#include "lualib.h"

static int run_info(lua_State *L)
{
    lua_getglobal(L, "rmac_information");
    if (!lua_isfunction(L, -1)) {
        fprintf(stderr, "rmac_information() not found\n");
        return 1;
    }
    if (lua_pcall(L, 0, 1, 0) != LUA_OK) {
        fprintf(stderr, "lua error: %s\n", lua_tostring(L, -1));
        return 1;
    }
    const char *res = lua_tostring(L, -1);
    if (res == NULL) {
        fprintf(stderr, "rmac_information() did not return a string\n");
        return 1;
    }
    printf("%s\n", res);
    return 0;
}

static int run_eval(lua_State *L, int argc, char **argv)
{
    if (argc < 10) {
        fprintf(stderr,
                "usage: lua_eval <script.lua> eval <state> <mode> <speed> <direct> <temp> <key> <freq>\n");
        return 2;
    }
    const lua_Integer state = strtoll(argv[3], NULL, 10);
    const lua_Integer mode = strtoll(argv[4], NULL, 10);
    const lua_Integer speed = strtoll(argv[5], NULL, 10);
    const lua_Integer direct = strtoll(argv[6], NULL, 10);
    const lua_Integer temp = strtoll(argv[7], NULL, 10);
    const lua_Integer key = strtoll(argv[8], NULL, 10);
    const lua_Integer freq = strtoll(argv[9], NULL, 10);

    lua_getglobal(L, "rmac_output");
    if (!lua_isfunction(L, -1)) {
        fprintf(stderr, "rmac_output() not found\n");
        return 1;
    }
    lua_pushinteger(L, state);
    lua_pushinteger(L, mode);
    lua_pushinteger(L, speed);
    lua_pushinteger(L, direct);
    lua_pushinteger(L, temp);
    lua_pushinteger(L, key);
    lua_pushinteger(L, freq);

    if (lua_pcall(L, 7, 1, 0) != LUA_OK) {
        fprintf(stderr, "lua error: %s\n", lua_tostring(L, -1));
        return 1;
    }
    if (!lua_istable(L, -1)) {
        fprintf(stderr, "rmac_output() did not return a table\n");
        return 1;
    }

    lua_rawgeti(L, -1, 1);
    const lua_Integer out_freq = lua_tointeger(L, -1);
    lua_pop(L, 1);

    lua_rawgeti(L, -1, 2);
    const lua_Integer out_len = lua_tointeger(L, -1);
    lua_pop(L, 1);

    if (out_len < 0 || out_len > 16384) {
        fprintf(stderr, "invalid pulse len: %lld\n", (long long) out_len);
        return 1;
    }

    printf("{\"freq\":%lld,\"len\":%lld,\"pulses\":[",
           (long long) out_freq, (long long) out_len);
    for (lua_Integer i = 0; i < out_len; ++i) {
        lua_rawgeti(L, -1, 3 + i);
        const lua_Integer val = lua_tointeger(L, -1);
        lua_pop(L, 1);
        printf("%s%lld", (i == 0 ? "" : ","), (long long) val);
    }
    printf("]}\n");
    return 0;
}

static int run_decode(lua_State *L, int argc, char **argv)
{
    lua_getglobal(L, "get_air_paras");
    if (!lua_isfunction(L, -1)) {
        fprintf(stderr, "get_air_paras() not found\n");
        return 1;
    }
    const int n_args = argc - 3;
    for (int i = 0; i < n_args; ++i) {
        lua_pushinteger(L, strtoll(argv[3 + i], NULL, 0));
    }
    if (lua_pcall(L, n_args, 5, 0) != LUA_OK) {
        fprintf(stderr, "lua error: %s\n", lua_tostring(L, -1));
        return 1;
    }
    printf("{\"state\":%lld,\"mode\":%lld,\"speed\":%lld,\"direct\":%lld,\"temperature\":%lld}\n",
           (long long) lua_tointeger(L, -5),
           (long long) lua_tointeger(L, -4),
           (long long) lua_tointeger(L, -3),
           (long long) lua_tointeger(L, -2),
           (long long) lua_tointeger(L, -1));
    return 0;
}

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: %s <script.lua> <info|eval|decode ...>\n", argv[0]);
        return 2;
    }

    lua_State *L = luaL_newstate();
    if (L == NULL) {
        fprintf(stderr, "failed to create lua state\n");
        return 1;
    }
    luaL_openlibs(L);

    if (luaL_dofile(L, argv[1]) != LUA_OK) {
        fprintf(stderr, "failed to load %s: %s\n", argv[1], lua_tostring(L, -1));
        lua_close(L);
        return 1;
    }

    int rc = 2;
    if (strcmp(argv[2], "info") == 0) {
        rc = run_info(L);
    } else if (strcmp(argv[2], "eval") == 0) {
        rc = run_eval(L, argc, argv);
    } else if (strcmp(argv[2], "decode") == 0) {
        rc = run_decode(L, argc, argv);
    } else {
        fprintf(stderr, "unknown command: %s\n", argv[2]);
    }

    lua_close(L);
    return rc;
}
