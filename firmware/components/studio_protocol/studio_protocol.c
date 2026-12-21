#include "studio_protocol.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "cJSON.h"
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "lua_ir.h"
#include "studio_wifi.h"

#define STUDIO_DEVTYPE 44290
#define STUDIO_FW_VERSION 101

static cJSON *lua_status_to_cjson(void)
{
    lua_ir_status_t ls;
    lua_ir_get_status(&ls);

    cJSON *obj = cJSON_CreateObject();
    cJSON_AddBoolToObject(obj, "pool_ready", ls.pool_ready);
    cJSON_AddBoolToObject(obj, "origin_loaded", ls.origin_loaded);
    cJSON_AddBoolToObject(obj, "decode_loaded", ls.decode_loaded);
    cJSON_AddNumberToObject(obj, "origin_bytes", (double) ls.origin_bytes);
    cJSON_AddNumberToObject(obj, "decode_bytes", (double) ls.decode_bytes);
    cJSON_AddNumberToObject(obj, "protocol_count", (double) ls.protocol_count);
    cJSON_AddStringToObject(obj, "protocol_name", ls.protocol_name);
    if (ls.info_json[0] != '\0') {
        cJSON *parsed_info = cJSON_Parse(ls.info_json);
        if (parsed_info != NULL) {
            cJSON_AddItemToObject(obj, "info", parsed_info);
        } else {
            cJSON_AddStringToObject(obj, "info_raw", ls.info_json);
        }
    }
    return obj;
}

static cJSON *decode_result_to_cjson(const lua_ir_decode_result_t *dr)
{
    cJSON *obj = cJSON_CreateObject();
    if (obj == NULL) {
        return NULL;
    }
    cJSON_AddBoolToObject(obj, "decode_loaded", dr->decode_loaded);
    cJSON_AddBoolToObject(obj, "ir_matched", dr->ir_matched);
    cJSON_AddBoolToObject(obj, "decoded_ok", dr->decoded_ok);
    cJSON_AddStringToObject(obj, "protocol_name", dr->protocol_name);
    cJSON *arr = cJSON_CreateArray();
    for (uint32_t i = 0; i < dr->irdata_count; ++i) {
        cJSON_AddItemToArray(arr, cJSON_CreateNumber((double) dr->irdata[i]));
    }
    cJSON_AddItemToObject(obj, "irdata", arr);
    cJSON_AddNumberToObject(obj, "state", (double) dr->state);
    cJSON_AddNumberToObject(obj, "mode", (double) dr->mode);
    cJSON_AddNumberToObject(obj, "speed", (double) dr->wind_speed);
    cJSON_AddNumberToObject(obj, "direct", (double) dr->wind_direct);
    cJSON_AddNumberToObject(obj, "temperature", (double) dr->temperature);
    return obj;
}

static cJSON *frame_to_cjson(const studio_ir_frame_t *frame)
{
    cJSON *obj = cJSON_CreateObject();
    if (obj == NULL) {
        return NULL;
    }
    cJSON_AddNumberToObject(obj, "seq", (double) frame->seq);
    cJSON_AddNumberToObject(obj, "ts_ms", (double) frame->ts_ms);
    cJSON_AddNumberToObject(obj, "freq_hz", (double) frame->freq_hz);
    cJSON_AddNumberToObject(obj, "count", (double) frame->count);
    cJSON *arr = cJSON_CreateArray();
    if (arr == NULL) {
        cJSON_Delete(obj);
        return NULL;
    }
    for (size_t i = 0; i < frame->count; ++i) {
        cJSON_AddItemToArray(arr, cJSON_CreateNumber((double) frame->durations[i]));
    }
    cJSON_AddItemToObject(obj, "durations", arr);

    lua_ir_decode_result_t dr;
    char err_buf[96] = {0};
    if (lua_ir_decode(frame->durations, frame->count, &dr, err_buf, sizeof(err_buf)) == ESP_OK &&
        dr.decode_loaded) {
        cJSON *dec = decode_result_to_cjson(&dr);
        if (dec != NULL) {
            cJSON_AddItemToObject(obj, "decoded", dec);
        }
    }
    return obj;
}

