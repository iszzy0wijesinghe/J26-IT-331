# Sensor-to-secure-telemetry integration

**Software development interface only.** The C4 component accepts a sensor
sample, signs the canonical packet using the already provisioned identity and
active session, and queues its exact signed wire bytes. It does not read GPIO,
I2C, ADC, UART, LoRa or sensors itself. It does not assess sensor credibility
(C1), diagnose missing telemetry (C2) or predict landslide risk (C3).

## One owner, one boot, one identity

1. Core/IoT initializes the approved storage, entropy and authenticated
   provisioning policy. Restore the existing identity using
   `c4_esp_idf_boot_restore`, or explicitly enroll using the request/finish
   functions. Do not bypass readiness, invent a pin or create a new key on
   every reboot. Consult STARTUP.md.
2. After successful restore or enrollment, initialize this pipeline exactly
   once. Do not copy the runtime, reset its sequence, or share it with another
   pipeline. Serialize sampling and transport operations.
3. Core reads and calibrates real sensors, determines measurement units and
   obtains UTC capture time from its trusted clock manager. Missing readings
   must not be invented. Use the existing measurement/health optional-field
   semantics. Ground sensor IDs and calibration versions in the shared
   registry. The caller owns all sample data until submit returns.
4. Submit one new sample. C4 assigns packet ID, device/zone, boot ID, sequence
   and certificate fingerprint, encodes, hashes, signs and enqueues.
5. A transport adapter takes READY bytes from the existing outbox. It must
   retry the same bytes and use the existing token and timeout contract.
   The local message ID is not a device packet ID. A radio send alone is not
   confirmation of gateway receipt or C4 ACCEPT. Agree the ACK boundary with
   the Core team before implementing a real adapter.

## Integrate from the IoT application

Example buffer configuration (NOT a measured LoRa budget or RAM benchmark).
Use static allocation suitable for the selected target. Size from the
actual envelope and transport budget, allowing the wire trailing NUL.
The runtime, input samples, buffers and pipeline must not overlap.

```c
#include "c4_sensor_pipeline.h"
#include "c4_esp_idf_port.h"

static c4_sensor_pipeline pipeline;
static uint8_t queue_storage[2u * 2048u];
static uint8_t canonical[C4_MAX_CANONICAL_BYTES];
static char wire[2049u];

/* Call after successful startup/restore; the application owns runtime. */
c4_sensor_result start_telemetry(c4_provisioned_runtime *runtime)
{
    const c4_sensor_pipeline_config config = {
        .queue_storage = queue_storage,
        .queue_storage_size = sizeof(queue_storage),
        .slot_count = 2,
        .slot_capacity = 2048,
        /* Example only: choose timeouts for the actual transport. */
        .outbox_config = {
            .max_attempts = 3, .ack_timeout_ms = 5000,
            .retry_delay_ms = 2000, .max_residence_ms = 60000
        },
        .canonical_scratch = canonical,
        .canonical_capacity = sizeof(canonical),
        .wire_scratch = wire, .wire_capacity = sizeof(wire),
        .now_ms = c4_esp_idf_now_ms
    };
    return c4_sensor_pipeline_init(&pipeline, runtime, &config);
}

/* The application must evaluate and record the returned status/receipt. */
c4_sensor_result submit_readings(const c4_telemetry_sample *sample,
                                 c4_sensor_report *report)
{
    return c4_sensor_pipeline_submit(&pipeline, sample, report);
}
```

The monotonic callback is for queue timeouts; the UTC observation time and sync
flag must come from a trusted platform clock. Never use uptime as UTC time.
For each sample, populate the existing `c4_telemetry_sample` with measured data,
actual UTC timestamp and verified clock synchronization. The API does not
guarantee that the sensor values are scientifically credible.

## Failure and queue semantics

- OK and QUEUED_EVICTED mean a complete signed packet was queued, not
  delivered or accepted by the gateway. Record eviction IDs in diagnostic
  evidence; do not silently claim successful delivery of evicted packets.
- No ready identity/session, unsynchronized clock, clock callback failure,
  malformed inputs, signing failure or queue refusal must not transmit
  unsigned or truncated packets. Report the result and the applicable
  outbox/session statuses. Later signing/encoding failures can leave sequence
  gaps; never reuse a reserved sequence.
- Scratch is not transport storage. Only send READY bytes from the outbox.
  It is a bounded RAM queue: buffered bytes are not recovered across resets.
  Durable buffering is a separate work item if required by the Core contract.
- This wrapper has no new crypto algorithm, key-generation path, device
  identity override, radio configuration or model logic.

## Validation

The native tests cover rejection and queue contracts using existing C layers
with a test double for signing; three additional cases use Mbed TLS and the
Python gateway verifier with ephemeral test credentials. The ESP-IDF smoke
example only exercises refusal on an unprovisioned runtime. Compilation,
symbol presence and host execution are not physical ESP32 validation.

Remaining: actual calibrated sensor drivers; clock/entropy/storage readiness;
target enrollment and signature verification; radio sizing, framing, retry/ACK
integration; field collection and H1–H17 hardware validation.
