# C4 Validation Report — 2026-12-18

Branch: `C4_V2` · Environment: Windows, Python 3.12, `.venv`
(cryptography 51.0.1) · Scope: full repository validation checkpoint
before Core integration review.

## Results

| Check | Command | Result |
| --- | --- | --- |
| Full test suite | `python -m pytest -q --tb=short` | **304 passed**, 0 failed, ~6 s |
| C4 unit tests | `python -m pytest -q tests/unit -k c4` | **185 passed**, 52 deselected |
| Dependency consistency | `python -m pip check` | **No broken requirements found** |
| Docker services | `docker compose ps` | `geonex-timescaledb` Up 33 h, **healthy**, `127.0.0.1:5433->5432` |
| Ruff (C4 scope) | `python -m ruff check components/c4_trust tests/unit/test_c4_*.py` | **All checks passed** |
| Ruff (full repo) | `python -m ruff check .` | **53 errors — all pre-existing, none in C4 files** |

## Warnings

- `StarletteDeprecationWarning` (1): `fastapi.testclient` + `httpx`
  deprecation — pre-existing, unrelated to C4.

## Full-repo Ruff debt (pre-existing, NOT C4-owned)

53 findings concentrated in Core-owned / shared files:

- `apps/observability/read.py` — ~20 (mostly E501 line length)
- `apps/api/bootstrap.py`, `apps/observability/publish.py` — import order
- `shared/contracts/evidence.py`, `shared/config/topology_registry.py` — style
- `database/migrations/versions/79d2e4f0c136_*`, `database/evidence_models.py` — E501
- `tests/integration/test_observability_db_preview.py`,
  `tests/contract/test_observability_evidence.py`,
  `tests/unit/test_ui_bootstrap.py`, `tests/unit/test_demo_topology.py` — style
- `APPLY_STARTER_SAFELY.py` — repo-root utility script

**Zero findings** in `components/c4_trust/` or `tests/unit/test_c4_*.py`.
These belong to Core/shared owners; C4 does not modify them.

## Git state

- Branch: `C4_V2` (confirmed)
- 38 changed/new paths, all inside C4 scope:
  - `components/c4_trust/` — 19 modules + README
  - `tests/unit/test_c4_*.py` — 13 files, `tests/fixtures/c4/packet_vectors.json`
  - `experiments/c4/` — architecture/security/ML/integration docs + this report
  - `pyproject.toml` — `cryptography>=41,<53` (Core review item: range spans
    the cryptography-51 `CertificateBuilder.sign()` API change; env pins 51.0.1)
- No commits made; no private keys, `.env`, or secrets in the tree
  (verified: `grep -r "PRIVATE KEY"` over fixtures + component → none).

## Coverage summary (185 C4 tests)

- CA: keygen, CSR PoP, issuance, key-usage/EKU/SKI/AKI, storage protection
- Registry/validator: lifecycle states, fingerprints, zone auth, path
  validation, fail-closed reason codes
- Packet layer: canonical encode/decode round-trips, malformed/duplicate/
  oversized rejection, sign/verify, interop vectors
- Gate: all 5 checks, tamper/every-field-modification, stale/future,
  replay/duplicate/conflict/session-reset, recovery context, poisoned-state
  checks, concurrency
- Features: causality, rolling windows, boot reset, missing values
- ML pipeline: preprocessing, models, grouped split, metrics, artifact
  integrity/tamper rejection, end-to-end train
- Service: 4-way decision policy, degraded `MODEL_UNAVAILABLE`, ML-cannot-
  override-mandatory-fail, evidence publication success/failure paths

## Known limitations carried forward

1. Registry/revocation/replay state is **in-memory** (dev-only) —
   persistence proposal in `DB_MIGRATION_PROPOSAL.md`.
2. ML trained/evaluated on labeled **synthetic** fixture only — no
   real-world performance claims; real dataset = REQUIRES_DATASET.
3. Random Forest/XGBoost/Isolation Forest not implemented — ML dependency
   decision pending Core.
4. ESP32 path is a documented plan — REQUIRES_HARDWARE_VALIDATION.
5. `cryptography` dep range needs Core pinning decision.
6. Dashboard empty-zone 400 fix proposal pending Core approval.

## Verdict

C4 component is **validated and integration-ready for Core review**.
No test regressions; all 183-test pre-C4 baseline preserved within the
304 total.