static char *make_error_json(const char *msg, int http_code, int *out_http_status)
{
    if (out_http_status != NULL) {
        *out_http_status = http_code;
    }
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "ok", false);
    cJSON_AddNumberToObject(root, "status", -1);
    cJSON_AddStringToObject(root, "error", msg != NULL ? msg : "error");
    char *out = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    return out;
}

static char *make_ok_json(cJSON *payload, int *out_http_status)
{
    if (out_http_status != NULL) {
        *out_http_status = 200;
    }
    if (payload == NULL) {
        payload = cJSON_CreateObject();
    }
    cJSON_AddBoolToObject(payload, "ok", true);
    if (cJSON_GetObjectItemCaseSensitive(payload, "status") == NULL) {
        cJSON_AddNumberToObject(payload, "status", 0);
    }
    char *out = cJSON_PrintUnformatted(payload);
    cJSON_Delete(payload);
    return out;
}

char *studio_protocol_build_info_json(void)
{
    studio_ir_config_t ir_cfg;
    studio_ir_get_config(&ir_cfg);

    studio_wifi_status_t wifi;
    studio_wifi_get_status(&wifi);

    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "ok", true);
    cJSON_AddNumberToObject(root, "status", 0);
    cJSON_AddStringToObject(root, "device", "eMotion Ultra (ESP32-S3)");
    cJSON_AddStringToObject(root, "app", "ac-ir-lua-studio");
    cJSON_AddNumberToObject(root, "devtype", (double) STUDIO_DEVTYPE);
    cJSON_AddNumberToObject(root, "fw_version", (double) STUDIO_FW_VERSION);
    cJSON_AddNumberToObject(root, "uptime_ms", (double) (esp_timer_get_time() / 1000LL));

    cJSON *ir = cJSON_CreateObject();
    cJSON_AddBoolToObject(ir, "receive_enabled", ir_cfg.receive_enabled);
    cJSON_AddNumberToObject(ir, "end_gap_us", (double) ir_cfg.end_gap_us);
    cJSON_AddNumberToObject(ir, "space_min_us", (double) ir_cfg.space_min_us);
    cJSON_AddNumberToObject(ir, "min_carrier_gap_us", (double) ir_cfg.min_carrier_gap_us);
    cJSON_AddNumberToObject(ir, "min_durations", (double) ir_cfg.min_durations);
    cJSON_AddNumberToObject(ir, "max_durations", (double) STUDIO_IR_MAX_DURATIONS);
    cJSON_AddNumberToObject(ir, "latest_seq", (double) ir_cfg.latest_seq);
    cJSON_AddItemToObject(root, "ir", ir);

    cJSON *w = cJSON_CreateObject();
    cJSON_AddBoolToObject(w, "sta_configured", wifi.sta_configured);
    cJSON_AddBoolToObject(w, "sta_connected", wifi.sta_connected);
    cJSON_AddBoolToObject(w, "ap_active", wifi.ap_active);
    cJSON_AddStringToObject(w, "ssid", wifi.ssid);
    cJSON_AddStringToObject(w, "sta_ip", wifi.sta_ip);
    cJSON_AddStringToObject(w, "ap_ssid", wifi.ap_ssid);
    cJSON_AddStringToObject(w, "ap_ip", wifi.ap_ip);
    cJSON_AddStringToObject(w, "hostname", wifi.hostname);
    cJSON_AddStringToObject(w, "mac", wifi.mac);
    cJSON_AddItemToObject(root, "wifi", w);

    cJSON_AddItemToObject(root, "lua", lua_status_to_cjson());

    char *out = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    return out;
}

