# GeoNex Concurrent Development — Gate Checklist

## Frozen scope

- Two physical demo arms: each Hub + Type A + Type B + independent Backup Pipe, shared Main Black Box/AI host. Arm 02 still needs construction.
- Dynamically extensible zones/devices; same-zone neighbors are not validated neighboring uninstrumented areas.
- Type A/B ↔ Hub uses bidirectional wired UART. Hub/Backup ↔ gateway uses bidirectional LoRa with separate Backup power and source IDs.
- C1 CLEAN/ANOMALY/VALID_EVENT; C2 expected-report monitor + failure diagnosis + backup verification; C3 all-sensor future forecast and independently labeled landslide risk, versioned timeline + conditional mode proposals; C4 cryptographic trust gate + behavior analysis.
- One system, separate offline training and online inference; Model Registry/champion-release compatibility.
- Local AI DB + VPS DB with durable, bidirectional application-level event synchronization and explicit data ownership.
- Admin/Customer UIs and Android Survey + GIS target-alert modules remain planned production work.

## Gate to hand over to C1–C4

- [ ] Core bootstrap feature branch merged to `main` after review.
- [ ] Python 3.12 environment and project dependencies installed.
- [ ] Contract, topology and UI bootstrap test suites pass on team environment.
- [ ] PostgreSQL migrations and integration tests verified (or blockers documented).
- [ ] `AGENTS.md` and owner-specific `.md` instructions checked into `main`.
- [ ] All teams agree on shared schema proposals and handoff procedure.
- [ ] No customer data, secrets or licensed NBRO datasets committed.
- [ ] Core has clearly labeled UI preview **not connected to live hazard services**.
- [ ] Four fresh feature branches created from same updated main commit.
- [ ] Each component owner records tests, source dataset, evidence and downstream contract impact.

## Sprint 1 responsibilities

| Owner | First milestone | Evidence |
| --- | --- | --- |
| Core | Shared registry and telemetry contract review, local UI bootstrap | Clean core PR, tests, runbook, mock-vs-live boundary |
| C1 | Audited dataset, labels, baseline and neighbor/rainfall feature spec | Dataset audit, leakage-safe split, baseline tests |
| C2 | ExpectedReportMonitor + silence episode and fixed vs mode-aware baseline | Deterministic unit tests, fault scenarios |
| C3 | Historical-data builder, horizon/target contracts, simple forecasts | Time-respecting train/test split, mode-only baseline |
| C4 | Credential/packet contract + mandatory security tests, behavioral dataset audit | Reject/accept tests, replay cases, class mapping |
| IoT/Core | UART frame design + authenticated LoRa RX/TX/ACK, rainfall calibration | Packet fixtures and measured field tests |

## After handover

Every PR must include: changed files, known test results and missing tests, migrations, schema changes, model/data lineage, security impact and rollback. Do not merge interface-breaking work without coordinated review. Do not claim two-arm physical validation until second arm is built and tested.
