#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    bool initialized;
    bool sta_configured;
    bool sta_connected;
    bool ap_active;
    char ssid[33];
    char sta_ip[16];
    char ap_ssid[33];
    char ap_ip[16];
    char hostname[32];
    char mac[18];
} studio_wifi_status_t;

esp_err_t studio_wifi_init(void);
esp_err_t studio_wifi_set_credentials(const char *ssid, const char *password);
esp_err_t studio_wifi_clear_credentials(void);
void studio_wifi_get_status(studio_wifi_status_t *out_status);

#ifdef __cplusplus
}
#endif
