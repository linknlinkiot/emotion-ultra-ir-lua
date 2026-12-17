#pragma once

#include <stdint.h>

#include "studio_ir.h"

#ifdef __cplusplus
extern "C" {
#endif

char *studio_protocol_build_info_json(void);
char *studio_protocol_build_captures_json(uint32_t since_seq);
char *studio_protocol_build_frame_event_json(const studio_ir_frame_t *frame);

/**
 * Process a JSON request payload (used by both USB Serial and HTTP API).
 * Returns a newly allocated JSON response string (free with free()).
 */
char *studio_protocol_execute(const char *cmd_name, const char *body_json,
                              int *out_http_status);

/**
 * Dispatch an HTTP-style (method, path, body) request used by both HTTP
 * server and @LNP1| USB RPC.
 */
char *studio_protocol_execute_route(const char *method, const char *raw_path,
                                    const char *body_json, int *out_http_status);

#ifdef __cplusplus
}
#endif
