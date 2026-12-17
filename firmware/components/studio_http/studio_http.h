#pragma once

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

esp_err_t studio_http_start(void);
void studio_http_stop(void);

#ifdef __cplusplus
}
#endif
