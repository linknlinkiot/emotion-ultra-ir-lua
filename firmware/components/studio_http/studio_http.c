#include "studio_http.h"

#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "studio_protocol.h"

extern const uint8_t web_ui_html_start[] asm("_binary_web_ui_html_start");
extern const uint8_t web_ui_html_end[] asm("_binary_web_ui_html_end");

static const char *TAG = "studio_http";
static httpd_handle_t s_server;

static void set_cors_headers(httpd_req_t *req)
{
    (void) httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
    (void) httpd_resp_set_hdr(req, "Access-Control-Allow-Methods", "GET, POST, OPTIONS");
    (void) httpd_resp_set_hdr(req, "Access-Control-Allow-Headers", "Content-Type");
}

static esp_err_t send_json_response(httpd_req_t *req, int status_code, char *json_str)
{
    set_cors_headers(req);
    (void) httpd_resp_set_type(req, "application/json; charset=utf-8");
    if (status_code == 400) {
        (void) httpd_resp_set_status(req, "400 Bad Request");
    } else if (status_code == 404) {
        (void) httpd_resp_set_status(req, "404 Not Found");
    } else if (status_code == 500) {
        (void) httpd_resp_set_status(req, "500 Internal Server Error");
    } else {
        (void) httpd_resp_set_status(req, "200 OK");
    }

    if (json_str == NULL) {
        return httpd_resp_sendstr(req, "{\"ok\":false,\"error\":\"oom\"}");
    }
    const esp_err_t err = httpd_resp_sendstr(req, json_str);
    free(json_str);
    return err;
}

static char *read_request_body(httpd_req_t *req)
{
    const size_t total_len = req->content_len;
    if (total_len == 0) {
        char *empty = (char *) malloc(1);
        if (empty != NULL) {
            empty[0] = '\0';
        }
        return empty;
    }
    if (total_len > 131072U) {
        return NULL;
    }
    char *buf = (char *) heap_caps_malloc(total_len + 1U, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (buf == NULL) {
        buf = (char *) malloc(total_len + 1U);
    }
    if (buf == NULL) {
        return NULL;
    }

    size_t received = 0;
    while (received < total_len) {
        const int r = httpd_req_recv(req, buf + received, total_len - received);
        if (r <= 0) {
            if (r == HTTPD_SOCK_ERR_TIMEOUT) {
                continue;
            }
            free(buf);
            return NULL;
        }
        received += (size_t) r;
    }
    buf[total_len] = '\0';
    return buf;
}

static esp_err_t handle_options(httpd_req_t *req)
{
    set_cors_headers(req);
    httpd_resp_set_status(req, "204 No Content");
    return httpd_resp_send(req, NULL, 0);
}

static esp_err_t handle_root_get(httpd_req_t *req)
{
    httpd_resp_set_type(req, "text/html; charset=utf-8");
    const size_t len = (size_t) (web_ui_html_end - web_ui_html_start);
    return httpd_resp_send(req, (const char *) web_ui_html_start, (ssize_t) len);
}

static esp_err_t handle_usb_ping_get(httpd_req_t *req)
{
    int status = 200;
    return send_json_response(req, status,
                              studio_protocol_execute("usb_ping", NULL, &status));
}

static esp_err_t handle_info_get(httpd_req_t *req)
{
    return send_json_response(req, 200, studio_protocol_build_info_json());
}

static esp_err_t handle_captures_get(httpd_req_t *req)
{
    uint32_t since = 0;
    char query[64] = {0};
    if (httpd_req_get_url_query_str(req, query, sizeof(query)) == ESP_OK) {
        char val[24] = {0};
        if (httpd_query_key_value(query, "since", val, sizeof(val)) == ESP_OK) {
            since = (uint32_t) strtoul(val, NULL, 10);
        }
    }
    return send_json_response(req, 200, studio_protocol_build_captures_json(since));
}

static esp_err_t handle_lua_status_get(httpd_req_t *req)
{
    int status = 200;
    return send_json_response(req, status,
                              studio_protocol_execute("lua_status", NULL, &status));
}

static esp_err_t execute_post_cmd(httpd_req_t *req, const char *cmd, const char *fallback_body)
{
    char *body = read_request_body(req);
    if (body == NULL) {
        return send_json_response(req, 400, strdup("{\"ok\":false,\"error\":\"invalid body\"}"));
    }
    const char *use_body = (body[0] != '\0') ? body : fallback_body;
    int status = 200;
    char *resp = studio_protocol_execute(cmd, use_body, &status);
    free(body);
    return send_json_response(req, status, resp);
}

static esp_err_t handle_capture_start(httpd_req_t *req)
{
    char *body = read_request_body(req);
    if (body == NULL) {
        return send_json_response(req, 400, strdup("{\"ok\":false,\"error\":\"invalid body\"}"));
    }
    int status = 200;
    char *resp = studio_protocol_execute_route("POST", "/api/capture/start", body, &status);
    free(body);
    return send_json_response(req, status, resp);
}

static esp_err_t handle_capture_stop(httpd_req_t *req)
{
    return execute_post_cmd(req, "capture", "{\"enable\":false}");
}

static esp_err_t handle_capture_clear(httpd_req_t *req)
{
    return execute_post_cmd(req, "clear", "{}");
}

static esp_err_t handle_config_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "config", "{}");
}

