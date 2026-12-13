# Phased development gates, ownership and evidence

| Gate | Deliverable | Owners | Proof required |
|---|---|---|---|
| G0 | Protected main baseline + handoff + branches | Core and all owners | README/docs audit, Python 3.12 dependencies, unit/contract tests |
| G1 | Shared I/O schemas, device registry, feature-version policy | Core + C1–C4 | Contract tests, reviewed examples, migration and compatibility plan |
| G2 | Two-arm field UART/LoRa normal + two-way commands | IoT + Core, C2/C4 | Raw frames, ACK/retry logs, installed sensor inventory, rainfall calibration |
| G3 | C1/C2/C4 task datasets, baselines and candidate evaluation | C1/C2/C4 | Provenance, frozen splits, ablations, error cases, signed model registry artifacts |
| G4 | Golden Timeline + C3 sensors/risk model and risk-first schedule | C3 + Core | Temporal no-leak test, independent landslide Y where available, forecast uncertainty, no false safe |
| G5 | Integrated runtime + protected decisions | All | End-to-end two-zone failure/security/incident tests and release manifest |
| G6 | Admin web, Android survey, customer portal, VPS sync, geo-alert demo | Core Platform | RBAC zone isolation, GPS quality, sync outage/replay, provisional polygon labeling |
| G7 | Research evaluation and thesis evidence | All | Held-out metrics, failure cases, model ablations, actual hardware logs, limitations |

**Parallelism:** G2 hardware, G3 data/model and G6 API/frontend scaffolding may progress concurrently after G1 minimum shared contract review. C3 sequence builder can begin on historical data while event-label access is pending; avoid false accuracy claims.

## Mandatory common test conditions

- Clock skew, out-of-order/delayed packets, duplicate IDs, missing and corrupt readings.
- Both zones physically online; one offline; backup independent supply; device addition/removal without code changes.
- C4 malformed key, unknown device, failed authentication, replay; mandatory gate overrides behavioral ML.
- C1 dry spike vs credible rain-correlated neighbor rise; neighbor stale/absent.
- C2 long legit DEEP_SLEEP vs unexpected missing report, backup response and no-response, authorized SD replay.
- C3 irregular cadence, scenario shortcut controls, unsupported horizon, censored labels, delayed evidence, confirmed incident beyond window.
- Sync disconnected/reconnected, duplicate consumer events, wrong customer roles, stale portal data, alert dedup.
- Performance: p95 response latency, inference time and memory, radio packet loss/airtime, resource load, incident notifications where permitted.

## Scientific claim boundaries

Physical bench tests do not prove site-wide landslide prediction; synthetic event stress tests do not prove event precision; two real zones do not prove uninstrumented zone inference. Always report sample sizes and confidence intervals when feasible, scenario/source, hardware firmware versions, holdouts, failures and negative results.
