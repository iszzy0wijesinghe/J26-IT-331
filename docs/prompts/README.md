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

## New start prompts (13 December 2026)

Use `START_C1_TEAM_2026-12-13.md`, `START_C2_TEAM_2026-12-13.md`, `START_C3_TEAM_2026-12-13.md`, `START_C4_TEAM_2026-12-13.md` in new chats **inside the GeoNex Full AI/ML Project**, after adding the handover and current repo to the Project's files if missing. The pre-13-Dec prompts remain as historical reference; these include the new Admin evidence events and Windows/macOS setup. Do not assume a GitHub branch was automatically created or updated by a chat.
