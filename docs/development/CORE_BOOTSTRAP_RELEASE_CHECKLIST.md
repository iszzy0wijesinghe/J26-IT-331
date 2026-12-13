# Core Bootstrap Release Checklist — Before Team Handover

1. Confirm the current remote main revision and compare with the provided `J26-IT-331-main.zip` baseline.
2. Create `feature/core-shared-ui-md-bootstrap-20261207` from updated main.
3. Extract Core UI overlay into a **separate** folder outside the Git clone.
4. Run the supplied checksum-manifest installer in preview mode. Stop on any unexpected conflict.
5. Apply on a **clean feature branch**, never direct to main.
6. Confirm `git status` and review all added/modified files; no deletions are expected.
7. Install Python 3.12 `.[dev,ui]`; start TimescaleDB if running integration tests.
8. Run the UI/topology/contract and full tests. Record missing environment dependencies separately.
9. Run `ruff check`, `node --check` and local visual UI smoke test.
10. Verify Admin → Project documents browses checked-in Markdown files; confirm customer portal cannot view admin docs.
11. Confirm UI cannot be reached off loopback; no real auth, customer details or critical device commands are present.
12. Open reviewed Core PR with evidence; merge to main only after approval.
13. Have C1/C2/C3/C4 developers fetch updated main and branch independently.
14. Agree on shared contract changes through Core reviewed PRs to avoid parallel merge conflicts.
15. Keep Arm 02 physical construction and hardening as explicit TODO; no claims of two verified arms.
