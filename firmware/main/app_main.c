#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "board_input.h"
#include "board_led.h"
#include "cJSON.h"
#include "driver/usb_serial_jtag.h"
#include "driver/usb_serial_jtag_vfs.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_psram.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "nvs_flash.h"
#include "studio_http.h"
#include "studio_ir.h"
#include "lua_ir.h"
#include "studio_protocol.h"
#include "studio_wifi.h"

#define USB_RX_BUF_SIZE     32768U
#define USB_TX_BUF_SIZE     32768U
#define USB_CMD_LINE_MAX    131072U
#define USB_RPC_MAGIC       "@LNP1|"
#define USB_RPC_MAGIC_LEN   6U

static const char *TAG = "app_main";
static SemaphoreHandle_t s_usb_tx_lock;
static volatile bool s_lnp1_mode;

static uint32_t crc32_ieee(const uint8_t *data, size_t len)
{
    uint32_t crc = 0xFFFFFFFFU;
    for (size_t i = 0; i < len; ++i) {
        crc ^= data[i];
        for (int b = 0; b < 8; ++b) {
            const uint32_t mask = (uint32_t) (-(int32_t) (crc & 1U));
            crc = (crc >> 1U) ^ (0xEDB88320U & mask);
        }
    }
    return ~crc;
}

