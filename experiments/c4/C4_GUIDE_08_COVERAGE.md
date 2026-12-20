# C4 Coverage Map — Document 08 (C4 Development Guide)

Maps every section of `08_C4_DEVELOPMENT_GUIDE.md` to the actual
implementation on branch `C4_V2`. Status labels:

- **DONE+TESTED** — implemented and covered by automated tests
- **DONE** — implemented, verification via demos/reports
- **PARTIAL** — implemented subset; remainder pending
- **PENDING** — designed/proposed, awaiting dependency or approval
- **BLOCKED** — requires external input (hardware, dataset, Core approval)

Test baseline at time of writing: **383 total tests, 272 C4**, ruff
clean on C4 files. All evidence is `SIMULATED` origin unless stated.

---

## 1–10 Mission, position, hybrid design, non-negotiables

| Guide | Status | Evidence |
|---|---|---|
| §1–3 Mission / C4≠C1 boundary | DONE+TESTED | `service.py`, `C4TrustAssessment` contract; C1 is stub, boundary enforced by `DownstreamSink` |
| §4–5 Hybrid gate→ML, ML never overrides | DONE+TESTED | `cryptographic_gate.py` → `service._evaluate_behavioral`; contract validator `enforce_mandatory_security_override`; H15 experiment |
| §6–9 Research question/hypothesis/contribution | DONE (framing) | `experiments/c4/ARCHITECTURE.md`, reports |
| §10 Must-not-claim list | DONE (discipline) | All reports carry honest-status sections |

## 11–27 Threat model, assets, registration, crypto, freshness, replay

| Guide | Status | Evidence |
|---|---|---|
| §11–13 Threat model | DONE | `C4_THREAT_MODEL.md` (T1–T17), `SECURITY_MODEL.md` |
| §14–16 Registration/lifecycle | DONE+TESTED | `registry.py` — device record, zone binding, ACTIVE/DISABLED/REVOKED states, cert lifecycle |
| §17 Key handling | DONE | CA/device keys in-memory or env; no secrets in repo; `packet_signer.py` docstrings |
| §18–19 Algorithm selection / packet evidence | DONE | ECDSA P-256 + SHA-256, GNXPKT1 canonical encoding, per-check reason codes |
| §20–21 Freshness/replay | DONE+TESTED | `freshness.py` (stale/future/skew), `replay_guard.py` (packet-id idempotency, sequence, boot sessions) |
| §22–23 Authorized C2 replay | DONE+TESTED | `RecoveryContext` in `freshness.py`; tests `test_authorized_recovery_passes_freshness`, `test_unauthorized_recovery_still_rejected`; `AUTHORIZED_RECOVERY_REPLAY` reason. **C2 wiring pending** (C2 is stub) |
| §24–25 Sequence semantics / clock uncertainty | DONE+TESTED | boot_id session reset, sequence reuse/rollback rejection, freshness policy skew bounds |
| §26–27 Deterministic gate result + fail-closed | DONE+TESTED | `GateResult` (PASS/FAIL per check + reason codes), mandatory fail → REJECT always |

## 28–51 Behavioral layer, datasets, labels, splits

| Guide | Status | Evidence |
|---|---|---|
| §28 Behavioral layer after gate | DONE+TESTED | `behavioral_features.py` (schema `C4FS_BEHAVIORAL_V1`), `behavior_model.py`, `service._evaluate_behavioral` |
| §29–31 `C4_Trust.csv` audit / leakage | PARTIAL | `C4_DATASET_AUDIT.md` — **real dataset does not exist**; synthetic generator audited, no deterministic leakage, single attack template = weak generalization |
| §32–41 C4-A vs C4-B separation, B0–B5 features, mode-aware | PARTIAL | Behavioral schema covers timing/interval/health/battery/packet-size families; RSSI/SNR/path fields optional but no live source; `operating_mode` parameter exists in service; rolling features causal. Full B1–B5 coverage pending real data |
| §42–47 Trust labels + spec + provenance | DONE | `C4_TRUST_LABEL_SPECIFICATION.md`; enums frozen in `shared/enums.py` |
| §48–51 Scenario IDs, template/device/time leakage | DONE (synthetic) | `scenario_id` grouping in `dataset_loader.split_records`; device_id excluded from feature vector; time-aware split needed for physical data |

