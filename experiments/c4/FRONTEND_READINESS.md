# C4 Frontend Readiness Checklist

Scope: Security Management dashboard (`web/shared/observability.js`,
Core-owned) fed by `/api/v1/bootstrap/evidence/{page}` →
`apps/observability/read.py` → `component_evidence_events`.

C4 evidence payload (produced by `components/c4_trust/evidence.py`,
extending Core's `from_c4`):

```
mandatory_security_pass, trust_label, trust_score, behavioural_score,
routing_outcome, reason_codes[], model_version, security_policy_version,
assessment_context,
# C4-enriched additions:
security_event_category, security_checks[{name,status,reason_codes}],
payload_sha256, is_idempotent_duplicate, is_recovery,
certificate_serial, certificate_fingerprint, data_provenance
```

## Field-by-field compatibility

| Dashboard need | Evidence field | Status |
| --- | --- | --- |
| Total evaluated packets | `security.evaluations` (count of C4 ASSESSMENT events) | READY — real rows only |
| Accepted packets | `security.accepted_packets` (distinct packet_ids, ACCEPT) | READY |
| Quarantined packets | `security.quarantined_packets` | READY |
| Rejected packets | `security.rejected_packets` | READY |
| Routing outcome per row | `payload.routing_outcome` | READY |
| Mandatory pass flag | `payload.mandatory_security_pass` | READY |
| Trust/behavioral scores | `payload.trust_score`, `behavioural_score` | READY |
| Reason codes / rejection reasons | `payload.reason_codes` + `recent_reason_counts` | READY |
| Device identification | `device_id` column | READY |
| Packet reference | `packet_id` column | READY |
| Zone + time filtering | `zone_id`, `occurred_at` | READY |
| Model/policy version | `model_version`, `security_policy_version` in payload | AVAILABLE (not currently rendered — optional UI addition, Core decision) |
| Certificate status per device | **NOT in evidence** | GAP — needs registry-backed read (DB proposal §2.2) or dedicated endpoint |
| Per-check detail (5 mandatory checks) | `security_checks` in payload | AVAILABLE (additive; current UI shows reason codes — deeper drill-down optional) |
| Cert fingerprint/serial | `certificate_fingerprint`, `certificate_serial` | AVAILABLE (additive) |
| Security event timeline | `occurred_at` ordering on c4/security-alerts/rejections pages | READY |
| Rejection reason distribution | `recent_reason_counts` (bounded recent sample) | READY — note: sample-bounded, documented in UI copy |

## Status semantics already honored by the UI

- `NO_DATA` when zero C4 events — explicit "must not imply 100%
  security" notice (observability.js:149).
- `NOT_ASSESSED` for null share percentages.
- `MODEL_UNAVAILABLE` surfaces via `processing_status`/reason codes —
  QUARANTINE rows appear on security-alerts; no special badge yet
  (optional).
- Amber notices distinguish flagged packets from quantified risk —
  consistent with C4's "no fabricated statistics" rule.

## Known defect — empty-zone HTTP 400 (proposal only)

Root cause confirmed: `filters.zone=''` → `?zone=` → rejected by
`apps/api/bootstrap.py:172` (`not zone` → 400) and mirrored in
`apps/observability/read.py:192`.

Fix proposal (Core-owned, NOT applied): normalize `zone = zone or None`
in `bootstrap.py` before validation; optionally same in `read.py`.
Frontend alternative: strip falsy filters in `observability.js` before
`URLSearchParams`. See `INTEGRATION.md` §3.

## Post-integration verification checklist (for Core/QA)

Run after real C4 evidence flows (requires API + DB integration):

- [ ] `security` page shows non-zero `evaluations` matching known test packets.
- [ ] ACCEPT/QUARANTINE/REJECT counts sum correctly; shares are
      percentages of evaluations, not invented.
- [ ] `c4` page lists assessments with correct device/zone/packet ids.
- [ ] `security-alerts` shows only REJECT+QUARANTINE; `rejections` only REJECT.
- [ ] Reason-code counts reflect actual `reason_codes` payloads
      (e.g., `STALE_PACKET`, `REPLAY_*`, `MODEL_UNAVAILABLE`).
- [ ] Zone filter works for a real zone id; empty/blank zone = all zones
      (after 400 fix).
- [ ] `MODEL_UNAVAILABLE` quarantine rows are visibly quarantined, not accepted.
- [ ] Rejected packets do NOT appear as trusted observations on
      integrity/golden pages.
- [ ] Evidence rows contain `certificate_fingerprint` + `security_checks`
      (verify via DB or API payload inspection).
- [ ] No fabricated rows: every displayed event traces to a
      `component_evidence_events` row with `component='C4'`.

## Gaps requiring decisions (not C4-blocking)

1. Device certificate lifecycle view (ACTIVE/REVOKED/SUPERSEDED per
   device) — needs DB proposal approval + read endpoint.
2. Drill-down UI for `security_checks` per assessment — optional
   frontend enhancement, Core-owned.
3. Model version display on dashboard — payload already carries it.
