# C4 firmware boot and packet session management

Status: portable C implementation and host regression tests. Physical
ESP32/LoRa, target entropy, clock and deep-sleep behavior remain pending.

## Session lifecycle

The IoT/Core application owns a single `c4_session state = {0};` for a
logical device and authorized zone. After authenticated provisioning and
local certificate/key binding, call `c4_session_start_secure(&state, &id)`.
This validates the current key and asks PSA for 16 random bytes after
successful initialization. RNG failure or an all-zero result prevents the
session from starting. There is no fixed seed, timestamp-derived ID, or weak
random fallback in the live adapter. An all-zero check is only a basic
fault check, not evidence of entropy quality.

- `boot_id`: 32 lowercase hexadecimal characters (128 random bits).
- `sequence_no`: unsigned 64-bit counter starting at one, monotonically
  increasing within the boot ID. UINT64_MAX is issued at most once;
  exhausted sessions cannot restart and never wrap to zero.
- `packet_id`: `c4-<boot_id>-<16 lowercase hex sequence>` (52 ASCII bytes).
  It is probabilistically unique across boots with independent high-quality
  CSPRNG outputs. This avoids truncating long device identifiers. Collision
  impossibility is not claimed; the gateway still detects conflicts.
- A new reservation is consumed before signing. It is not rolled back
  when encoding, signing, or JSON formatting fails. Gaps are acceptable.
- A live session cannot be initialized again. Never reset an active state
  merely to recover from packet failure. Allocate a new state only when a
  real reboot or genuine loss of session continuity requires it. The
  application must never copy a live state or replay a stale snapshot.
- Device and zone are bound to the session. Legitimate certificate renewal
  with the same device and zone can continue the counter; the signer uses
  the current checked bound certificate. Revocation and registry policy
  remain gateway responsibility.

## Device send workflow

Use `c4_session_wire.h`. Populate a `c4_telemetry_sample` with the device
observation timestamp (UTC epoch milliseconds), measurements and health.
The platform clock manager must explicitly set `clock_synchronized` only
when the clock is trustworthy. This is a local precondition, not an
attestation of clock accuracy. Unknown synchronization or a timestamp
outside the protocol plausibility range fails closed before reservation.
Do not fabricate timestamps; the gateway still applies freshness rules.

Call `c4_session_prepare_wire()` with the session, current identity, sample
and distinct canonical and JSON buffers (see WIRE.md). It supplies packet,
boot, sequence, device, zone and certificate identifiers without accepting
those fields from sensor input. A successful return produces the exact
signed JSON bytes. On error, do not transmit anything. Only transmit the
returned length; the trailing NUL is not on the wire.

A retry of a successful preparation must reuse the identical bytes, not
call `c4_session_prepare_wire()` again for that sample. This module does not
own the retry buffer, transport queue, ACK semantics or durable storage.
Those are separate work. Do not resend stale data as a fresh sample.

## Runtime and persistence decisions

The structs are caller-owned, single-owner and non-thread-safe. If using
FreeRTOS, serialize all session and key operations in one task or a suitable
lock. Do not serialize raw struct memory into flash. RAM retention across
deep sleep is permitted only when target behavior and state integrity are
verified; otherwise treat wake with lost state as a genuine new boot using
new secure randomness. No NVS persistence/anti-rollback or hardware entropy
claim is made in this module. Confirm the selected ESP-IDF PSA backend,
clock source, boot behavior and storage design with IoT/Core before target
use. No production or safety approval is implied.

PSA API reference: https://arm-software.github.io/psa-api/crypto/1.2/api/ops/rng.html

## Windows regression tests

```powershell
$env:Path = "C:\msys64\ucrt64\bin;$env:Path"
$env:GEONEX_C4_REQUIRE_NATIVE_CRYPTO = "1"
python -m pytest tests/unit/test_c4_firmware_session.py -v -x --tb=short
```

17 pure-C deterministic fixture cases cover allocation, identity limits,
failed entropy, invalid state, same-state reinitialization, separate boot
IDs, exhaustion and device/zone matching. 12 additional Mbed TLS host
cases exercise true native signing and secure RNG, Python signature
verification and existing in-memory replay behavior, failed starts, bad
clock, invalid samples and sequence consumption after failed preparation.
The deterministic callback is strictly test-only. The signed host harness
uses disposable private scalars through stdin and must never be deployed.
Replay integration here is not a PostgreSQL durability or hardware test.

Next: bounded outbound retry buffer and session/transport integration;
ESP-IDF build on the selected target; physical tests from the C4 hardware
validation plan.
