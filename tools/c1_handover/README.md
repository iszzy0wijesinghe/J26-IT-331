# GeoNex C1.7.8 controlled integration handover

## Scope for Core

This package reproduces the C1.7.7 simulated two-measurement contract check from Git objects. It does not deploy an app, migrate a database, publish Golden rows, train a model or contact C4. Keep synthetic runs separate from physical data. The fixture uses actual XGBoost V2 with a SQLite transaction and a queue double. Both observed C1.7.7 outputs were CLEAN. No claim is made about operational model accuracy.

Use a full authorised clone of the team repository including the histories below. Do not use a single-branch shallow checkout. The runner uses the C1 version of shared code plus component source from the other pinned branches. It never merges these branches or loads ignored files. It checks the 312-path Git blob inventory against the reviewed C1.7.7 export. Remote tip changes do not change this baseline.

| Source | Commit |
|---|---|
| C1_V2 | a30b89d56240a5e6cdfd96bf06431334b1eafabe |
| C2_V2 | c55aafd10da56c8bf0a84af6fd6710765d9e8980 |
| C3_V2 | 00283d4741704b3e9f5ca2754a65961a15507df6 |
| C4_V2 | b6647394ec83161203fe289ee710c5b89a2122a6 |
| feature/c1 model | 2a2699f49141903cec0f1ad75c2e8aaeb2b2b48f |

V2 files are recovered from models/c1 at the historical commit using git cat-file. No model, credentials, large CSV, old working tree or training environment is bundled. Missing history or Git LFS pointer bytes must fail verification. Obtain the exact approved historical objects or arrange an authorised versioned artifact release before integration. Never switch to an experimental model to bypass this gate.

| Artifact | Required SHA-256 |
|---|---|
| c1_xgboost_v2_realistic.json | 4e14f3a30e85534477d64a996d397eb0043e835ec35efa85831644a108a24508 |
| c1_xgboost_v2_realistic_manifest.json | b2300975e3c7ec3079207e01a7b8390cc24ee79a82f62701dba746d6e12ea322 |

## Reproduce from a full clone

From the root of the clone containing this package, use Windows PowerShell 5.1 with CPython 3.12 x64 and Git. No activation or execution-policy change is necessary. Use the team's approved package index. Direct requirements are based on prior evidence. Successful resolution and the recorded freeze are required on each target platform.

```powershell
$ErrorActionPreference = 'Stop'
$Root = (Get-Location).Path
$Kit = Join-Path $Root 'tools\c1_handover'
$EnvDir = Join-Path $env:TEMP ('c178_' + [guid]::NewGuid().ToString('N'))
py -3.12 -m venv $EnvDir
if ($LASTEXITCODE -ne 0) { throw 'venv failed' }
$Python = Join-Path $EnvDir 'Scripts\python.exe'
& $Python -m pip install --only-binary=:all: -r "$Kit\requirements.txt"
if ($LASTEXITCODE -ne 0) { throw 'install failed' }
& $Python -B "$Kit\checks.py"
if ($LASTEXITCODE -ne 0) { throw 'unit failure' }
& $Python -B "$Kit\handover.py" $Root
if ($LASTEXITCODE -ne 0) { throw 'handover failure' }
```

The printed Evidence directory holds refs.txt, inventory.json, sources.json, pip-check.log, freeze.log, bridge.log, bridge.xml, isolated sources and model copies. Keep it private. Share only reviewed logs. Require one executed test without skip, matching model hashes, two distinct measurement IDs sharing one accepted ID, successful rollback/retry, stable readback and blocked wrong-run, wrong-origin and premature reads. A pinned pass says nothing about newer remote changes.

## Runtime integration in Core's approved combined checkout

The following wiring example names dependencies that Core must supply. Do not run it against a production queue. Use the approved database session factory and a store bound to the approved assessment table. The fixture table is not a production migration.

```python
from components.c1_credibility.runtime_integration import compose_runtime
from components.c1_credibility.core_handover import read_handover
from shared.enums import SourceOrigin, RecoveryProvenance

def bind(factory, plans, lookup, store, model_dir, run):
    return compose_runtime(session_factory=factory, plan_source=plans,
        pin_lookup=lookup, store=store, model_directory=model_dir,
        origin=SourceOrigin.SIMULATED, test_run_id=run)

def review(session, store, observation_id, trusted_gate, run, visible, cutoff):
    return read_handover(session, store, observation_id, trusted_gate,
        origin=SourceOrigin.SIMULATED, test_run_id=run,
        provenance=RecoveryProvenance.DIRECT, c1_visible_at=visible, as_of=cutoff)
```

1. Provide original raw packets, C4 ACCEPT data and trust lineage, a certified PlanSource and independent digest lookup(session, packet_id). Freeze snapshot membership, ordering, history, gaps, route, model manifest and cutoff. Never substitute today's context during retry.
2. runtime.poll_once() attempts at most one delivery. C4 owns the transaction. A genuine DELIVERED outcome acknowledges the packet after all required measurements and evidence commit. A receipt does not grant Golden eligibility. IDLE means no selected candidate. Stop on BLOCKED or NON_TARGET until approved deferral exists. Propagate unexpected errors and reconcile ambiguous commit outcomes. Never use an unbounded retry loop.
3. After commit, obtain actual committed visibility from Core. Read each measurement in a caller transaction with authoritative C4 assessment and an as-of cutoff. Use h.observation for measurement identity, value, unit, device, zone, sensor, origin, run, correlation and observation time. Preserve h.accepted_id, h.assessment.assessment_id, h.trust.assessment_id and h.document lineage. Retain the complete C1 assessment and probabilities. Do not use a test clock as committed visibility.
4. Core can consider h.eligibility.golden_candidate only after its own checks. Preserve CLEAN and VALID_EVENT original measurements. ANOMALY remains diagnostic. Missing or insufficient inputs must not manufacture success. No C2 recovery is authorised by C1 alone. Core owns Golden ID, quality mapping, actual availability, idempotency, storage and recovery provenance.
5. Verify C3 receives trusted finite direct non-estimated measurements with observed, available and stored timestamps no later than the forecast cutoff. Verify run isolation through publication and retrieval. Review how the actual publisher carries test_run_id. Validate the approved C2 diagnostic path separately.

## Joint Docker PostgreSQL acceptance

Use a team-approved disposable database and isolated run. Verify rainfall-only retention, mixed packets, unavailable and restored pins, cold start, no partial writes, concurrency, restart and subsequent packet progress. Check committed measurements and assessment references from a separate reader. Confirm both eligible labels, ANOMALY exclusion, duplicate replay, cutoff exclusions and cross-run isolation through Core and C3. Record C2 behaviour without inventing a recovery. Existing C4 selector and Core publication status require current branch review. Do not create parallel C1 Golden tables, UI or APIs.
