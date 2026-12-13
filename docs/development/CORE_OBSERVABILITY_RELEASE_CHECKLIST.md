# Core dashboard / observability merge gate — 13 December 2026

- [ ] Confirm `git status` and switch to new Core feature branch; no uncommitted old changes overridden.
- [ ] Review `git diff` and confirm raw ingestion, original C1–C4 contracts, original migrations and tests preserved.
- [ ] Run `python -m alembic upgrade head` with Docker DB and check `component_evidence_events` exists without dropping historical records.
- [ ] Run full `python -m pytest -q` with Python 3.12 and healthy TimescaleDB; save output.
- [ ] Run `node --check web/shared/{app,config,api,observability}.js` individually (Node installed).
- [ ] Run `python -m ruff check apps/api/bootstrap.py apps/observability shared/contracts/evidence.py database/evidence_models.py tests/contract/test_observability_evidence.py` (fix any formatting/lint findings).
- [ ] Load Admin pages Data & Integrity and Security Management using local server, verify no records produces explicit no-data, **no invented charts**.
- [ ] With actual database telemetry: verify raw observations chart reflects measured value/unit/zone/source; no unauthorized origin mixing.
- [ ] With actual publishers: verify C1 CLEAN/ANOMALY/VALID_EVENT reasons, C2 silence and backup request/response, Golden original observation time and C4 fail-closed rejection explanations.
- [ ] Test rejection of nonloopback requests, malicious path traversal, invalid query filters, and no write endpoints.
- [ ] Confirm `.env`, keys, raw customer/private data and bulk datasets not staged; no production claims.
- [ ] Merge reviewed PR into `main`, create C1–C4 branches **after** merge and record shared main SHA in PRs.
- [ ] Manually attach the Markdown handover/guide/prompt files in the ChatGPT **GeoNex Full AI/ML Project** knowledge area; Git/Library alone does not perform this.

**Acceptance limitation:** This release is a read-only, local integration scaffold. The component ML/firmware producers, auth/RBAC, physical Arm 02 and C3 event-grounded field forecasting are still future milestones.
