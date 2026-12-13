# Design Decision Register — development freeze 2026-12-07

| Key | Finalized decision | Not implied / acceptance gate |
| --- | --- | --- |
| D01 | Two physical demonstration arms, each Hub + Type A + Type B + independent Backup; shared gateway and host | Arm 02 not yet built; two zones do not establish general hazard coverage |
| D02 | Type A and B transmit/receive over wired UART to their Hub | distance/3.3 V levels, unique addressing, CRC, timeouts and concurrency must be verified; RS-485 transceiver may be needed for long runs |
| D03 | Hub and independent Backup communicate LoRa TX/RX with Main Black Box | real bidirectional command ACK, receive windows, authentication, duty/traffic tests needed |
| D04 | Existing cup + water-level rain-gauge mechanism remains MVP design | quantitative mm accumulation requires collector-area and height/volume calibration; float-only detection insufficient |
| D05 | LoRa 10 km line-of-sight target | not guaranteed actual range/capacity; confirm regulatory conditions |
| D06 | Dynamic zones/pipes/sensors from registry; no hardcoded count | demo fixture contains two arms; registration and load tests still required |
| D07 | C1 classification CLEAN/ANOMALY/VALID_EVENT with rainfall and neighbor context | no replacement of genuine extremes with fault label by assumption |
| D08 | C2 mode-aware independent timer + diagnosed silence + independent Backup validation + constrained recovery | possible zone damage ≠ independent landslide truth |
| D09 | C3 future environmental trajectories + independent event risk; variable horizon, versioned timeline, uncertainty, conditional modes | event claims require real labels; no automatic safe on expiry |
| D10 | C4 deterministic cryptographic verification fail-closed + trained behavioral model | RF/XGBoost candidates; firmware proof pending |
| D11 | Offline research/candidate selection and separate online inference, one model registry and compatible system bundle | no automatic unreviewed model promotion |
| D12 | Local AI/DB and custom VPS/DB, bidirectional authenticated outbox/inbox | data authority, idempotency, offline behavior required; no blind bidirectional SQL replication |
| D13 | Admin web + Android field survey + customer web portal | exact customer/property locations protected, location amendments reviewed |
| D14 | Provisional MVP geographic polygons for demonstration, separately approved from scientifically valid impact polygons | cannot automatically infer risk of uninstrumented nearby areas |
| D15 | No destructive repo reset: use provided main as initial foundation, create fresh personal branches from updated main | old personal branches not part of current main ZIP; audit before transplant |
| D16 | Source/data/feature contracts governed by Core change process | frozen docs 00–14 preserved, change proposals versioned |

**Change policy:** New proposal -> impacted owners review -> versioned decision record -> tests and staged integration -> approval. Record rejected choices as well. See `docs/development/SHARED_CONTRACTS_AND_DATA_POLICY.md`.
