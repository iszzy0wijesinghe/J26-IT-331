#ifndef GEONEX_C4_ENCODER_H
#define GEONEX_C4_ENCODER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define C4_MAX_STRING_BYTES 256u
#define C4_MAX_MEASUREMENTS 64u
#define C4_MAX_CANONICAL_BYTES 8192u

/* Explicit byte lengths; NULL/0 means missing, non-NULL/0 means empty. */
typedef struct { const char *data; size_t len; } c4_string;
#define C4_LITERAL(s) ((c4_string){(s), sizeof(s) - 1u})

typedef struct { bool present; double value; } c4_optional_f64;
typedef struct { bool present; uint64_t value; } c4_optional_u64;
typedef struct { bool present; bool value; } c4_optional_bool;

typedef struct {
    c4_string sensor_instance_id;
    c4_string sensor_type;
    c4_string channel;
    c4_optional_f64 raw_value;
    c4_optional_f64 value;
    c4_string unit;
    c4_string calibration_version;
} c4_measurement;

typedef struct {
    c4_optional_f64 battery_voltage;
    c4_optional_f64 supply_current;
    c4_optional_u64 restart_count;
    c4_optional_bool sensor_read_error;
    c4_string sd_status;
} c4_device_health;

/* Protocol version, algorithm and message type are fixed by GNXPKT1. */
typedef struct {
    c4_string packet_id;
    c4_string device_id;
    c4_string zone_id;
    int64_t observed_at_ms;
    c4_string boot_id;
    uint64_t sequence_no;
    c4_string certificate_id;
    const c4_measurement *measurements;
    size_t measurement_count;
    c4_device_health device_health;
} c4_signed_fields;

typedef enum {
    C4_ENCODE_OK = 0,
    C4_ENCODE_INVALID = 1,
    C4_ENCODE_NO_SPACE = 2
} c4_encode_result;

/*
 * Encode only the device-controlled signed fields, not JSON or a signature.
 * Caller supplies a non-overlapping output buffer and valid input memory.
 * On failure *out_len is zero (if non-NULL); discard partial buffer contents.
 * No heap allocation or platform dependencies; do not use -ffast-math.
 */
c4_encode_result c4_encode_signed_fields(
    const c4_signed_fields *fields, uint8_t *out, size_t capacity,
    size_t *out_len);

#endif
