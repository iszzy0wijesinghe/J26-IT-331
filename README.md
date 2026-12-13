# GeoNex

GeoNex is a research prototype for a smart landslide early-warning system using IoT, Edge AI and risk analytics.

## Research components

- **C1:** Rainfall Regime-Aware Sensor Credibility Classification
- **C2:** Silent-Pattern Diagnostic Classification via Backup Pipe Verification
- **C3:** Mode-Conditioned Variable-Rate Multi-Sensor Temporal Forecasting
- **C4:** Trusted Telemetry Provenance and Device Attestation

The Decision Engine is separate from C3 and owns operational mode/action decisions.

## Current development status

Repository bootstrap started. Shared contracts and enums are the first implementation layer. Detailed authoritative specifications are under `docs/`.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -e '.[dev]'
pytest
```

## Shared invariants

Do not redefine operating modes, timestamp semantics, IDs, provenance, Golden Timeline semantics, or cross-component contracts inside individual components. Proposed architecture changes must be coordinated and documented.

## Development kickoff and concurrent branches (December 2026)

Start with [`DEVELOPMENT_START_HERE.md`](DEVELOPMENT_START_HERE.md) and [`DEVELOPMENT_HANDOVER_2026-12-07.md`](DEVELOPMENT_HANDOVER_2026-12-07.md). Two **physical** demo arms are finalized; Arm 02 remains to be built/tested. The supplied main ZIP is the bootstrap; prior personal-branch implementations are **not** in this snapshot. Component chat prompts and boundaries live under `docs/prompts/` and `docs/components/C?_DEV_START.md`. Production-grade services and models are **not** created by this documentation/starter overlay.

## Core UI / concurrent development foundation — December 2026

The reviewed bootstrap contains a **local-only, read-only API** (`apps/api/bootstrap.py`), one shared dashboard UI (`web/shared/`) and distinct Admin (`/ui/admin/`) and Customer (`/ui/customer/`) previews. It includes a searchable repository Markdown viewer in Admin → Project documents. The UI is **not authenticated** and deliberately contains **no live customer data, forecasting outputs, control buttons or model-training jobs**.

```powershell
python -m pip install -e ".[dev,ui]"
$env:GEONEX_UI_PREVIEW_ENABLED="1"
python -m apps.api.bootstrap
```

Open `http://127.0.0.1:8000/ui/admin/`. See `docs/development/CORE_UI_BOOTSTRAP_RUNBOOK.md`, `UI_SERVICE_OWNERSHIP.md`, and `CONCURRENT_DEVELOPMENT_READY.md` before creating C1–C4 branches. Preview binds to loopback only; never deploy this development bootstrap publicly.

## December 13: Data & Integrity / Security Management integration starter

The Admin development preview now includes read-only C1 logs, C2 diagnosis and Backup Pipe histories, a Golden Timeline DB preview and C4 packet security reports. It **does not manufacture telemetry, model results, security incidents or landslide risk**. Real records appear only after actual ingestion and the relevant component publishers store versioned evidence in PostgreSQL.

**First** apply migration and tests in a local developer setup (`docs/development/SETUP_WINDOWS_MACOS.md`). Use `GEONEX_UI_PREVIEW_ENABLED=1` and `GEONEX_OBSERVABILITY_DB_ENABLED=1` to enable the **loopback-only** preview. Do not deploy this unauthenticated API to a VPS. The new persistence adapter, read API and data fields are documented in `docs/development/OBSERVABILITY_DATA_CONTRACTS.md`.

**New team handover:** `docs/development/CONCURRENT_DEVELOPMENT_HANDOVER_2026-12-13.md` and `docs/development/TEAM_START_HERE_2026-12-13.md`. Both Windows and macOS setup included. Each member starts in the **GeoNex Full AI/ML Project** with the full new prompt under `docs/prompts/START_C*_TEAM_2026-12-13.md`. Component branches start **only after Core's update PR merges into main**. Arm 02 hardware is agreed, but remains unverified, not a completed deployment.
