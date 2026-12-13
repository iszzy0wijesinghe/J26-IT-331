# Engineering risks and acceptance gates (R01–R12)

| ID | Current decision | Unresolved work / evidence to close |
|---|---|---|
| R01 CRITICAL | C1/C2 can improve trusted C3 inputs | Independent verified landslide-event labels, times/locations, no-event observation coverage; synthetic flagged |
| R02 HIGH | A/B -> Hub UART TX/RX | Physical length/level/wiring, framing, error detection, addressing, failure recovery |
| R03 HIGH | Reuse existing boards | Real authenticated envelope and key provisioning; device verification and negative tests |
| R04 HIGH | Two-way LoRa to Hub/Backup | RX windows/ACK/query/command/backup independence and real-world tests |
| R05 HIGH | Cup plus water-level rainfall | Units, collector area, level-to-volume conversion and calibration precision |
| R06 HIGH | 10 km LOS target | License/conditions, field range, throughput, loss, collision, device count capacity |
| R07 CRITICAL | Provisional MVP polygons | Independent impact area review before any real-world impact claims/customer-exclusive targeting |
| R08 HIGH | Android high accuracy positioning | Collect meter uncertainty, repeat fixes, verified coordinates, boundary conservative matching |
| R09 CRITICAL | C1/C2 fault awareness + C3/Decision Engine safety | NEVER convert unknown to safe, no timer-based all-clear, protected incident clearance tests |
| R10 MEDIUM/HIGH | Local AI + VPS with two-way sync | Outbox/inbox idempotency, authority, offline survival, conflict and load tests |
| R11 HIGH | Same integrated model bundle | Schema/version compatibility test, staging, release manifest, shadow and rollback |
| R12 HIGH | Encryption + protected messaging | Keys/TLS/access policy, queue/receipts, provider failure, local alarm, PDPA review |

Severity is the current design baseline, not a substitute for a formal risk scoring process. Only mark `VERIFIED` when reproducible acceptance evidence exists.