static void *psram_cjson_malloc(size_t sz)
{
    void *p = heap_caps_malloc(sz, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    return p != NULL ? p : malloc(sz);
}

static void psram_cjson_free(void *p)
{
    free(p);
}

static void usb_write_bytes_locked(const char *data, size_t len)
{
    size_t off = 0;
    while (off < len) {
        const size_t chunk = (len - off > 512U) ? 512U : (len - off);
        const int written = usb_serial_jtag_write_bytes(data + off, chunk, pdMS_TO_TICKS(50));
        if (written <= 0) {
            break;
        }
        off += (size_t) written;
    }
    if (off == len) {
        (void) usb_serial_jtag_write_bytes("\n", 1, pdMS_TO_TICKS(20));
    }
}

static void usb_write_line(const char *line)
{
    if (line == NULL || s_usb_tx_lock == NULL || !usb_serial_jtag_is_driver_installed()) {
        return;
    }
    if (!usb_serial_jtag_is_connected()) {
        return;
    }
    if (xSemaphoreTake(s_usb_tx_lock, pdMS_TO_TICKS(200)) != pdTRUE) {
        return;
    }
    usb_write_bytes_locked(line, strlen(line));
    xSemaphoreGive(s_usb_tx_lock);
}

static void usb_send_lnp1_frame(const char *seq, int status, const char *json_body)
{
    if (s_usb_tx_lock == NULL || !usb_serial_jtag_is_driver_installed() ||
        !usb_serial_jtag_is_connected()) {
        return;
    }
    const char *body = json_body != NULL ? json_body : "{}";
    const size_t body_len = strlen(body);
    const uint32_t crc = crc32_ieee((const uint8_t *) body, body_len);

    char header[96];
    const int hlen = snprintf(header, sizeof(header), "%s%s|%d|%u|%08lx|",
                              USB_RPC_MAGIC, seq != NULL ? seq : "0", status,
                              (unsigned) body_len, (unsigned long) crc);
    if (hlen <= 0) {
        return;
    }

    const size_t total_len = (size_t) hlen + body_len;
    char *frame = (char *) heap_caps_malloc(total_len + 1U, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (frame == NULL) {
        frame = (char *) malloc(total_len + 1U);
    }
    if (frame == NULL) {
        return;
    }
    memcpy(frame, header, (size_t) hlen);
    if (body_len > 0) {
        memcpy(frame + hlen, body, body_len);
    }
    frame[total_len] = '\0';

    if (xSemaphoreTake(s_usb_tx_lock, pdMS_TO_TICKS(500)) == pdTRUE) {
        usb_write_bytes_locked(frame, total_len);
        (void) usb_serial_jtag_wait_tx_done(pdMS_TO_TICKS(100));
        xSemaphoreGive(s_usb_tx_lock);
    }
    free(frame);
}

static void handle_lnp1_line(char *line)
{
    char *p = line + USB_RPC_MAGIC_LEN;
    char *s1 = strchr(p, '|');
    if (s1 == NULL) return;
    *s1++ = '\0';

    char *s2 = strchr(s1, '|');
    if (s2 == NULL) return;
    *s2++ = '\0';

    char *s3 = strchr(s2, '|');
    if (s3 == NULL) return;
    *s3++ = '\0';

    char *s4 = strchr(s3, '|');
    if (s4 == NULL) return;
    *s4++ = '\0';

    char *s5 = strchr(s4, '|');
    if (s5 == NULL) return;
    *s5++ = '\0';

    const char *seq = p;
    const char *method = s1;
    const char *path = s2;
    const size_t expected_len = (size_t) strtoul(s3, NULL, 10);
    const uint32_t expected_crc = (uint32_t) strtoul(s4, NULL, 16);
    const char *body = s5;
    const size_t actual_len = strlen(body);

    if (actual_len != expected_len ||
        crc32_ieee((const uint8_t *) body, actual_len) != expected_crc) {
        usb_send_lnp1_frame(seq, 400, "{\"ok\":false,\"status\":-1,\"error\":\"crc mismatch\"}");
        return;
    }

    s_lnp1_mode = true;
    int status = 200;
    char *resp = studio_protocol_execute_route(method, path, body, &status);
    usb_send_lnp1_frame(seq, status, resp != NULL ? resp : "{\"ok\":false,\"status\":-1,\"error\":\"oom\"}");
    free(resp);
}

static void update_status_led(void)
{
    if (LED_GetStatus(LED_RED, NULL, NULL, NULL) == LED_BLINK) {
        LED_set(LED_GREEN, LED_OFF, 0, 0, 0, false);
        LED_set(LED_BLUE, LED_OFF, 0, 0, 0, false);
        return;
    }
    const bool rx_on = studio_ir_is_receive_enabled();
    if (rx_on) {
        LED_set(LED_BLUE, LED_OFF, 0, 0, 0, false);
        LED_set(LED_GREEN, LED_ON, 0, 0, 0, false);
    } else {
        LED_set(LED_GREEN, LED_OFF, 0, 0, 0, false);
        LED_set(LED_BLUE, LED_ON, 0, 0, 0, false);
    }
}

static void on_ir_rx(const studio_ir_frame_t *frame, void *ctx)
{
    (void) ctx;
    LED_set(LED_RED, LED_BLINK, 80, 80, 1, true);
    LED_set(LED_GREEN, LED_OFF, 0, 0, 0, false);
    LED_set(LED_BLUE, LED_OFF, 0, 0, 0, false);
    if (!s_lnp1_mode) {
        char *evt = studio_protocol_build_frame_event_json(frame);
        if (evt != NULL) {
            usb_write_line(evt);
            free(evt);
        }
    }
}

static void usb_cli_task(void *arg)
{
    (void) arg;
    char *line = (char *) heap_caps_malloc(USB_CMD_LINE_MAX, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (line == NULL) {
        line = (char *) malloc(USB_CMD_LINE_MAX);
    }
    if (line == NULL) {
        ESP_LOGE(TAG, "failed to allocate USB command buffer");
        vTaskDelete(NULL);
        return;
    }

    size_t line_len = 0;
    uint8_t rx_chunk[256];

    while (true) {
        const int n = usb_serial_jtag_read_bytes(rx_chunk, sizeof(rx_chunk), pdMS_TO_TICKS(50));
        if (n <= 0) {
            continue;
        }
        for (int i = 0; i < n; ++i) {
            const char ch = (char) rx_chunk[i];
            if (ch == '\r') {
                continue;
            }
            if (ch == '\n') {
                if (line_len > 0) {
                    line[line_len] = '\0';
                    if (strncmp(line, USB_RPC_MAGIC, USB_RPC_MAGIC_LEN) == 0) {
                        handle_lnp1_line(line);
                    } else {
                        s_lnp1_mode = false;
                        int status = 200;
                        char *resp = studio_protocol_execute(NULL, line, &status);
                        if (resp != NULL) {
                            usb_write_line(resp);
                            free(resp);
                        }
                    }
                    update_status_led();
                    line_len = 0;
                }
            } else if (line_len + 1U < USB_CMD_LINE_MAX) {
                line[line_len++] = ch;
            } else {
                line_len = 0;
                usb_write_line("{\"ok\":false,\"error\":\"command line too long\"}");
            }
        }
    }
}

static void led_button_task(void *arg)
{
    (void) arg;
    bool prev_pressed = false;
    while (true) {
        LED_Process();
        if (LED_GetStatus(LED_RED, NULL, NULL, NULL) != LED_BLINK) {
            update_status_led();
        }
        const bool pressed = board_input_key_pressed(BOARD_INPUT_KEY1);
        if (pressed && !prev_pressed) {
            const bool next = !studio_ir_is_receive_enabled();
            (void) studio_ir_receive_enable(next);
            update_status_led();
            if (!s_lnp1_mode) {
                char *info = studio_protocol_build_info_json();
                if (info != NULL) {
                    usb_write_line(info);
                    free(info);
                }
            }
        }
        prev_pressed = pressed;
        vTaskDelay(pdMS_TO_TICKS(20));
    }
}

void app_main(void)
{
    esp_err_t err = nvs_flash_init();
    if (err == ESP_ERR_NVS_NO_FREE_PAGES || err == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        err = nvs_flash_init();
    }
    ESP_ERROR_CHECK(err);

    cJSON_Hooks hooks = {
        .malloc_fn = psram_cjson_malloc,
        .free_fn = psram_cjson_free,
    };
    cJSON_InitHooks(&hooks);

    /* Keep stdout logs quiet so USB protocol remains clean;
     * errors/warnings still print during boot/failures. */
    esp_log_level_set("*", ESP_LOG_WARN);

    s_usb_tx_lock = xSemaphoreCreateMutex();
    usb_serial_jtag_driver_config_t usb_cfg = {
        .tx_buffer_size = USB_TX_BUF_SIZE,
        .rx_buffer_size = USB_RX_BUF_SIZE,
    };
    ESP_ERROR_CHECK(usb_serial_jtag_driver_install(&usb_cfg));
    usb_serial_jtag_vfs_use_driver();

    LED_init();
    (void) board_input_init();

    ESP_ERROR_CHECK(lua_ir_init());
    ESP_ERROR_CHECK(studio_ir_init(on_ir_rx, NULL));
    ESP_ERROR_CHECK(studio_ir_receive_enable(true));
    update_status_led();

    ESP_ERROR_CHECK(studio_wifi_init());
    ESP_ERROR_CHECK(studio_http_start());

    xTaskCreate(usb_cli_task, "usb_cli", 10240, NULL, 5, NULL);
    xTaskCreate(led_button_task, "led_btn", 3072, NULL, 4, NULL);

    char *ready = studio_protocol_build_info_json();
    if (ready != NULL) {
        usb_write_line(ready);
        free(ready);
    }
}
