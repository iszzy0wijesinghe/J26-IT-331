# Core UI Bootstrap — Test Evidence (2026-12-07)

## Environment

- Local isolated tool container: Python 3.13.5 (project specifies Python 3.12); FastAPI 0.128.2, Pydantic 2.13.5, pytest 9.0.2, httpx 0.28.1.
- Database driver (`psycopg`) and `ruff` are not installed in this test container.
- No live physical IoT or production database was connected.

## Executed

| Test | Result |
| --- | --- |
| `pytest -q tests/unit/test_ui_bootstrap.py tests/contract/test_ui_shared_navigation.py tests/unit/test_demo_topology.py` | 15 passed |
| `pytest -q tests/contract tests/unit -k 'not database_foundation'` | 96 passed, 4 deselected |
| `python -m scripts.setup.validate_demo_topology` | JSON fixture schema and two zones validated; physical status not proved |
| `node --check web/shared/app.js` and `api.js`, `config.js` | Passed |
| HTTP `GET /api/v1/bootstrap/docs` on loopback with explicit enable | HTTP 200; repository Markdown catalog returned |
| HTTP `GET /ui/admin/` on loopback with explicit enable | HTTP 200, local static UI served |
| `ruff check` | Not executed: ruff unavailable in container |
| Full PostgreSQL end-to-end suite | Not executed: psycopg/database not configured |
| Headless browser screenshot | Unavailable in this container: browser administrator blocked loopback navigation; manual human visual check remains required |

## Security checks

- Preview UI/API returns 404 without explicit opt-in.
- Remote client addresses return 404 even if opt-in is enabled.
- Bootstrap endpoints are read-only; non-GET docs request returns 405.
- Document lookup uses allowlisted Markdown catalog, not a general filesystem read; non-doc paths return 404.
- Source and frontend prominently label design fixture, unavailable risk status, no live operations.

## Before release on the team workstation

- [ ] Run Python 3.12 with `pip install -e ".[dev,ui]"`.
- [ ] Run `ruff check` and all tests, including database integration with TimescaleDB.
- [ ] Open Admin/Customer routes in a browser and verify desktop/mobile responsiveness.
- [ ] Navigate all Admin/Customer pages, search Markdown docs and inspect source display.
- [ ] Confirm remote client and production environment cannot reach preview routes.
- [ ] Review/approve the change manifest and Git PR; then merge to main.
