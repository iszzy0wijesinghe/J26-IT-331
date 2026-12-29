# C4 — Performance & Reliability Validation Report

**Date:** 2026-12-19 · **Branch:** `C4_V2`
**Runner:** `experiments/c4/run_performance.py 500`
**Environment:** Windows 11, Python 3.12, `.venv`, CPython host CPU;
in-memory registry/replay; stub behavioral model (`perf-stub/1.0`,
constant probability — inference cost only, not model quality).

## 1. Stage-level latency (500 unique valid packets, ms)

| Stage | mean | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| Packet parsing (`parse_envelope`) | 0.077 | 0.060 | 0.163 | 0.220 | 0.282 |
| Cryptographic gate (cert+signature+freshness+replay) | 0.468 | 0.383 | 0.937 | 1.320 | 1.460 |
| Behavioral feature extraction | 0.078 | 0.061 | 0.172 | 0.263 | 0.385 |
| Model inference (stub) | 0.013 | 0.010 | 0.026 | 0.047 | 0.129 |
| Telemetry adaptation (`signed_packet_to_telemetry`) | 0.066 | 0.048 | 0.146 | 0.269 | 0.720 |
| **Total `assess_packet`** | **1.339** | **1.076** | **2.777** | **3.427** | **4.645** |
| Evidence publication (in-memory stub) | 0.0005 | — | — | — | — |

Derived single-threaded throughput: ~**746 assessments/sec** at mean
latency (N=500). The dominant cost is the cryptographic gate
(ECDSA P-256 verify + X.509 chain checks) — expected and appropriate for
a security boundary.

## 2. What is and isn't measured

- ✅ Parsing, gate, features, inference, adaptation, total assessment —
  real timings on this machine.
- ❌ Evidence publication to PostgreSQL — NOT measured here; DB latency is
  deployment-dependent. It is one INSERT via `append_evidence` inside the
  caller's transaction; measure during Core integration (handover T1/T2).
- ❌ Rejected/quarantined packet latency — same code path; gate exits
  early on mandatory failure so REJECT is *faster* than ACCEPT (fewer
  stages). Quarantine adds feature extraction + inference.
- ❌ ESP32 device-side costs — see `HARDWARE_VALIDATION_REPORT.md`
  (all PENDING).
- ❌ Concurrent throughput — in-memory guard uses locks; Postgres
  implementation must be benchmarked after approval.

## 3→Comparison to GeoNex constraints

LoRa telemetry cadences are seconds-to-minutes per device; even at
p99 ≈ 3.4 ms per assessment the gateway can sustain >250 pkt/s at p99 —
orders of magnitude above expected fleet rates. No performance concern
for the Python gateway path. The binding constraint is device-side
signing cost on ESP32, which is unmeasured (hardware pending).

## 4. Reliability notes

- Gate `evaluate` never raises — internal errors become
  `INTERNAL_VALIDATION_ERROR` → REJECT (fail closed, tested).
- Replay guard is lock-protected for in-memory concurrency; durable
  concurrency semantics require the approved Postgres store.
- Publication failure propagates (H17) — no silent ACCEPT without
  evidence.

---

## Addendum — Steps 21–30 components (2026-12-20 update)

Re-run: `.venv/Scripts/python.exe experiments/c4/run_performance.py 300`
(N=300, same host). Stage means consistent with the 500-packet baseline
(assess_total mean 1.37 ms vs 1.34 ms; p95 2.37 ms vs 2.78 ms — within
run-to-run noise).

### New-component measurements

| Component | Measurement | Result |
|---|---|---|
| Champion model inference (research_run_v3, vector_size=25) | `benchmark_inference`, 600 calls | mean **0.0064 ms**, p95 0.0066 ms, max 0.0167 ms |
| GNXRCPT1 receipt size | wire format estimate | ~460 B -> 3 GNXLR01 fragments |
| GNXLR01 16 KiB envelope | `run_link_budget.py` | 82 fragments, ~6.9 s estimated airtime (SF7/BW125 ESTIMATE) |
| ESP32 app image (`geonex_c4_node.bin`) | ESP-IDF 5.5.7 build | **361,952 B** app (partition 1 MiB, ~65% free); bootloader 26,112 B |
| ESP32 DRAM static (`dram0_0_seg`) | map file | data 10.3 KB + bss 33.4 KB = ~43.7 KB of 180.7 KB (~24%) |
| ESP32 IRAM (`iram0_0_seg`) | map file | .text ~52 KB of 128 KB |
| Snapshot scratch | runtime heap | 140 KiB heap-allocated at boot (off the static DRAM segment) |
| GNXLR01 reassembly | host test | 256-fragment/16 KiB roundtrip passes; per-frame CRC + geometry checks |

### Interpretation

- Backend assessment throughput is unchanged (~730 pkt/s mean); the
  receipt issuance path adds one ECDSA sign + one store write per
  terminal packet — same order as the gate's verify cost.
- Model inference is negligible (µs-scale); the behavioral layer is not
  a throughput constraint.
- Link budget: worst-case 16 KiB envelope needs 82 fragments / ~7 s
  airtime — acceptable for exception-path telemetry, wasteful for
  routine packets; typical 1–2 KiB envelopes need 6–11 fragments /
  ~0.5–0.9 s. Duty-cycle policy must live in the radio driver (pending).
- ESP32 image fits comfortably; DRAM headroom ~137 KB static + heap.
  Signing/verify cycle times on-target are NOT measured — hardware
  pending (`HARDWARE_VALIDATION_REPORT.md`).

### Still unmeasured (honest gaps)

ESP32 ECDSA/SHA-256 cycle time and energy, real LoRa airtime/range,
Postgres worker throughput under concurrency, gateway appliance
resources, duty-cycle/regulatory compliance. All require hardware or a
deployed backend.
