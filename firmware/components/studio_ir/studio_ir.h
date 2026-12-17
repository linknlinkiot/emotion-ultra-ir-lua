#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

#define STUDIO_IR_MAX_DURATIONS 4096U
#define STUDIO_IR_RING_CAPACITY 16U

typedef struct {
    uint32_t seq;
    uint64_t ts_ms;
    uint32_t freq_hz;
    size_t count;
    int32_t durations[STUDIO_IR_MAX_DURATIONS];
} studio_ir_frame_t;

typedef struct {
    uint32_t end_gap_us;
    uint32_t space_min_us;
    uint32_t min_carrier_gap_us;
    size_t min_durations;
    bool receive_enabled;
    uint32_t latest_seq;
} studio_ir_config_t;

typedef void (*studio_ir_rx_cb_t)(const studio_ir_frame_t *frame, void *ctx);

esp_err_t studio_ir_init(studio_ir_rx_cb_t callback, void *ctx);
esp_err_t studio_ir_receive_enable(bool enable);
bool studio_ir_is_receive_enabled(void);

esp_err_t studio_ir_set_config(uint32_t end_gap_us, uint32_t space_min_us,
                               uint32_t min_carrier_gap_us, size_t min_durations);
void studio_ir_get_config(studio_ir_config_t *out_cfg);

void studio_ir_clear_captures(void);
size_t studio_ir_get_captures_since(uint32_t since_seq,
                                    studio_ir_frame_t *out_frames,
                                    size_t max_frames);

esp_err_t studio_ir_transmit(const int32_t *durations, size_t duration_count,
                             uint32_t carrier_frequency_hz);

#ifdef __cplusplus
}
#endif
