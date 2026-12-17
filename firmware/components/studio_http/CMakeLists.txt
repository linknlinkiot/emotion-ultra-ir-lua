idf_component_register(
    SRCS "studio_http.c"
    INCLUDE_DIRS "."
    EMBED_TXTFILES "web_ui.html"
    REQUIRES esp_http_server studio_protocol esp_psram cjson
)
