#include "studio_wifi.h"

#include <stdio.h>
#include <string.h>

#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_wifi.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "mdns.h"
#include "nvs.h"

#define STUDIO_WIFI_NVS_NS "studio_wifi"

static const char *TAG = "studio_wifi";

static SemaphoreHandle_t s_wifi_lock;
static studio_wifi_status_t s_status;
static esp_netif_t *s_sta_netif;
static esp_netif_t *s_ap_netif;
static bool s_mdns_started;
static int s_sta_retry_count;

static void start_mdns_once(void)
{
    if (s_mdns_started) {
        return;
    }
    if (mdns_init() != ESP_OK) {
        ESP_LOGW(TAG, "mDNS init failed");
        return;
    }
    (void) mdns_hostname_set(s_status.hostname);
    (void) mdns_instance_name_set("eMotion Ultra IR Lua");
    (void) mdns_service_add("eMotion Ultra IR Lua", "_http", "_tcp", 80, NULL, 0);
    s_mdns_started = true;
}

static void wifi_event_handler(void *arg, esp_event_base_t event_base,
                               int32_t event_id, void *event_data)
{
    (void) arg;
    if (event_base == WIFI_EVENT) {
        if (event_id == WIFI_EVENT_STA_START) {
            if (s_status.sta_configured) {
                (void) esp_wifi_connect();
            }
        } else if (event_id == WIFI_EVENT_STA_DISCONNECTED) {
            xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
            s_status.sta_connected = false;
            s_status.sta_ip[0] = '\0';
            const bool should_retry = s_status.sta_configured;
            xSemaphoreGive(s_wifi_lock);

            if (should_retry && s_sta_retry_count < 10) {
                ++s_sta_retry_count;
                (void) esp_wifi_connect();
            }
        } else if (event_id == WIFI_EVENT_AP_START) {
            xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
            s_status.ap_active = true;
            esp_netif_ip_info_t ip_info;
            if (s_ap_netif != NULL && esp_netif_get_ip_info(s_ap_netif, &ip_info) == ESP_OK) {
                snprintf(s_status.ap_ip, sizeof(s_status.ap_ip), IPSTR, IP2STR(&ip_info.ip));
            }
            xSemaphoreGive(s_wifi_lock);
        } else if (event_id == WIFI_EVENT_AP_STOP) {
            xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
            s_status.ap_active = false;
            xSemaphoreGive(s_wifi_lock);
        }
    } else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_GOT_IP) {
        const ip_event_got_ip_t *event = (const ip_event_got_ip_t *) event_data;
        s_sta_retry_count = 0;
        xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
        s_status.sta_connected = true;
        snprintf(s_status.sta_ip, sizeof(s_status.sta_ip), IPSTR, IP2STR(&event->ip_info.ip));
        xSemaphoreGive(s_wifi_lock);
        start_mdns_once();
        ESP_LOGI(TAG, "STA connected, IP=%s, mDNS=http://%s.local",
                 s_status.sta_ip, s_status.hostname);
    } else if (event_base == IP_EVENT && event_id == IP_EVENT_STA_LOST_IP) {
        xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
        s_status.sta_connected = false;
        s_status.sta_ip[0] = '\0';
        xSemaphoreGive(s_wifi_lock);
    }
}

static bool load_credentials_from_nvs(char *ssid, size_t ssid_len,
                                      char *pass, size_t pass_len)
{
    nvs_handle_t nvs;
    if (nvs_open(STUDIO_WIFI_NVS_NS, NVS_READONLY, &nvs) != ESP_OK) {
        return false;
    }
    size_t s_len = ssid_len;
    size_t p_len = pass_len;
    const esp_err_t err_s = nvs_get_str(nvs, "ssid", ssid, &s_len);
    const esp_err_t err_p = nvs_get_str(nvs, "pass", pass, &p_len);
    nvs_close(nvs);
    if (err_s != ESP_OK || ssid[0] == '\0') {
        return false;
    }
    if (err_p != ESP_OK) {
        pass[0] = '\0';
    }
    return true;
}

