LUA_ENGINE_DIR ?= /Users/linknlink/dev/projects/ir_in_flash/ir_decode/decode_lua/lua_engine
CC ?= cc
CFLAGS := -O2 -Wall -Wextra -I$(LUA_ENGINE_DIR)/inc -DLUA_USE_POSIX
LDFLAGS := -lm

LUA_SRCS := $(wildcard $(LUA_ENGINE_DIR)/src/*.c)
OBJDIR := obj
LUA_OBJS := $(patsubst $(LUA_ENGINE_DIR)/src/%.c,$(OBJDIR)/%.o,$(LUA_SRCS))

.PHONY: all clean

all: lua_eval

$(OBJDIR):
	mkdir -p $(OBJDIR)

$(OBJDIR)/%.o: $(LUA_ENGINE_DIR)/src/%.c | $(OBJDIR)
	$(CC) $(CFLAGS) -c $< -o $@

lua_eval: lua_eval.c $(LUA_OBJS)
	$(CC) $(CFLAGS) $^ -o $@ $(LDFLAGS)

clean:
	rm -rf $(OBJDIR) lua_eval
