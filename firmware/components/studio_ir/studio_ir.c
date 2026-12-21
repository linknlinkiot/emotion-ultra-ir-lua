#include "studio_ir.h"

#include <stdlib.h>
#include <string.h>

#include "board_led.h"
#include "board_pins.h"
#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_attr.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_rom_sys.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"

#define STUDIO_IR_TX_DUTY               256U
#define STUDIO_IR_CARRIER_PULSE_LIMIT   8U
#define STUDIO_IR_CARRIER_SAMPLE_LIMIT  240U
#define STUDIO_IR_TASK_STACK_SIZE       8192U

static const char *TAG = "studio_ir";

static portMUX_TYPE s_rx_lock = portMUX_INITIALIZER_UNLOCKED;

static EXT_RAM_BSS_ATTR volatile int32_t s_rx_durations[STUDIO_IR_MAX_DURATIONS];
static EXT_RAM_BSS_ATTR studio_ir_frame_t s_work_frame;
static EXT_RAM_BSS_ATTR studio_ir_frame_t s_ring[STUDIO_IR_RING_CAPACITY];

static volatile size_t s_rx_duration_count;
static volatile int s_carrier_sample_count;
static volatile int64_t s_carrier_tick_acc;
static volatile int64_t s_last_edge_us;
static volatile int64_t s_carrier_period_us;
static volatile int s_freq_pulses_sampled;
static volatile int64_t s_freq_tick_total;
static volatile int s_freq_sample_total;
static volatile uint32_t s_carrier_frequency_hz;

static volatile uint32_t s_cfg_end_gap_us = 200000U;
static volatile uint32_t s_cfg_space_min_us = 200U;
static volatile uint32_t s_cfg_min_carrier_gap_us = 66U;
static volatile size_t s_cfg_min_durations = 12U;

static uint32_t s_next_seq = 1U;
static size_t s_ring_write_idx;
static size_t s_ring_count;
static SemaphoreHandle_t s_ring_lock;
static SemaphoreHandle_t s_tx_lock;

static studio_ir_rx_cb_t s_callback;
static void *s_callback_ctx;
static TaskHandle_t s_rx_task;
static bool s_initialized;
static volatile bool s_receive_enabled;

static void reset_capture_locked(void)
{
    s_rx_duration_count = 0;
    s_carrier_sample_count = 0;
    s_carrier_tick_acc = 0;
    s_last_edge_us = 0;
    s_carrier_period_us = 0;
    s_freq_pulses_sampled = 0;
    s_freq_tick_total = 0;
    s_freq_sample_total = 0;
    s_carrier_frequency_hz = 0;
}

static void reset_capture(void)
{
    taskENTER_CRITICAL(&s_rx_lock);
    reset_capture_locked();
    taskEXIT_CRITICAL(&s_rx_lock);
}

static void IRAM_ATTR ir_gpio_isr(void *context)
{
    (void) context;
    const int64_t now_us = esp_timer_get_time();

    taskENTER_CRITICAL_ISR(&s_rx_lock);
    const int64_t last_edge_us = s_last_edge_us;
    const int64_t diff_us = (last_edge_us == 0) ? 0 : (now_us - last_edge_us);
    const uint32_t min_carrier_gap = s_cfg_min_carrier_gap_us;
    const uint32_t space_min = s_cfg_space_min_us;

    if (last_edge_us != 0 && diff_us < (int64_t) min_carrier_gap) {
        s_carrier_tick_acc += diff_us;
        ++s_carrier_sample_count;
    }
    s_last_edge_us = now_us;

    if (diff_us > (int64_t) space_min) {
        if (s_carrier_tick_acc > 0 && s_carrier_sample_count > 0) {
            if (s_freq_pulses_sampled < (int) STUDIO_IR_CARRIER_PULSE_LIMIT &&
                s_freq_sample_total < (int) STUDIO_IR_CARRIER_SAMPLE_LIMIT) {
                s_freq_tick_total += s_carrier_tick_acc;
                s_freq_sample_total += s_carrier_sample_count;
                ++s_freq_pulses_sampled;
                s_carrier_frequency_hz =
                    (uint32_t) (1000000LL * s_freq_sample_total / s_freq_tick_total);
                s_carrier_period_us = s_freq_tick_total / s_freq_sample_total;
            }
            if (s_rx_duration_count <= STUDIO_IR_MAX_DURATIONS - 2U) {
                s_rx_durations[s_rx_duration_count++] =
                    (int32_t) (s_carrier_tick_acc + s_carrier_period_us);
                s_rx_durations[s_rx_duration_count++] =
                    (int32_t) (diff_us - s_carrier_period_us);
            }
        }
        s_carrier_tick_acc = 0;
        s_carrier_sample_count = 0;
    }
    taskEXIT_CRITICAL_ISR(&s_rx_lock);
}

