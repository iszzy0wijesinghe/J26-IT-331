# GeoNex collaborative Git workflow — fresh branches from main

**Safer application:** extract the overlay ZIP into a temporary folder and use its `APPLY_STARTER_SAFELY.py --repo <clone>` dry run followed by `--apply` on a clean Core feature branch. This avoids overwriting newer README/.gitignore text or existing files. Do **not** simply extract the entire full-repo ZIP onto a live checkout.

## Core kickoff PR first

The supplied ZIP is a **snapshot**, not a `.git` checkout. Open the official GitHub repository locally, preserve the existing main branch, create `feature/core-starter-20261207` from current remote main, then copy the **reviewed overlay**. Do not blindly copy the full snapshot over a newer remote checkout.

**Windows PowerShell:**

```powershell
# Run inside your already cloned, clean repository.
git status --short
git switch main
git pull --ff-only origin main
git switch -c feature/core-starter-20261207
# Copy files from GeoNex_Starter_Overlay.zip into THIS clone, inspect changes first.
git status --short
git diff --check
git diff --stat
python -m pytest -q tests/contract tests/unit
python -m scripts.setup.validate_demo_topology
git add README.md .gitignore AGENTS.md DEVELOPMENT_START_HERE.md DEVELOPMENT_HANDOVER_2026-12-07.md docs configs/demo/two_arm_topology.json shared/config/topology_registry.py scripts/setup/validate_demo_topology.py tests/unit/test_demo_topology.py components experiments firmware apps web mobile services
git commit -m "docs(core): freeze GeoNex two-arm development starter"
git push -u origin feature/core-starter-20261207
# Open PR; Core + owners review; merge into main.
```

**Branch naming after the bootstrap PR merges into `main`:**

```powershell
git switch main
git pull --ff-only origin main
git switch -c feature/c1-dataset-and-baselines
# or feature/c2-monitor-and-diagnosis
# or feature/c3-forecasting-and-risk
# or feature/c4-trust-and-telemetry
# or feature/core-iot-vps-integration
```

Each developer uses a separate clone or worktree (recommended) to avoid branch/worktree conflicts. Do not force-push `main`. Keep PRs narrow; run local tests; request impacted owners for shared contracts. New work inherits current `main`, avoiding old personal-branch code pollution. If old work is worth reusing, selectively cherry-pick reviewed commits after tests, never blindly merge the entire stale branch.

## Ownership

| Owner | Main owned paths | Shared changes require |
|---|---|---|
| C1 | `components/c1_credibility/`, `experiments/c1/`, `docs/components/C1*` | Core + any C3 user of C1 output |
| C2 | `components/c2_diagnostics/`, `experiments/c2/`, `docs/components/C2*` | Core/IoT for commands, C1/C4 and C3 for evidence |
| C3 | `components/c3_forecasting/`, `experiments/c3/`, `docs/components/C3*` | Core for risk/mode/forecast contracts, C1/C2/C4 for output features |
| C4 | `components/c4_trust/`, `experiments/c4/`, `docs/components/C4*` | Core/IoT for security envelope/provisioning |
| Core/IoT/Platform | `apps/`, `shared/`, `database/`, `firmware/`, `web/`, `mobile/`, `services/`, `configs/`, CI and deployment | All impacted component owners |

## Required PR checklist

- Summary; precise changed paths; trace to requirement/task IDs; design-decision implications.
- Dataset source and label provenance; no forbidden future features; evaluation protocol and model version.
- Unit/contract/integration tests with actual outputs; database/migration implications.
- If firmware, replay/ACK/timeout tests, actual board wiring and two-arm IDs.
- Explicit statement: `No change to shared contract` OR migration/version proposal and downstream impact.
- No secrets, exact customer coordinates, raw licensed datasets or bulky model artifacts.
