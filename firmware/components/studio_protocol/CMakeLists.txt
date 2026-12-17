idf_component_register(
    SRCS "studio_protocol.c"
    INCLUDE_DIRS "."
    REQUIRES studio_ir lua_ir studio_wifi cjson esp_timer
)
