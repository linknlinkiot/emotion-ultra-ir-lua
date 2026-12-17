idf_component_register(
    SRCS "studio_ir.c"
    INCLUDE_DIRS "."
    REQUIRES board_pins board_led esp_driver_gpio esp_driver_ledc freertos esp_timer esp_psram
)