char *studio_protocol_build_captures_json(uint32_t since_seq)
{
    studio_ir_frame_t *frames = (studio_ir_frame_t *) heap_caps_calloc(
        STUDIO_IR_RING_CAPACITY, sizeof(studio_ir_frame_t),
        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (frames == NULL) {
        frames = (studio_ir_frame_t *) calloc(STUDIO_IR_RING_CAPACITY, sizeof(studio_ir_frame_t));
    }
    if (frames == NULL) {
        return make_error_json("out of memory", 500, NULL);
    }

    const size_t n = studio_ir_get_captures_since(since_seq, frames, STUDIO_IR_RING_CAPACITY);
    studio_ir_config_t cfg;
    studio_ir_get_config(&cfg);

    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "ok", true);
    cJSON_AddNumberToObject(root, "status", 0);
    cJSON_AddNumberToObject(root, "latest_seq", (double) cfg.latest_seq);
    cJSON *arr = cJSON_CreateArray();
    for (size_t i = 0; i < n; ++i) {
        cJSON *f = frame_to_cjson(&frames[i]);
        if (f != NULL) {
            cJSON_AddItemToArray(arr, f);
        }
    }
    cJSON_AddItemToObject(root, "captures", arr);
    free(frames);

    char *out = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    return out;
}

char *studio_protocol_build_frame_event_json(const studio_ir_frame_t *frame)
{
    if (frame == NULL) {
        return NULL;
    }
    cJSON *obj = frame_to_cjson(frame);
    if (obj == NULL) {
        return NULL;
    }
    cJSON_AddStringToObject(obj, "event", "rx");
    char *out = cJSON_PrintUnformatted(obj);
    cJSON_Delete(obj);
    return out;
}

static int json_int_or(const cJSON *obj, const char *k1, const char *k2, int def_val)
{
    if (obj == NULL) {
        return def_val;
    }
    const cJSON *item = cJSON_GetObjectItemCaseSensitive(obj, k1);
    if (!cJSON_IsNumber(item) && k2 != NULL) {
        item = cJSON_GetObjectItemCaseSensitive(obj, k2);
    }
    return cJSON_IsNumber(item) ? (int) item->valuedouble : def_val;
}