static void receive_task(void *context)
{
    (void) context;

    while (true) {
        vTaskDelay(pdMS_TO_TICKS(10));
        if (!s_receive_enabled) {
            continue;
        }

        int64_t last_edge_us;
        uint32_t end_gap_us;
        taskENTER_CRITICAL(&s_rx_lock);
        last_edge_us = s_last_edge_us;
        end_gap_us = s_cfg_end_gap_us;
        taskEXIT_CRITICAL(&s_rx_lock);

        if (last_edge_us == 0 ||
            (esp_timer_get_time() - last_edge_us) <= (int64_t) end_gap_us) {
            continue;
        }

        gpio_intr_disable(BOARD_PIN_IR_RECEIVE);

        size_t duration_count = 0;
        uint32_t carrier_freq_hz = 0;
        taskENTER_CRITICAL(&s_rx_lock);
        if (s_rx_duration_count > 0 &&
            s_rx_duration_count <= STUDIO_IR_MAX_DURATIONS - 2U &&
            s_carrier_tick_acc > 0) {
            s_rx_durations[s_rx_duration_count++] =
                (int32_t) (s_carrier_tick_acc + s_carrier_period_us);
            s_rx_durations[s_rx_duration_count++] = (int32_t) end_gap_us;
        }
        duration_count = s_rx_duration_count;
        carrier_freq_hz = s_carrier_frequency_hz;
        for (size_t i = 0; i < duration_count; ++i) {
            s_work_frame.durations[i] = s_rx_durations[i];
        }
        reset_capture_locked();
        taskEXIT_CRITICAL(&s_rx_lock);

        if (duration_count >= s_cfg_min_durations &&
            carrier_freq_hz >= 22000U && carrier_freq_hz <= 66000U) {
            s_work_frame.count = duration_count;
            s_work_frame.freq_hz = carrier_freq_hz;
            s_work_frame.ts_ms = (uint64_t) (esp_timer_get_time() / 1000LL);

            if (xSemaphoreTake(s_ring_lock, portMAX_DELAY) == pdTRUE) {
                s_work_frame.seq = s_next_seq++;
                s_ring[s_ring_write_idx] = s_work_frame;
                s_ring_write_idx = (s_ring_write_idx + 1U) % STUDIO_IR_RING_CAPACITY;
                if (s_ring_count < STUDIO_IR_RING_CAPACITY) {
                    ++s_ring_count;
                }
                xSemaphoreGive(s_ring_lock);
            }

            if (s_callback != NULL) {
                s_callback(&s_work_frame, s_callback_ctx);
            }
        }

        if (s_receive_enabled) {
            gpio_intr_enable(BOARD_PIN_IR_RECEIVE);
        }
    }
}

