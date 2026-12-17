idf_component_register(
    SRCS "app_main.c"
    INCLUDE_DIRS "."
    REQUIRES board_pins board_led board_input studio_ir lua_ir studio_wifi studio_http studio_protocol
             nvs_flash esp_psram esp_driver_usb_serial_jtag cjson esp_timer freertos
)