esp_err_t studio_wifi_init(void)
{
    if (s_status.initialized) {
        return ESP_OK;
    }

    s_wifi_lock = xSemaphoreCreateMutex();
    if (s_wifi_lock == NULL) {
        return ESP_ERR_NO_MEM;
    }

    uint8_t mac[6] = {0};
    (void) esp_read_mac(mac, ESP_MAC_WIFI_STA);
    snprintf(s_status.mac, sizeof(s_status.mac),
             "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    snprintf(s_status.ap_ssid, sizeof(s_status.ap_ssid),
             "ac-ir-studio-%02X%02X", mac[4], mac[5]);
    snprintf(s_status.hostname, sizeof(s_status.hostname), "ac-ir-studio");
    snprintf(s_status.ap_ip, sizeof(s_status.ap_ip), "192.168.4.1");

    ESP_ERROR_CHECK(esp_netif_init());
    esp_err_t err = esp_event_loop_create_default();
    if (err != ESP_OK && err != ESP_ERR_INVALID_STATE) {
        return err;
    }

    s_sta_netif = esp_netif_create_default_wifi_sta();
    s_ap_netif = esp_netif_create_default_wifi_ap();
    if (s_sta_netif != NULL) {
        (void) esp_netif_set_hostname(s_sta_netif, s_status.hostname);
    }

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));
    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        IP_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));

    char ssid[33] = {0};
    char pass[65] = {0};
    const bool has_creds = load_credentials_from_nvs(ssid, sizeof(ssid), pass, sizeof(pass));

    wifi_config_t ap_cfg = {
        .ap = {
            .channel = 1,
            .max_connection = 4,
            .authmode = WIFI_AUTH_OPEN,
        },
    };
    strlcpy((char *) ap_cfg.ap.ssid, s_status.ap_ssid, sizeof(ap_cfg.ap.ssid));
    ap_cfg.ap.ssid_len = (uint8_t) strlen(s_status.ap_ssid);

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_APSTA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &ap_cfg));

    if (has_creds) {
        wifi_config_t sta_cfg = {0};
        strlcpy((char *) sta_cfg.sta.ssid, ssid, sizeof(sta_cfg.sta.ssid));
        strlcpy((char *) sta_cfg.sta.password, pass, sizeof(sta_cfg.sta.password));
        sta_cfg.sta.threshold.authmode = (pass[0] != '\0') ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;
        strlcpy(s_status.ssid, ssid, sizeof(s_status.ssid));
        s_status.sta_configured = true;
        ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &sta_cfg));
    }

    ESP_ERROR_CHECK(esp_wifi_start());
    start_mdns_once();
    s_status.initialized = true;
    return ESP_OK;
}

esp_err_t studio_wifi_set_credentials(const char *ssid, const char *password)
{
    if (!s_status.initialized) {
        return ESP_ERR_INVALID_STATE;
    }
    if (ssid == NULL || ssid[0] == '\0' || strlen(ssid) >= sizeof(s_status.ssid)) {
        return ESP_ERR_INVALID_ARG;
    }
    const char *pass = (password != NULL) ? password : "";
    if (strlen(pass) >= 65U) {
        return ESP_ERR_INVALID_ARG;
    }

    nvs_handle_t nvs;
    esp_err_t err = nvs_open(STUDIO_WIFI_NVS_NS, NVS_READWRITE, &nvs);
    if (err != ESP_OK) {
        return err;
    }
    err = nvs_set_str(nvs, "ssid", ssid);
    if (err == ESP_OK) {
        err = nvs_set_str(nvs, "pass", pass);
    }
    if (err == ESP_OK) {
        err = nvs_commit(nvs);
    }
    nvs_close(nvs);
    if (err != ESP_OK) {
        return err;
    }

    wifi_config_t sta_cfg = {0};
    strlcpy((char *) sta_cfg.sta.ssid, ssid, sizeof(sta_cfg.sta.ssid));
    strlcpy((char *) sta_cfg.sta.password, pass, sizeof(sta_cfg.sta.password));
    sta_cfg.sta.threshold.authmode = (pass[0] != '\0') ? WIFI_AUTH_WPA2_PSK : WIFI_AUTH_OPEN;

    xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
    strlcpy(s_status.ssid, ssid, sizeof(s_status.ssid));
    s_status.sta_configured = true;
    s_status.sta_connected = false;
    s_status.sta_ip[0] = '\0';
    xSemaphoreGive(s_wifi_lock);

    s_sta_retry_count = 0;
    (void) esp_wifi_disconnect();
    err = esp_wifi_set_config(WIFI_IF_STA, &sta_cfg);
    if (err == ESP_OK) {
        err = esp_wifi_connect();
    }
    return err;
}

esp_err_t studio_wifi_clear_credentials(void)
{
    if (!s_status.initialized) {
        return ESP_ERR_INVALID_STATE;
    }
    nvs_handle_t nvs;
    if (nvs_open(STUDIO_WIFI_NVS_NS, NVS_READWRITE, &nvs) == ESP_OK) {
        (void) nvs_erase_all(nvs);
        (void) nvs_commit(nvs);
        nvs_close(nvs);
    }
    xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
    s_status.sta_configured = false;
    s_status.sta_connected = false;
    s_status.ssid[0] = '\0';
    s_status.sta_ip[0] = '\0';
    xSemaphoreGive(s_wifi_lock);
    return esp_wifi_disconnect();
}

void studio_wifi_get_status(studio_wifi_status_t *out_status)
{
    if (out_status == NULL) {
        return;
    }
    if (s_wifi_lock == NULL) {
        memset(out_status, 0, sizeof(*out_status));
        return;
    }
    xSemaphoreTake(s_wifi_lock, portMAX_DELAY);
    *out_status = s_status;
    xSemaphoreGive(s_wifi_lock);
}