esp_err_t studio_ir_init(studio_ir_rx_cb_t callback, void *ctx)
{
    if (s_initialized) {
        s_callback = callback;
        s_callback_ctx = ctx;
        return ESP_OK;
    }

    s_callback = callback;
    s_callback_ctx = ctx;

    s_tx_lock = xSemaphoreCreateMutex();
    s_ring_lock = xSemaphoreCreateMutex();
    if (s_tx_lock == NULL || s_ring_lock == NULL) {
        return ESP_ERR_NO_MEM;
    }

    const gpio_config_t input_config = {
        .pin_bit_mask = 1ULL << BOARD_PIN_IR_RECEIVE,
        .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_NEGEDGE,
    };
    esp_err_t err = gpio_config(&input_config);
    if (err != ESP_OK) {
        return err;
    }

    err = gpio_isr_handler_add(BOARD_PIN_IR_RECEIVE, ir_gpio_isr, NULL);
    if (err == ESP_ERR_INVALID_STATE) {
        err = gpio_install_isr_service(ESP_INTR_FLAG_LEVEL1);
        if (err == ESP_OK || err == ESP_ERR_INVALID_STATE) {
            err = gpio_isr_handler_add(BOARD_PIN_IR_RECEIVE, ir_gpio_isr, NULL);
        }
    }
    if (err != ESP_OK) {
        return err;
    }

    gpio_intr_disable(BOARD_PIN_IR_RECEIVE);
    reset_capture();

    static StackType_t *s_ir_stack = NULL;
    static StaticTask_t *s_ir_tcb = NULL;
    if (!s_ir_stack) {
        s_ir_stack = (StackType_t *) heap_caps_calloc(
            STUDIO_IR_TASK_STACK_SIZE, sizeof(StackType_t),
            MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    }
    if (!s_ir_tcb) {
        s_ir_tcb = (StaticTask_t *) heap_caps_calloc(
            1, sizeof(StaticTask_t), MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    }
    if (s_ir_stack != NULL && s_ir_tcb != NULL) {
        s_rx_task = xTaskCreateStatic(receive_task, "studio_ir_rx",
                                      STUDIO_IR_TASK_STACK_SIZE, NULL, 6,
                                      s_ir_stack, s_ir_tcb);
    }
    if (s_rx_task == NULL) {
        if (xTaskCreate(receive_task, "studio_ir_rx", STUDIO_IR_TASK_STACK_SIZE,
                        NULL, 6, &s_rx_task) != pdPASS) {
            return ESP_ERR_NO_MEM;
        }
    }

    s_initialized = true;
    ESP_LOGI(TAG, "IR initialized: TX GPIO%d, RX GPIO%d, max_durations=%u",
             BOARD_PIN_IR_SEND, BOARD_PIN_IR_RECEIVE, STUDIO_IR_MAX_DURATIONS);
    return ESP_OK;
}

esp_err_t studio_ir_receive_enable(bool enable)
{
    if (!s_initialized) {
        return ESP_ERR_INVALID_STATE;
    }

    gpio_intr_disable(BOARD_PIN_IR_RECEIVE);
    reset_capture();
    s_receive_enabled = enable;
    if (enable) {
        return gpio_intr_enable(BOARD_PIN_IR_RECEIVE);
    }
    return ESP_OK;
}

bool studio_ir_is_receive_enabled(void)
{
    return s_receive_enabled;
}

esp_err_t studio_ir_set_config(uint32_t end_gap_us, uint32_t space_min_us,
                               uint32_t min_carrier_gap_us, size_t min_durations)
{
    if (end_gap_us < 20000U || end_gap_us > 1000000U ||
        space_min_us < 100U || space_min_us > 2000U ||
        min_carrier_gap_us < 20U || min_carrier_gap_us > 200U ||
        min_durations < 4U || min_durations > STUDIO_IR_MAX_DURATIONS) {
        return ESP_ERR_INVALID_ARG;
    }

    taskENTER_CRITICAL(&s_rx_lock);
    s_cfg_end_gap_us = end_gap_us;
    s_cfg_space_min_us = space_min_us;
    s_cfg_min_carrier_gap_us = min_carrier_gap_us;
    s_cfg_min_durations = min_durations;
    taskEXIT_CRITICAL(&s_rx_lock);
    return ESP_OK;
}

void studio_ir_get_config(studio_ir_config_t *out_cfg)
{
    if (out_cfg == NULL) {
        return;
    }
    taskENTER_CRITICAL(&s_rx_lock);
    out_cfg->end_gap_us = s_cfg_end_gap_us;
    out_cfg->space_min_us = s_cfg_space_min_us;
    out_cfg->min_carrier_gap_us = s_cfg_min_carrier_gap_us;
    out_cfg->min_durations = s_cfg_min_durations;
    out_cfg->receive_enabled = s_receive_enabled;
    taskEXIT_CRITICAL(&s_rx_lock);

    if (s_ring_lock != NULL && xSemaphoreTake(s_ring_lock, portMAX_DELAY) == pdTRUE) {
        out_cfg->latest_seq = (s_next_seq > 1U) ? (s_next_seq - 1U) : 0U;
        xSemaphoreGive(s_ring_lock);
    } else {
        out_cfg->latest_seq = 0U;
    }
}

void studio_ir_clear_captures(void)
{
    if (s_ring_lock != NULL && xSemaphoreTake(s_ring_lock, portMAX_DELAY) == pdTRUE) {
        s_ring_write_idx = 0;
        s_ring_count = 0;
        xSemaphoreGive(s_ring_lock);
    }
}

size_t studio_ir_get_captures_since(uint32_t since_seq,
                                    studio_ir_frame_t *out_frames,
                                    size_t max_frames)
{
    if (out_frames == NULL || max_frames == 0 || s_ring_lock == NULL) {
        return 0;
    }

    size_t copied = 0;
    if (xSemaphoreTake(s_ring_lock, portMAX_DELAY) == pdTRUE) {
        const size_t oldest_idx = (s_ring_write_idx + STUDIO_IR_RING_CAPACITY - s_ring_count) %
                                  STUDIO_IR_RING_CAPACITY;
        for (size_t i = 0; i < s_ring_count && copied < max_frames; ++i) {
            const size_t idx = (oldest_idx + i) % STUDIO_IR_RING_CAPACITY;
            if (s_ring[idx].seq > since_seq) {
                const studio_ir_frame_t *src = &s_ring[idx];
                studio_ir_frame_t *dst = &out_frames[copied];
                dst->seq = src->seq;
                dst->ts_ms = src->ts_ms;
                dst->freq_hz = src->freq_hz;
                dst->count = src->count;
                if (src->count > 0 && src->count <= STUDIO_IR_MAX_DURATIONS) {
                    memcpy(dst->durations, src->durations,
                           src->count * sizeof(dst->durations[0]));
                }
                ++copied;
            }
        }
        xSemaphoreGive(s_ring_lock);
    }
    return copied;
}

static esp_err_t configure_transmitter(uint32_t carrier_frequency_hz)
{
    const ledc_timer_config_t timer_config = {
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .duty_resolution = LEDC_TIMER_10_BIT,
        .timer_num = LEDC_TIMER_0,
        .freq_hz = carrier_frequency_hz,
        .clk_cfg = LEDC_AUTO_CLK,
        .deconfigure = false,
    };
    esp_err_t err = ledc_timer_config(&timer_config);
    if (err != ESP_OK) {
        return err;
    }

    const ledc_channel_config_t channel_config = {
        .gpio_num = BOARD_PIN_IR_SEND,
        .speed_mode = LEDC_LOW_SPEED_MODE,
        .channel = LEDC_CHANNEL_0,
        .intr_type = LEDC_INTR_DISABLE,
        .timer_sel = LEDC_TIMER_0,
        .duty = 0,
        .hpoint = 0,
        .sleep_mode = LEDC_SLEEP_MODE_NO_ALIVE_NO_PD,
        .flags = {.output_invert = 0},
    };
    return ledc_channel_config(&channel_config);
}

esp_err_t studio_ir_transmit(const int32_t *durations, size_t duration_count,
                             uint32_t carrier_frequency_hz)
{
    if (!s_initialized) {
        return ESP_ERR_INVALID_STATE;
    }
    if (durations == NULL || duration_count == 0 ||
        duration_count > STUDIO_IR_MAX_DURATIONS ||
        carrier_frequency_hz < 10000U || carrier_frequency_hz > 100000U) {
        return ESP_ERR_INVALID_ARG;
    }
    for (size_t i = 0; i < duration_count; ++i) {
        if (durations[i] <= 0) {
            return ESP_ERR_INVALID_ARG;
        }
    }
    if (xSemaphoreTake(s_tx_lock, portMAX_DELAY) != pdTRUE) {
        return ESP_ERR_TIMEOUT;
    }

    const bool was_rx_enabled = s_receive_enabled;
    if (was_rx_enabled) {
        (void) studio_ir_receive_enable(false);
    }

    esp_err_t err = configure_transmitter(carrier_frequency_hz);
    if (err == ESP_OK) {
        vTaskSuspendAll();
        for (size_t i = 0; i < duration_count; ++i) {
            const uint32_t duty = (i & 1U) == 0U ? STUDIO_IR_TX_DUTY : 0U;
            esp_err_t duty_err = ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, duty);
            if (duty_err == ESP_OK) {
                duty_err = ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
            }
            if (err == ESP_OK && duty_err != ESP_OK) {
                err = duty_err;
            }
            esp_rom_delay_us((uint32_t) durations[i]);
        }
        (void) ledc_set_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0, 0);
        (void) ledc_update_duty(LEDC_LOW_SPEED_MODE, LEDC_CHANNEL_0);
        (void) xTaskResumeAll();
        if (err == ESP_OK) {
            LED_set(LED_RED, LED_BLINK, 150, 100, 2, true);
            LED_set(LED_GREEN, LED_OFF, 0, 0, 0, false);
            LED_set(LED_BLUE, LED_OFF, 0, 0, 0, false);
        }
    }

    if (was_rx_enabled) {
        (void) studio_ir_receive_enable(true);
    }
    xSemaphoreGive(s_tx_lock);
    return err;
}
