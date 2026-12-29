# C4 — Final Acceptance & Release Checkpoint (Steps 21–33)

**Date:** 2026-12-20 · **Scope:** software completion of the C4 security
and trust pipeline per the 13-step roadmap. This document is the
acceptance record; it claims ONLY what is tested and evidenced.

## Test evidence

| Suite | Result |
|---|---|
| `pytest tests/unit` (full) | **1046 passed**, 0 failed |
| `pytest tests/integration` | **193 passed**, 5 skipped (env-gated frozen-research-model tests, pre-existing) |
| Firmware/ESP-IDF native+host selection (`-k c4_firmware`) | 428 passed earlier this session; lora/node/nvs/persist files included |
| `pytest tests/unit/test_c4_firmware_lora.py` | 9 cases pass (GCC host) |
| ESP-IDF `idf_node` build (ESP-IDF 5.5.7, esp32) | `geonex_c4_node.bin` 361,952 B, links clean |
| `ruff check components/c4_trust tests/unit/test_c4_*.py experiments/c4/` | clean |

## Delivered per step

- **21** GNXRCPT1 signed gateway receipts end-to-end (backend issue,
  status-endpoint exposure, firmware verify, Python↔C interop).
- **22** Receipt key lifecycle: trusted-key store, rotation overlap,
  validity windows, revocation; firmware multi-key authenticator.
- **23** GNXOBX01 durable outbox snapshot/restore, fail-closed on
  corrupt/mismatch; `c4_transport_init` fixed to accept restored
  non-in-flight attempts.
- **24** `c4_node` orchestration module + `idf_node` ESP-IDF app +
  NVS snapshot/cert stores; full boot→submit→poll→receive→persist loop.
- **25** GNXLR01 LoRa framing/fragmentation/reassembly + radio port;
  wired into node uplink/downlink; radio driver PENDING hardware.
- **26** `GatewayForwarder` (opaque relay, dedup, pending bounds,
  receipt retrieval) + `GATEWAY.md` path documentation.
- **27** `load_operational_runtime_model` triple-gated promotion +
  `operational_worker` origin allowlist; research path unchanged.
- **28** Inter-component seam proven: signed packet → worker →
  disposition → receipt → forwarder → device-verifiable bytes
  (`test_c4_receipt_pipeline.py`); C1 handoff contract pre-existing.
- **29** Threat-model addendum T18–T24 + adversarial tests (lora
  shape/busy, forwarder flood/dedup-scope, model tamper cases).
- **30** Performance/resource addendum: real champion inference
  0.0064 ms mean; GNXLR01 link budget script; firmware image/DRAM/IRAM
  figures from the actual build.
- **31** `OPERATIONS.md` runbook: topology, startup order, model
  promotion, key lifecycle, provisioning, gateway ops, failure modes.
- **32** `IMPLEMENTATION_STATUS.md` checkpoint + this document;
  research evaluation reports already current.

## Completion-level assessment (master-prompt tracker)

| Level | Status |
|---|---|
| Backend complete | YES — pipeline, receipts, forwarder, promotion path, tests |
| Firmware complete | YES (software) — node app builds for esp32; radio driver pending |
| Hardware complete | **NO** — no physical radio/sensor/gateway evidence exists |
| ML complete | PARTIAL — reproducible training/eval exists; no production-approved model (all data simulated) |
| Integration complete | PARTIAL — C4→C1 contract ready; C1 unimplemented; live Postgres e2e pending |
| Security complete | PARTIAL — threat model + adversarial tests done; physical attack surface untested |
| Research complete | PARTIAL — reports current; real-data validation pending |
| C4 fully complete | **NO** — blocked on hardware, real data, C1, deployment |

## Explicitly NOT claimed

- No over-the-air, on-device timing, energy or range measurement.
- No production model promotion (no `production_approved` champion).
- No live multi-device Postgres deployment test.
- No C1 consumer (package is an empty stub by design).
- Gateway appliance firmware (`firmware/main_gateway`) unimplemented.

## Release recommendation

The C4 **software** scope of Steps 21–33 is complete and tested. The
remaining work is hardware procurement/integration, real labeled data
for model promotion, C1 implementation, and Core-owned deployment —
none of which can be produced in this repository alone. Merge-ready
code is in the working tree; per project rules it lands via reviewed PR
with this file list and the test evidence above.