## 52–66 Models, ablation, metrics, fusion, reason codes

| Guide | Status | Evidence |
|---|---|---|
| §52–53 Logistic/RF baselines | DONE | `behavior_model.py` pure-Python logistic regression + anomaly baseline; `train.py`, `evaluate.py` |
| §54–56 XGBoost / Isolation Forest | BLOCKED | Dependencies not declared (`train.py` documents); needs Core dependency approval |
| §57–58 Model study / A0–A4 ablation | PARTIAL | `run_security_experiments.py` (H1–H17) covers deterministic vs hybrid paths; formal E0–E6 matrix not yet run as named experiments |
| §59–62 Separate metrics, per-class, calibration | DONE (synthetic) | `evaluate.py` (confusion matrix bug fixed), `ML_EVALUATION_REPORT.md` — honest synthetic-only results |
| §63–66 Trust fusion / hard-vs-soft / reason codes / score-vs-class | DONE+TESTED | `service.py` fusion logic; reason codes everywhere; `trust_score`/`behavioural_score` are diagnostics not decisions |

## 67–81 Quarantine, immutability, provenance, contracts, interactions

| Guide | Status | Evidence |
|---|---|---|
| §67–68 Quarantine + raw immutability | DONE+TESTED | evidence events retain reason codes + payload hash; raw envelope untouched (inbox stores bytes verbatim) |
| §69 Provenance chain | PARTIAL | packet→assessment→evidence→`c4_accepted_telemetry`→C1 chain implemented through accepted-telemetry store; Golden Timeline link pending Core/C1/C3 merge |
| §70–71 Output/failure contracts | DONE | `C4TrustAssessment` + `from_c4()` evidence adapter |
| §72–73 C1/C2 interaction | PARTIAL | C1 handoff via `DownstreamSink`/`AcceptedTelemetrySink` ready; C1 stub. C2 recovery context implemented in C4; C2 side pending |
| §74 C2 authorized replay integration | PARTIAL | C4 side done+tested; end-to-end needs C2 |
| §75–76 C3/Decision Engine | PENDING | C3 stub; security-degradation events not yet emitted to Decision Engine |
| §77 Control-command security | PENDING | acknowledged; no command envelope exists |
| §78–79 Gateway/host split | DONE (documented) | all verification host-side; `FIRMWARE_INTEROP_SPEC.md` covers device side |
| §80–81 Fail-safe degradation | DONE+TESTED | `MODEL_UNAVAILABLE` → QUARANTINE; registry/store unavailable → fail closed (tests) |

## 82–101 Test framework, physical tests, data policy, performance, audit

| Guide | Status | Evidence |
|---|---|---|
| §82–84 Attack test harness | DONE | `DeviceSimulator`, `run_security_experiments.py` (17/17), `inspect_packet.py`, `demo_staged_ingest.py` |
| §83, §87–88, §91 Physical tests | BLOCKED | no hardware; ESP32/LoRa pending (`HARDWARE_VALIDATION_REPORT.md` honest-pending) |
| §85–86 Normal diversity / mode transitions | PARTIAL | synthetic normal class covers jitter/restarts; mode-aware interval logic exists but untested against real mode transitions |
| §89–93 Unit/integration/physical scenario tests | DONE (simulated) | 272 C4 tests incl. unknown/revoked/tamper/stale/replay/duplicate/quarantine; physical = BLOCKED |
| §92 Unseen-attack eval | PARTIAL | scenario grouping supports it; not yet executed as named experiment |
| §94–95 Explainability | PARTIAL | reason codes + per-check results are the explanation; SHAT/permutation importance not implemented |
| §96–98 Latency/throughput/resources | DONE | `PERFORMANCE_VALIDATION_REPORT.md`: 1.34ms mean / 3.43ms p99 per assessment |
| §99–101 Audit logging, retention, dataset privacy | DONE | append-only `component_evidence_events`; no secrets in evidence (enforced by builders); dataset exports exclude keys |

