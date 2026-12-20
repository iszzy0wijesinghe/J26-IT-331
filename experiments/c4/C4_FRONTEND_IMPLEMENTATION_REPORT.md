# C4 Frontend Implementation Report

Component: **C4 — Fail-Closed Telemetry Trust & Behavioral Security**
Date: 2026-12-18 · Branch: `C4_V2`
Naming convention followed: module prefix `c4_`, CSS prefix `c4-`,
JS functions `c4*`/`renderC4Route`, component id `c4`, page group
**"C4 Security"**.

## 1. Files created (C4-owned)

| File | Purpose |
| --- | --- |
| `web/shared/api.js` *(shared file — C4 section appended)* | Single API module. Existing `getJson`/`endpoints` unchanged; appended a clearly-marked **C4 Security Management** section exporting `C4_EVIDENCE_PAGES`, `C4_FILTER_DEFAULTS`, `c4FetchEvidence` and `c4*` presentation helpers. Fetches only Core's existing `/api/v1/bootstrap/evidence/{page}` endpoint for the four C4-bearing backend pages (`security`, `c4`, `security-alerts`, `rejections`). Contains NO security logic. |
| `web/shared/c4/c4_security.js` | All C4 Security views. Exports `renderC4Route(route)`; imports C4 helpers from `../api.js`; auto-injects `c4_security.css`. Ten routes, each a read-only view over stored backend evidence. |
| `web/shared/c4/c4_security.css` | C4-specific styles; every selector is `c4-*` (shared utilities referenced only as descendants of `.c4-*` rules). |
| `tests/unit/test_c4_frontend.py` | Contract tests: file presence, route registration, naming conventions, forbidden-capability scan (no crypto/storage/unknown endpoints), payload-field allowlist, existing evidence pages untouched. **9 tests, all passing.** |

## 2. Shared files modified (Core-owned — documented per rules)

### `web/shared/config.js`

- Renamed nav group `'Security Management (C4)'` → `'C4 Security'` (label
  requirement; group membership unchanged).
- Added 10 `ADMIN_PAGES` entries under group `'C4 Security'`:
  `c4-overview`, `c4-devices`, `c4-certificates`, `c4-integrity`,
  `c4-replay`, `c4-anomalies`, `c4-quarantine`, `c4-assessments`,
  `c4-evidence`, `c4-events`.
- Added matching `PAGE_META` entries (title/summary/owner `'C4'`).
- **No existing page, label or behavior removed.**

### `web/shared/app.js`

- Added one import: `import { renderC4Route } from './c4/c4_security.js';`
- Added 10 entries to the `renderers` map, each a closure calling
  `renderC4Route('<route>')`.
- **No existing renderer, route or behavior modified.**

### `web/shared/api.js`

- Appended a marked `// C4 Security Management` section after the
  existing exports: `C4_EVIDENCE_PAGES`, `C4_FILTER_DEFAULTS`,
  `c4FetchEvidence`, and `c4*` display helpers.
- Existing `getJson`/`endpoints` are byte-identical; C4 code calls
  `getJson(endpoints.evidence(...))` — no duplicate fetch logic.
- Per maintainer request, C4 helpers live in this single shared file
  rather than a separate `c4_api.js` (that file was removed).

No other shared/Core files touched (`styles.css`, `observability.js`,
`index.html` files unchanged — CSS is injected by the C4 module itself).

## 3. Features implemented (all 10 required)

| # | Feature | Route | Backend data |
| --- | --- | --- | --- |
| 1 | C4 Security Overview | `c4-overview` | `evidence('security')` — evaluations, accepted/quarantined/rejected counts + shares, recent reason codes |
| 2 | Device Trust Management (read-only) | `c4-devices` | `evidence('c4')` aggregated per device_id: totals by outcome, latest trust label/time. Cert lifecycle = NOT_ASSESSED (needs registry backend) |
| 3 | Certificate Management (observed) | `c4-certificates` | `certificate_fingerprint`/`certificate_serial` payload fields; revocation status NOT_ASSESSED until registry DB |
| 4 | Telemetry Integrity Monitoring | `c4-integrity` | REJECT events with SIGNATURE_/MALFORMED_/CERTIFICATE_/DEVICE_ reasons + `payload_sha256` + per-check summary |
| 5 | Replay Attack Detection | `c4-replay` | events flagged by REPLAY_/DUPLICATE_/SESSION_RESET/AUTHORIZED_RECOVERY reasons or `is_recovery`/`is_idempotent_duplicate` payload flags |
| 6 | Behavioral Anomaly Monitoring | `c4-anomalies` | QUARANTINE/SUSPICIOUS events with `behavioural_score`, `model_version`, MODEL_UNAVAILABLE detection via reason codes |
| 7 | Quarantine Management (read-only) | `c4-quarantine` | all QUARANTINE-routed events with category/score/model/reasons |
| 8 | Trust Assessment History | `c4-assessments` | full C4 event table: trust label, outcome, mandatory pass, score, model/policy versions, event category |
| 9 | Security Evidence Viewer | `c4-evidence` | expandable raw `payload` JSON per event (all enriched fields) |
| 10 | Security Event Logs | `c4-events` | chronological events with `security_event_category`, check-status summary, provenance |

Pre-existing Core evidence pages (`security`, `c4`, `security-alerts`,
`rejections`) are **unchanged** and remain the canonical list views;
the new C4 routes are specialized read-only projections of the same
data.

## 4. Backend endpoints used

Only `GET /api/v1/bootstrap/evidence/{page}` via `endpoints.evidence`
with the existing `{window_hours, source, zone}` filters. No new
endpoints, no POST, no invented fields. Evidence fields displayed are
exactly those produced by `components/c4_trust/evidence.py` +
`apps/observability/publish.from_c4` (verified by
`test_c4_ui_reads_only_known_payload_fields`).

## 5. Security posture of the frontend

- No certificate verification, signature checks, replay logic or trust
  decisions in JavaScript — enforced by `test_c4_js_no_forbidden_capabilities`
  (scans for crypto/sign/verify/fetch/storage patterns).
- No localStorage/sessionStorage — filter state is in-memory only.
- All values rendered are stored backend fields; missing data shows
  `—`/`NOT_ASSESSED`/`NO_DATA` notices, never fabricated numbers.
- `MODEL_UNAVAILABLE` quarantines are visibly labeled, not trusted.

## 6. Tests performed

- `pytest tests/unit/test_c4_frontend.py` — **9 passed**
- `node --input-type=module` import smoke test — module loads, exports
  `renderC4Route` (DOM rendering requires a browser; verified syntax +
  import graph).
- Full C4 suite re-run after changes — see final verification below.

## 7. Remaining limitations

1. **Read-only**: quarantine release, device enable/disable, cert
   revocation/renewal are backend policy actions — not exposed (correct
   per fail-closed design; awaits API/DB Core approvals).
2. **Registry-dependent views are partial**: device certificate
   lifecycle status and per-device security history beyond the 400-event
   evidence window require the approved persistent registry backend.
3. **Bounded sample**: evidence API caps at 400 events/window —
   aggregations are window-scoped and labeled as such.
4. **Empty-zone 400**: the known `zone=` bug still affects these pages
   until Core applies the documented one-line fix (frontend sends the
   same params as existing pages).
5. **Live data**: all views show NO_DATA honestly until real C4
   assessments are published through the integrated pipeline.
6. Browser-level visual verification pending (no automated browser test
   infra in repo; contract tests cover structure/fields/naming).