char *studio_protocol_execute(const char *cmd_name, const char *body_json,
                              int *out_http_status)
{
    if (out_http_status != NULL) {
        *out_http_status = 200;
    }

    cJSON *body = NULL;
    if (body_json != NULL && body_json[0] != '\0') {
        body = cJSON_Parse(body_json);
        if (body == NULL) {
            return make_error_json("invalid json", 400, out_http_status);
        }
    }

    const char *cmd = cmd_name;
    if ((cmd == NULL || cmd[0] == '\0') && body != NULL) {
        const cJSON *c = cJSON_GetObjectItemCaseSensitive(body, "cmd");
        if (cJSON_IsString(c) && c->valuestring != NULL) {
            cmd = c->valuestring;
        }
    }
    if (cmd == NULL || cmd[0] == '\0') {
        cJSON_Delete(body);
        return make_error_json("missing cmd", 400, out_http_status);
    }

    if (strcmp(cmd, "usb_ping") == 0) {
        cJSON_Delete(body);
        cJSON *res = cJSON_CreateObject();
        cJSON_AddNumberToObject(res, "status", 0);
        cJSON_AddStringToObject(res, "protocol", "LNP1");
        cJSON_AddNumberToObject(res, "fw_version", (double) STUDIO_FW_VERSION);
        cJSON_AddNumberToObject(res, "devtype", (double) STUDIO_DEVTYPE);
        cJSON_AddStringToObject(res, "app", "ac-ir-lua-studio");
        cJSON_AddStringToObject(res, "device", "eMotion Ultra (ESP32-S3)");
        cJSON_AddBoolToObject(res, "quiet", false);
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "info") == 0 || strcmp(cmd, "wifi_status") == 0) {
        cJSON_Delete(body);
        return studio_protocol_build_info_json();
    }

    if (strcmp(cmd, "captures") == 0) {
        uint32_t since = 0;
        if (body != NULL) {
            const cJSON *s = cJSON_GetObjectItemCaseSensitive(body, "since");
            if (cJSON_IsNumber(s) && s->valuedouble >= 0) {
                since = (uint32_t) s->valuedouble;
            }
        }
        cJSON_Delete(body);
        return studio_protocol_build_captures_json(since);
    }

    if (strcmp(cmd, "clear") == 0) {
        cJSON_Delete(body);
        studio_ir_clear_captures();
        return make_ok_json(NULL, out_http_status);
    }

    if (strcmp(cmd, "capture") == 0 || strcmp(cmd, "config") == 0) {
        studio_ir_config_t cfg;
        studio_ir_get_config(&cfg);
        uint32_t end_gap_us = cfg.end_gap_us;
        uint32_t space_min_us = cfg.space_min_us;
        uint32_t min_carrier_gap_us = cfg.min_carrier_gap_us;
        size_t min_durations = cfg.min_durations;
        bool has_cfg = false;
        bool has_enable = false;
        bool enable = cfg.receive_enabled;

        if (body != NULL) {
            const cJSON *eg = cJSON_GetObjectItemCaseSensitive(body, "end_gap_us");
            if (cJSON_IsNumber(eg)) {
                end_gap_us = (uint32_t) eg->valuedouble;
                has_cfg = true;
            }
            const cJSON *sm = cJSON_GetObjectItemCaseSensitive(body, "space_min_us");
            if (cJSON_IsNumber(sm)) {
                space_min_us = (uint32_t) sm->valuedouble;
                has_cfg = true;
            }
            const cJSON *cg = cJSON_GetObjectItemCaseSensitive(body, "min_carrier_gap_us");
            if (cJSON_IsNumber(cg)) {
                min_carrier_gap_us = (uint32_t) cg->valuedouble;
                has_cfg = true;
            }
            const cJSON *md = cJSON_GetObjectItemCaseSensitive(body, "min_durations");
            if (cJSON_IsNumber(md)) {
                min_durations = (size_t) md->valuedouble;
                has_cfg = true;
            }
            const cJSON *en = cJSON_GetObjectItemCaseSensitive(body, "enable");
            if (cJSON_IsBool(en)) {
                enable = cJSON_IsTrue(en);
                has_enable = true;
            }
        }
        cJSON_Delete(body);

        if (has_cfg) {
            const esp_err_t err = studio_ir_set_config(end_gap_us, space_min_us,
                                                       min_carrier_gap_us, min_durations);
            if (err != ESP_OK) {
                return make_error_json(esp_err_to_name(err), 400, out_http_status);
            }
        }
        if (has_enable) {
            const esp_err_t err = studio_ir_receive_enable(enable);
            if (err != ESP_OK) {
                return make_error_json(esp_err_to_name(err), 500, out_http_status);
            }
        }

        studio_ir_get_config(&cfg);
        cJSON *res = cJSON_CreateObject();
        cJSON_AddBoolToObject(res, "receive_enabled", cfg.receive_enabled);
        cJSON_AddNumberToObject(res, "end_gap_us", (double) cfg.end_gap_us);
        cJSON_AddNumberToObject(res, "min_durations", (double) cfg.min_durations);
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "tx") == 0) {
        if (body == NULL) {
            return make_error_json("missing body", 400, out_http_status);
        }
        uint32_t freq_hz = 38000U;
        const cJSON *fq = cJSON_GetObjectItemCaseSensitive(body, "freq_hz");
        if (!cJSON_IsNumber(fq)) {
            fq = cJSON_GetObjectItemCaseSensitive(body, "freq");
        }
        if (cJSON_IsNumber(fq) && fq->valuedouble > 0) {
            const uint32_t raw_f = (uint32_t) fq->valuedouble;
            freq_hz = (raw_f < 1000U) ? (raw_f * 1000U) : raw_f;
        }
        const cJSON *arr = cJSON_GetObjectItemCaseSensitive(body, "durations");
        if (!cJSON_IsArray(arr)) {
            cJSON_Delete(body);
            return make_error_json("durations must be an array", 400, out_http_status);
        }
        const int count = cJSON_GetArraySize(arr);
        if (count <= 0 || count > (int) STUDIO_IR_MAX_DURATIONS) {
            cJSON_Delete(body);
            return make_error_json("invalid durations length", 400, out_http_status);
        }
        int32_t *durations = (int32_t *) heap_caps_malloc(
            (size_t) count * sizeof(int32_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (durations == NULL) {
            durations = (int32_t *) malloc((size_t) count * sizeof(int32_t));
        }
        if (durations == NULL) {
            cJSON_Delete(body);
            return make_error_json("out of memory", 500, out_http_status);
        }
        for (int i = 0; i < count; ++i) {
            const cJSON *item = cJSON_GetArrayItem(arr, i);
            if (!cJSON_IsNumber(item) || item->valuedouble <= 0) {
                free(durations);
                cJSON_Delete(body);
                return make_error_json("each duration must be > 0", 400, out_http_status);
            }
            durations[i] = (int32_t) item->valuedouble;
        }
        cJSON_Delete(body);

        const esp_err_t err = studio_ir_transmit(durations, (size_t) count, freq_hz);
        free(durations);
        if (err != ESP_OK) {
            return make_error_json(esp_err_to_name(err), 400, out_http_status);
        }
        cJSON *res = cJSON_CreateObject();
        cJSON_AddNumberToObject(res, "freq_hz", (double) freq_hz);
        cJSON_AddNumberToObject(res, "count", (double) count);
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "lua_status") == 0) {
        cJSON_Delete(body);
        cJSON *res = cJSON_CreateObject();
        cJSON_AddItemToObject(res, "lua", lua_status_to_cjson());
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "lua_clear") == 0) {
        cJSON_Delete(body);
        lua_ir_clear();
        cJSON *res = cJSON_CreateObject();
        cJSON_AddItemToObject(res, "lua", lua_status_to_cjson());
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "lua_load") == 0) {
        if (body == NULL) {
            return make_error_json("missing body", 400, out_http_status);
        }
        const cJSON *orig = cJSON_GetObjectItemCaseSensitive(body, "origin_lua");
        const cJSON *dec = cJSON_GetObjectItemCaseSensitive(body, "decode_lua");
        const char *origin_str = cJSON_IsString(orig) ? orig->valuestring : NULL;
        const char *decode_str = cJSON_IsString(dec) ? dec->valuestring : NULL;
        if (origin_str == NULL && decode_str == NULL) {
            cJSON_Delete(body);
            return make_error_json("missing origin_lua or decode_lua", 400, out_http_status);
        }

        char err_buf[192] = {0};
        const esp_err_t err = lua_ir_load(origin_str, decode_str, err_buf, sizeof(err_buf));
        cJSON_Delete(body);
        if (err != ESP_OK) {
            return make_error_json(err_buf[0] ? err_buf : esp_err_to_name(err), 400, out_http_status);
        }
        cJSON *res = cJSON_CreateObject();
        cJSON_AddItemToObject(res, "lua", lua_status_to_cjson());
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "lua_tx") == 0) {
        if (body == NULL) {
            return make_error_json("missing body", 400, out_http_status);
        }
        const int state = json_int_or(body, "state", NULL, 1);
        const int mode = json_int_or(body, "mode", NULL, 1);
        const int speed = json_int_or(body, "speed", "wind_speed", 0);
        const int direct = json_int_or(body, "direct", "wind_direct", 0);
        const int temp = json_int_or(body, "temperature", "temp", 26);
        const int key = json_int_or(body, "key", NULL, 0);
        const int freq_in = json_int_or(body, "freq_hz", "freq", 38000);
        const bool dry_run = cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(body, "dry_run"));
        cJSON_Delete(body);

        int32_t *durations = (int32_t *) heap_caps_malloc(
            STUDIO_IR_MAX_DURATIONS * sizeof(int32_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (durations == NULL) {
            durations = (int32_t *) malloc(STUDIO_IR_MAX_DURATIONS * sizeof(int32_t));
        }
        if (durations == NULL) {
            return make_error_json("out of memory", 500, out_http_status);
        }

        size_t count = 0;
        uint32_t out_freq = 38000U;
        char err_buf[192] = {0};
        esp_err_t err = lua_ir_eval_tx(
            state, mode, speed, direct, temp, key, freq_in,
            durations, STUDIO_IR_MAX_DURATIONS, &count, &out_freq,
            err_buf, sizeof(err_buf));
        if (err != ESP_OK) {
            free(durations);
            return make_error_json(err_buf[0] ? err_buf : esp_err_to_name(err), 400, out_http_status);
        }

        if (!dry_run) {
            err = studio_ir_transmit(durations, count, out_freq);
            if (err != ESP_OK) {
                free(durations);
                return make_error_json(esp_err_to_name(err), 400, out_http_status);
            }
        }

        cJSON *res = cJSON_CreateObject();
        cJSON_AddNumberToObject(res, "freq_hz", (double) out_freq);
        cJSON_AddNumberToObject(res, "count", (double) count);
        cJSON_AddBoolToObject(res, "transmitted", !dry_run);
        cJSON *arr = cJSON_CreateArray();
        for (size_t i = 0; i < count; ++i) {
            cJSON_AddItemToArray(arr, cJSON_CreateNumber((double) durations[i]));
        }
        cJSON_AddItemToObject(res, "durations", arr);
        free(durations);
        return make_ok_json(res, out_http_status);
    }

    if (strcmp(cmd, "lua_decode") == 0) {
        if (body == NULL) {
            return make_error_json("missing body", 400, out_http_status);
        }
        const cJSON *arr = cJSON_GetObjectItemCaseSensitive(body, "durations");
        if (!cJSON_IsArray(arr)) {
            cJSON_Delete(body);
            return make_error_json("durations must be an array", 400, out_http_status);
        }
        const int count = cJSON_GetArraySize(arr);
        if (count <= 0 || count > (int) STUDIO_IR_MAX_DURATIONS) {
            cJSON_Delete(body);
            return make_error_json("invalid durations length", 400, out_http_status);
        }
        int32_t *durations = (int32_t *) heap_caps_malloc(
            (size_t) count * sizeof(int32_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (durations == NULL) {
            durations = (int32_t *) malloc((size_t) count * sizeof(int32_t));
        }
        if (durations == NULL) {
            cJSON_Delete(body);
            return make_error_json("out of memory", 500, out_http_status);
        }
        for (int i = 0; i < count; ++i) {
            const cJSON *item = cJSON_GetArrayItem(arr, i);
            durations[i] = cJSON_IsNumber(item) ? (int32_t) item->valuedouble : 0;
        }
        cJSON_Delete(body);

        lua_ir_decode_result_t dr;
        char err_buf[192] = {0};
        const esp_err_t err = lua_ir_decode(durations, (size_t) count, &dr, err_buf, sizeof(err_buf));
        free(durations);
        if (err != ESP_OK) {
            return make_error_json(err_buf[0] ? err_buf : esp_err_to_name(err), 400, out_http_status);
        }
        return make_ok_json(decode_result_to_cjson(&dr), out_http_status);
    }

    if (strcmp(cmd, "wifi_set") == 0) {
        if (body == NULL) {
            return make_error_json("missing body", 400, out_http_status);
        }
        const cJSON *ssid = cJSON_GetObjectItemCaseSensitive(body, "ssid");
        const cJSON *pass = cJSON_GetObjectItemCaseSensitive(body, "password");
        if (!cJSON_IsString(pass)) {
            pass = cJSON_GetObjectItemCaseSensitive(body, "psk");
        }
        if (!cJSON_IsString(ssid) || ssid->valuestring == NULL || ssid->valuestring[0] == '\0') {
            cJSON_Delete(body);
            return make_error_json("missing ssid", 400, out_http_status);
        }
        const char *pw = (cJSON_IsString(pass) && pass->valuestring != NULL) ? pass->valuestring : "";
        const esp_err_t err = studio_wifi_set_credentials(ssid->valuestring, pw);
        cJSON_Delete(body);
        if (err != ESP_OK) {
            return make_error_json(esp_err_to_name(err), 400, out_http_status);
        }
        return make_ok_json(NULL, out_http_status);
    }

    if (strcmp(cmd, "wifi_clear") == 0) {
        cJSON_Delete(body);
        const esp_err_t err = studio_wifi_clear_credentials();
        if (err != ESP_OK) {
            return make_error_json(esp_err_to_name(err), 500, out_http_status);
        }
        return make_ok_json(NULL, out_http_status);
    }

    cJSON_Delete(body);
    return make_error_json("unknown cmd", 400, out_http_status);
}

char *studio_protocol_execute_route(const char *method, const char *raw_path,
                                    const char *body_json, int *out_http_status)
{
    if (out_http_status != NULL) {
        *out_http_status = 200;
    }
    if (raw_path == NULL) {
        return make_error_json("missing path", 400, out_http_status);
    }

    char path[160] = {0};
    const char *query = NULL;
    const char *qmark = strchr(raw_path, '?');
    if (qmark != NULL) {
        size_t plen = (size_t) (qmark - raw_path);
        if (plen >= sizeof(path)) {
            plen = sizeof(path) - 1U;
        }
        memcpy(path, raw_path, plen);
        path[plen] = '\0';
        query = qmark + 1;
    } else {
        snprintf(path, sizeof(path), "%s", raw_path);
    }

    const bool is_get = (method == NULL || strcmp(method, "GET") == 0);
    const bool is_post = (method != NULL && strcmp(method, "POST") == 0);

    if (is_get && strcmp(path, "/api/usb/ping") == 0) {
        return studio_protocol_execute("usb_ping", NULL, out_http_status);
    }
    if (is_get && strcmp(path, "/api/info") == 0) {
        return studio_protocol_execute("info", NULL, out_http_status);
    }
    if (is_get && strcmp(path, "/api/captures") == 0) {
        uint32_t since = 0;
        if (query != NULL) {
            const char *p = strstr(query, "since=");
            if (p != NULL) {
                since = (uint32_t) strtoul(p + 6, NULL, 10);
            }
        }
        char qbuf[48];
        snprintf(qbuf, sizeof(qbuf), "{\"since\":%lu}", (unsigned long) since);
        return studio_protocol_execute("captures", qbuf, out_http_status);
    }
    if (is_post && strcmp(path, "/api/capture/start") == 0) {
        cJSON *obj = (body_json != NULL && body_json[0] != '\0')
                         ? cJSON_Parse(body_json)
                         : cJSON_CreateObject();
        if (obj == NULL || !cJSON_IsObject(obj)) {
            cJSON_Delete(obj);
            return make_error_json("invalid json", 400, out_http_status);
        }
        cJSON_DeleteItemFromObjectCaseSensitive(obj, "enable");
        cJSON_AddBoolToObject(obj, "enable", true);
        char *patched = cJSON_PrintUnformatted(obj);
        cJSON_Delete(obj);
        char *resp = studio_protocol_execute("capture", patched, out_http_status);
        free(patched);
        return resp;
    }
    if (is_post && strcmp(path, "/api/capture/stop") == 0) {
        return studio_protocol_execute("capture", "{\"enable\":false}", out_http_status);
    }
    if (is_post && strcmp(path, "/api/capture/clear") == 0) {
        return studio_protocol_execute("clear", "{}", out_http_status);
    }
    if (is_post && strcmp(path, "/api/config") == 0) {
        return studio_protocol_execute("config", body_json != NULL && body_json[0] ? body_json : "{}", out_http_status);
    }
    if (is_post && strcmp(path, "/api/tx") == 0) {
        return studio_protocol_execute("tx", body_json, out_http_status);
    }
    if (is_post && (strcmp(path, "/api/wifi") == 0 || strcmp(path, "/save_wifi") == 0)) {
        return studio_protocol_execute("wifi_set", body_json, out_http_status);
    }
    if (is_get && strcmp(path, "/api/lua/status") == 0) {
        return studio_protocol_execute("lua_status", NULL, out_http_status);
    }
    if (is_post && strcmp(path, "/api/lua/load") == 0) {
        return studio_protocol_execute("lua_load", body_json, out_http_status);
    }
    if (is_post && strcmp(path, "/api/lua/clear") == 0) {
        return studio_protocol_execute("lua_clear", "{}", out_http_status);
    }
    if (is_post && strcmp(path, "/api/lua/tx") == 0) {
        return studio_protocol_execute("lua_tx", body_json, out_http_status);
    }
    if (is_post && strcmp(path, "/api/lua/decode") == 0) {
        return studio_protocol_execute("lua_decode", body_json, out_http_status);
    }

    return make_error_json("route not found", 404, out_http_status);
}
