# GeoNex C4 — Dedicated concurrent-development instructions

**Research task:** Trusted Telemetry and Security  
**Owner branch:** `feature/c4-trust-and-telemetry` (create from the updated `main` after starter PR merges).  
**Primary owned folders:** `components/c4_trust/`, `experiments/c4/`, `docs/components/C4_DEV_START.md` and tests specifically for C4.

## Immutable scope and output

Enforce mandatory identity/authentication/integrity/freshness/replay verification before trusting IoT packet payloads, then estimate behavioral trust; support authenticated commands/replay provenance.

### X — allowable causal input families

registration and credential/key identity; message auth/nonces/counters and timestamps; behavioral intervals, RSSI/SNR/retries, payload bytes, voltage/current/reboots, sensor fault, rolling mode-aware interval and signal summaries.

### Y — independently labeled training targets

existing behavioral TRUSTED/SUSPICIOUS dataset where approved; policy ACCEPT/QUARANTINE/REJECT or TRUSTED/SUSPICIOUS/UNTRUSTED separately; mandatory crypto fail always REJECT.

**Do not redefine shared enums or Golden Timeline semantics.** Check `shared/contracts/c4_trust.py` and related existing tests. Preserve C4 fail-closed upstream behavior and independent sensor IDs.

## Algorithm candidates and objective selection

Existing RF if independently verified; XGBoost behavioral challenger and optional Isolation Forest for unknown anomalies; never use neural net or ML to replace authenticators.

Do not proclaim a champion without dataset/source audit, versioned splits, baseline comparisons, class-specific error or horizon performance, calibration where needed, explainability, runtime latency and staging compatibility. Training and live inference are separate workflows; do not modify live production weights automatically.

## Concrete first development milestone

Audit any existing personal-branch C4 implementation vs main snapshot; define threat model, key provisioning and packet envelope; deterministic hard checks and negative tests first; freeze behavioral data schema and grouped split.

**Planned implementation files (NOT already built in this main ZIP):** under `components/c4_trust/`: `registry.py`, `cryptographic_gate.py`, `replay_guard.py`, `behavioral_features.py`, `behavior_model.py`, `service.py`, `train.py`, `evaluate.py`; separate test: `tests/security/test_c4_packet_auth.py`. Create only the files needed for your first tested PR; keep them importable and documented. Do not generate empty files just to tick a box. Add tests and a reproducible experiment manifest in `experiments/c4/`.

## Research gap / novelty evidence

registration only vs crypto security vs behavioral only vs hybrid vs mode-aware hybrid; replay/integrity/freshness negative tests with reason codes.

## Physical and integration experiments

unknown/revoked device, changed payload/tag, wrong zone ID, stale/replayed sequence, unauthorized C2 backup requests/mode commands, correct authorized SD replay, false rejection and latency.

## Cross-team dependencies and communication

Core/IoT firmware key provisioning/authenticated UART/LoRa envelopes; C1/C2/C3 use its eligible evidence and provenance only.

If shared schema missing: write a contract change proposal and sample payload; request Core + affected owners' review before editing `shared/`, `database/`, global modes, firmware, or deployment. Do not copy sensor readings from another zone as a “neighbor” without an authorized spatial relationship and provenance.

## PR deliverables

1. Read source code **in the actual current branch**, not just old discussion.
2. Show dataset dictionary, label definitions, split manifest and source provenance.
3. Implement focused functions and unit tests, then reproducible training/evaluation scripts.
4. Export metrics/ablation/artifact manifest, never license-restricted raw training files or secrets.
5. State changed paths, compatibility impacts, exact commands/results and any open issues.

## Start with a new ChatGPT conversation

Open `docs/prompts/START_C4.md`. You can begin by saying `I'm C4` when this repository's instructions are accessible to the chat. The assistant should then stay inside C4 ownership, except explicit reviewed shared-contract requests.
