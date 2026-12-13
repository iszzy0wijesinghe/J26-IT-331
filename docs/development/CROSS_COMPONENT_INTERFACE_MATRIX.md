# Cross-component ownership and handoff matrix

| Producer | Consumer | Required contract/evidence | Owner approval |
|---|---|---|---|
| IoT UART/LoRa gateway | C4 and persistent raw store | Parsed packet ID/time/device/sequence/signed provenance, RSSI/SNR | Core+IoT+C4 |
| C4 | C1, C2, Golden Timeline | `ACCEPT`/quarantine/reject policy, versioned trust evidence | C4+Core+C1+C2 |
| Registered sensor topology | C1 | same-zone neighbor eligibility/age/depth/location, calibrated rainfall | Core+C1 |
| C1 | C3 | observation credibility class and calibrated score, as-of timestamp | C1+C3 |
| Applied mode & receipt clock | C2 | device ACK, actual schedule version, expected report deadline | Core+C2 |
| C2 + Backup | C3 | episode diagnosis, recovered-value origin, missingness, age, confidence | C2+C3+C4 |
| Local Golden Timeline | C3 | quality-aware actual temporal sequence, version/availability | Core+C3 |
| C3 | Decision Engine | forecast windows, uncertainty/unsupported states, conditional recommendations | C3+Core |
| Decision Engine | IoT & notification | policy, command ID, expiry, approval, ACK, incident state | Core+IoT+C4 |
| Local AI host | VPS | published forecasts/alarms/statuses, source versions and event IDs | Core/Backend |
| VPS | Local AI | approved property/site/device registries and policy updates with versioning | Core/Backend+IoT |
| Admin/Android/Customer | VPS API | OAuth-like sessions, RBAC/site scopes, verified location change review | Platform/Auth/GIS |

**Important:** Transport packet schemas and their compressed encoding must not be designed independently by C1, C2, C3, C4 owners; Core+IoT+C4 jointly govern it.
