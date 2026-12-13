# Two-arm installation and telemetry inventory — template (do not fabricate entries)

| Zone | Registered device | Device role | Transport | Physical build report | GPS/depth/calibration/status |
|---|---|---|---|---|---|
| Z01 | `Z01-HUB-01` | Hub | LoRa TX/RX to Black Box | User reports Arm 01 built | Survey and validation pending |
| Z01 | `Z01-A-01` | Primary A | UART TX/RX to Hub 01 | User reports built | Survey and validation pending |
| Z01 | `Z01-B-01` | Primary B | UART TX/RX to Hub 01 | User reports built | Survey and validation pending |
| Z01 | `Z01-BK-01` | Independent backup | Direct LoRa TX/RX | User reports built | Independence/ACK validation pending |
| Z02 | `Z02-HUB-01` | Hub | LoRa TX/RX to Black Box | **Planned build** | Not yet surveyed |
| Z02 | `Z02-A-01` | Primary A | UART TX/RX to Hub 02 | **Planned build** | Not yet surveyed |
| Z02 | `Z02-B-01` | Primary B | UART TX/RX to Hub 02 | **Planned build** | Not yet surveyed |
| Z02 | `Z02-BK-01` | Independent backup | Direct LoRa TX/RX | **Planned build** | Not yet surveyed |

Each actual installation record must add: board and firmware SHA, sensor-instance IDs and depth, sensor count, coordinate capture method/uncertainty/time, supply mode, rainfall calibration, UART pin and link length, LoRa frequency/configuration/antenna/measurements, observed packet throughput, security provisioning evidence and photo/field report.

**Do not hardcode the number two** in runtime loops or database models. The `configs/demo/two_arm_topology.json` file is an example fixture, not the source of truth for the operational registry.
