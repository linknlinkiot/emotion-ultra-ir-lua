cmake_minimum_required(VERSION 3.16)

set(EXTRA_COMPONENT_DIRS
    "${CMAKE_CURRENT_LIST_DIR}/../linknlink-dev-components/board_input"
    "${CMAKE_CURRENT_LIST_DIR}/../linknlink-dev-components/board_led"
    "${CMAKE_CURRENT_LIST_DIR}/../linknlink-dev-components/lua_ir"
)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)

project(emotion_ultra_ir_lua)
