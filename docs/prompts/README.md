# GeoNex chat startup prompts

Copy the content of the relevant prompt to a **new chat in the same GeoNex Project** together with the current repository branch/attachment. The phrase `I'm C1` etc is an **instructional convention**, not a registered automatic tool or an implicit Git checkout. Chats must examine actual code before proposing file changes.

| Message | Prompt file | Guide | Branch |
|---|---|---|---|
| `I'm C1` | `START_C1.md` | `../components/C1_DEV_START.md` | `feature/c1-dataset-and-baselines` |
| `I'm C2` | `START_C2.md` | `../components/C2_DEV_START.md` | `feature/c2-monitor-and-diagnosis` |
| `I'm C3` | `START_C3.md` | `../components/C3_DEV_START.md` | `feature/c3-forecasting-and-risk` |
| `I'm C4` | `START_C4.md` | `../components/C4_DEV_START.md` | `feature/c4-trust-and-telemetry` |
| `I'm Core / IoT` | `START_CORE.md` | `../development/CORE_AND_IOT_PLATFORM_PLAN.md` | `feature/core-iot-vps-integration` |

**Every component chat must keep the same full GeoNex architecture, yet implement only its owned scope**. Shared interface changes require Core review; two-arm setup remains a whole-system requirement.