## 102–120 Structure, shared rules, config, training pipeline, research tables

| Guide | Status | Evidence |
|---|---|---|
| §102–104 Structure / shared contracts / config | DONE | flat module layout (documented deviation from suggested tree — simpler, same separation); shared enums/contracts untouched; `ServiceConfig`, `FreshnessPolicy` versioned |
| §105–107 Training pipeline / anomaly pipeline / model metadata | DONE (supervised) | `train.py` group-aware split → preprocess-on-train → candidates → threshold → test-once → artifact+metadata; anomaly baseline exists; unsupervised pipeline partial |
| §108–113 Experiment matrix / unit / dataset / model / integration tests | DONE (simulated scope) | `run_security_experiments.py`, `test_c4_*` suites, `test_c4_inbox.py` (17), `test_c4_accepted.py` (12), `test_c4_ingest.py` (10); four-component Scenario D test BLOCKED on C2 |
| §114–117 Cross-component test / research tables / figures / demo | PARTIAL | C4-side scenarios proven; integrated four-component demo BLOCKED on C1/C2/C3 merge; figures not generated |
| §118–120 Success criteria / negative results | DONE (honest) | reports state synthetic-only ML results; no manufactured claims |

## 121–137 Narrative, DoD, decisions

| Guide | Status | Evidence |
|---|---|---|
| §121–124 Thesis narrative / contribution / limitations / DoD-security | DONE | `FINAL_C4_VALIDATION_REPORT.md`, `C4_TEAM_COMPLETION_SUMMARY.md`; DoD-security items all checked except authenticated command path |
| §125 DoD-dataset | PARTIAL | synthetic audit done; real `C4_Trust.csv` audit BLOCKED (file doesn't exist) |
| §126 DoD-ML | PARTIAL | baselines done; boosted tree/Isolation Forest BLOCKED on deps; real-data eval BLOCKED |
| §127 DoD-integration | PARTIAL | C4→inbox→gate→ML→accepted→C1-sink chain works end-to-end in demo; production API/DB/C1/C2/C3 integration PENDING Core |
| §128–130 Rules / implementation order / first milestone | DONE | threat model + label spec + dataset audit + registry + gate + replay harness + scenario split all exist |
| §131–134 Four-component coherence | DONE (design) | separation preserved; C4 = WHO/WHERE trust |
| §135 Frozen decisions (24) | DONE | all honored in code; none silently changed |
| §136 Deferred decisions | TRACKED | crypto alg chosen (ECDSA-P256); freshness window, fusion thresholds, quarantine duration, retention, gateway split remain open — documented in proposals |

---

## Newly added this session (guide-driven)

| File | Guide sections |
|---|---|
| `components/c4_trust/inbox.py` + `inbox_worker.py` | §67–68 quarantine/audit, §82 harness, staged-ingest flow |
| `components/c4_trust/accepted_telemetry.py` | §69 provenance, §72 C1 handoff |
| `components/c4_trust/ingest.py` | §2 primary flow, §63 fusion entry |
| `experiments/c4/C4_THREAT_MODEL.md` | §11–13, §130 milestone |
| `experiments/c4/C4_TRUST_LABEL_SPECIFICATION.md` | §42–47 |
| `experiments/c4/C4_DATASET_AUDIT.md` | §29–32, §125 |
| `experiments/c4/STAGED_INGEST_PROPOSAL.md` | §127 integration, DB proposals |
| `experiments/c4/inspect_packet.py`, `demo_staged_ingest.py`, `accepted_telemetry_report.py` | §82–84, §115 research tables (CLI form) |

## Honest bottom line

**Security spine (§11–27, §63–71, §99–101): complete and tested.**
**Behavioral ML (§28–66): pipeline complete, detection quality
unproven (synthetic only), boosted-tree/anomaly candidates blocked on
dependencies.**
**Integration (§69, §72–76, §127): C4 side ready; everything downstream
of the `DownstreamSink`/`c4_accepted_telemetry` boundary awaits Core
approval (Q1–Q6) and C1/C2/C3 merges.**
**Hardware (§83, §87–88 physical): fully blocked — no devices.**
