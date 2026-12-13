# Practical starter tasks — first parallel sprint

**Workstreams run concurrently from updated main, after Core starter merge.** No person should overwrite other component branch code. Each task has acceptance evidence.

| Task | Owner | Files to CREATE / EDIT after starter | Acceptance evidence |
|---|---|---|---|
| CORE-001 | Core | `shared/contracts` audit; `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md` | Versioned I/O proposal with C1–C4 signoff |
| CORE-002 | Core + IoT | `firmware/common/`, `firmware/type_a/`, `firmware/type_b/`, `firmware/sensor_hub/` | Bidirectional framed UART, identities, CRC/error, ACK and timing logs |
| CORE-003 | Core + IoT + C2/C4 | `firmware/backup_pipe/`, `firmware/main_gateway/` | Independent LoRa RX/TX/ACK, authenticated commands and retry records |
| CORE-004 | Core | new `database/migrations/versions/*`, device registry model | Two real arms registered; sensor IDs, installation quality and provenance |
| CORE-005 | Core | `apps/runtime_orchestrator`, `apps/decision_engine` | Ingestion->C4->C1/C2->Golden->C3->safe ACK and incidents tests |
| CORE-006 | Core backend | `apps/vps_api`, `apps/local_sync`, `services/sync` | VPS/local authority, durable outbox/inbox, idempotent offline recovery |
| CORE-007 | Core frontend/mobile | `web/admin`, `web/customer`, `mobile/android-survey` | Site-scoped RBAC, GNSS error and review, correct risk display, audit |
| CORE-008 | Core GIS/alerts | `services/geospatial`, `services/notifications` | Provisional polygon tagging, uncertainty matching and delivery receipts |
| C1-001 | C1 | `experiments/c1` data audit and split manifest | Reproducible split/data dictionary, no leakage |
| C1-002 | C1 | `components/c1_credibility` feature/baseline files | Rain/regime and neighbor ablations, VALID_EVENT error rate |
| C2-001 | C2 | `expected_report_monitor.py`, timing tests | Dynamic applied-mode deadlines; no false sleep alarm |
| C2-002 | C2 | episode + diagnosis/recovery files | Labeled fault injection + real independent backup tests |
| C3-001 | C3 | temporal builder + baseline files | Δt/missingness valid as-of, per-horizon sensor forecast report |
| C3-002 | C3 | independent event target/evaluation files | Event label provenance + mode shortcut and leak tests; withhold ungrounded risk claim |
| C4-001 | C4 | protocol gate and replay test proposal | Message-auth negative tests from real firmware; no ML bypass |
| C4-002 | C4 | behavioral features/data evaluation | RF vs XGBoost, mode-aware ablation, FP/FN + calibration |
| ALL-001 | All | `tests/end_to_end/` + research reports | Both physical zones isolation, fault + risk + security + sync scenarios |

**Sprint demo 1 acceptance:** baseline tests green in Python 3.12/Postgres; two-arm config validates; owner branches exist; one reviewed contract example each; no secret/data leakage; each component has a reproducible first baseline or isolated safety test. End-to-end physical Arm 02 remains a future milestone until hardware is actually built.