static esp_err_t handle_tx_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "tx", NULL);
}

static esp_err_t handle_wifi_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "wifi_set", NULL);
}

static esp_err_t handle_lua_load_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "lua_load", NULL);
}

static esp_err_t handle_lua_clear_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "lua_clear", "{}");
}

static esp_err_t handle_lua_tx_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "lua_tx", NULL);
}

static esp_err_t handle_lua_decode_post(httpd_req_t *req)
{
    return execute_post_cmd(req, "lua_decode", NULL);
}

esp_err_t studio_http_start(void)
{
    if (s_server != NULL) {
        return ESP_OK;
    }

    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.max_uri_handlers = 24;
    config.stack_size = 10240;

    esp_err_t err = httpd_start(&s_server, &config);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "httpd_start failed: %s", esp_err_to_name(err));
        return err;
    }

    const httpd_uri_t uris[] = {
        {.uri = "/", .method = HTTP_GET, .handler = handle_root_get},
        {.uri = "/api/usb/ping", .method = HTTP_GET, .handler = handle_usb_ping_get},
        {.uri = "/api/info", .method = HTTP_GET, .handler = handle_info_get},
        {.uri = "/api/captures", .method = HTTP_GET, .handler = handle_captures_get},
        {.uri = "/api/capture/start", .method = HTTP_POST, .handler = handle_capture_start},
        {.uri = "/api/capture/stop", .method = HTTP_POST, .handler = handle_capture_stop},
        {.uri = "/api/capture/clear", .method = HTTP_POST, .handler = handle_capture_clear},
        {.uri = "/api/config", .method = HTTP_POST, .handler = handle_config_post},
        {.uri = "/api/tx", .method = HTTP_POST, .handler = handle_tx_post},
        {.uri = "/api/wifi", .method = HTTP_POST, .handler = handle_wifi_post},
        {.uri = "/save_wifi", .method = HTTP_POST, .handler = handle_wifi_post},
        {.uri = "/api/lua/status", .method = HTTP_GET, .handler = handle_lua_status_get},
        {.uri = "/api/lua/load", .method = HTTP_POST, .handler = handle_lua_load_post},
        {.uri = "/api/lua/clear", .method = HTTP_POST, .handler = handle_lua_clear_post},
        {.uri = "/api/lua/tx", .method = HTTP_POST, .handler = handle_lua_tx_post},
        {.uri = "/api/lua/decode", .method = HTTP_POST, .handler = handle_lua_decode_post},
        {.uri = "/api/*", .method = HTTP_OPTIONS, .handler = handle_options},
    };
    for (size_t i = 0; i < sizeof(uris) / sizeof(uris[0]); ++i) {
        (void) httpd_register_uri_handler(s_server, &uris[i]);
    }

    ESP_LOGI(TAG, "HTTP server started on port %d", config.server_port);
    return ESP_OK;
}

void studio_http_stop(void)
{
    if (s_server != NULL) {
        (void) httpd_stop(s_server);
        s_server = NULL;
    }
}
