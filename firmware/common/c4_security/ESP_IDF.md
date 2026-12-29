# GeoNex C4 ESP-IDF integration checkpoint

Status: component registration and target build-check source implemented.
Native Windows tests validate the portable implementation. ESP-IDF target
compilation and physical execution are separate validation steps. No
operational firmware, hardware security, field or production approval claimed.

## Reuse in the IoT team's projects

The C4 library under firmware/common/c4_security contains the shared
encoder, cryptography, local identity binding, signer, wire serialization,
session and outbound queue. The CMakeLists.txt registers all eleven
portable C files and one ESP-IDF timer adapter. It does not register the
host tests, stubs or example application as production sources.

In the existing IoT project CMakeLists.txt, the IoT owner adds the path
to the shared c4_security directory to EXTRA_COMPONENT_DIRS before
project() (and before including ESP-IDF's project.cmake). The application
component declares REQUIRES c4_security. Do not copy keys or duplicate the
library independently in the five device folders. The actual board target,
pin assignments, radio topology, SDK version and provisioning are IoT/Core
decisions. This installer does not edit their application projects.

## SDK compatibility gate

Use the team's agreed ESP-IDF toolchain. ESP-IDF 5.5.x with its bundled
Mbed TLS 3.x is a candidate, not a verified target build. The component
uses PSA Crypto (including random, SHA-256 and P-256 ECDSA hash signing),
Mbed TLS DER X.509 parsing and public-key DER writing. The SDK must provide
these APIs and their enabled algorithms, including non-owner-encoded PSA
key handles compatible with the current type signatures. The ESP-IDF
bundled library is separate from native Windows MSYS2 Mbed TLS; do NOT
link desktop libraries into ESP32 firmware. If the SDK configuration or
API is incompatible, record the actual build error and agree on a port
with the IoT owner; do not change security behavior to make a build pass.
Keep ordinary IEEE-754 double and C decimal formatting, including
full-precision printf support. Revalidate signed wire output on target.
No unverified sdkconfig options are forced into the team projects.

## Compile-only project (no board needed)

In an ESP-IDF-configured PowerShell environment, from the repository root:

    idf.py --version
    $Smoke = (Resolve-Path "firmware/common/c4_security/examples/idf_smoke").Path
    idf.py -C $Smoke set-target esp32
    idf.py -C $Smoke build

The example target esp32 is for compile testing only; substitute the
actual agreed chip family (such as esp32s3) after checking the team's
hardware. Do not flash or monitor now. The example has its own build
directory and sdkconfig; generated outputs are ignored locally. Never
stage these outputs. A successful cross-build establishes compilation
and linking only. Record the SDK version, target and build output; keep
hardware runtime tests pending.

The example app uses the public committed standard packet vector.
When later run on permitted hardware, it checks the canonical length
and digest, refuses missing provisioning and confirms that no packet
enters the outbound queue. It generates no keys, sends no packets,
and never reports a successful device identity or trust outcome.
It is not the operational firmware application, nor an ECDSA signing
or hardware RNG self-test.

## Device integration responsibilities

- Call c4_esp_idf_now_ms for monotonic queue timing only. Check its result.
  After deep sleep/reset, the timer restarts; discard volatile session,
  queue and outstanding attempt callbacks together. Never use it as
  observed_at_ms. The IoT clock manager must supply synchronized UTC
  observation time.
- Before key generation, binding/signing and c4_session_start_secure,
  establish the approved cryptographic entropy/DRBG configuration on
  the particular chip. LoRa does NOT by itself enable the ESP32 internal
  radio entropy source. Do not seed with timers or use a fixed boot ID.
  This component intentionally does not turn on ADC/RF or claim entropy
  readiness. Actual RNG, persistent opaque keys, certificate pin and
  provisioning lifecycle remain to validate with the IoT team.
- Serialize access to identity, session, queue and PSA key lifetime.
  Give each operation independent caller-owned storage and record losses.
- The radio adapter must carry the exact signed bytes and provide the
  authenticated, packet-correlated terminal gateway receipt. A link ACK
  alone is not an accepted C4 decision.
- Target memory, floating point formatting, runtime hashes/signatures,
  key storage, LoRa payload budgets, transport reliability, deep sleep
  and hardware H1-H17 testing remain open.

## Verification

Native tests compile the actual application source with a mocked ESP timer
and the real installed Mbed TLS library when available. A separate host
clock harness tests null output, negative clock, zero, rounding, limit
and successive values. Contract tests check the CMake registration,
example isolation and committed vector digest. No ESP-IDF SDK or board
is required for these 11 host tests, and passing them is not a target
cross-build result.

Official ESP-IDF references:
- https://docs.espressif.com/projects/esp-idf/en/v5.5.5/esp32/api-guides/build-system.html
- https://docs.espressif.com/projects/esp-idf/en/release-v5.5/esp32/api-reference/system/esp_timer.html
- https://docs.espressif.com/projects/esp-idf/en/v5.5.3/esp32/api-reference/system/random.html
