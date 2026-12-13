# Shared GeoNex UI Foundation — Core-owned

This is a **dependency-free, runnable local bootstrap UI**, not the final production authentication service. It deliberately uses browser-native ES modules so the team can inspect its code and launch a working preview without a frontend package manager. The architecture blueprint's React recommendation remains a **future frontend framework candidate**; any migration must preserve routes/data contracts and should be proposed as a separate reviewed PR.

## Entrypoints

- `web/admin/index.html` — Admin operations scaffold
- `web/customer/index.html` — Customer self-service scaffold
- `web/shared/styles.css` — common responsive design system
- `web/shared/config.js` — nav/routes and component ownership mapping
- `web/shared/api.js` — versioned API accessor
- `web/shared/app.js` — shared rendering/router and documentation reader

The same CSS, components and API contract are reused across both entrypoints. Distinct users, roles, permissions and production endpoints MUST be implemented server-side; navigation visibility is not authorization.

## Not implemented

No real login, RBAC, customer registry, live sensor charts, incident acknowledgement, ML training, champion promotion, email/SMS or GPS update exists here. Do not wire live device commands to these preview pages. Their module boundaries are ownership scaffolds only.

## Integration rule for each component

C1–C4 must publish versioned server-side APIs or contracts through Core. Do not directly import other component code into frontend files. Core will replace `bootstrap/` fixture endpoints with secured operational endpoints after authentication, API design and tests are approved. Do not expose `/api/v1/bootstrap` outside local preview.


## Observability extension (December 2026)

`observability.js` renders read-only Data & Integrity (C1/C2/Golden) and Security Management (C4) pages. Data comes only from `/api/v1/bootstrap/evidence/{page}`. No simulated graph data, risk estimates or accounts. Local backend requires explicit flags `GEONEX_UI_PREVIEW_ENABLED=1` and `GEONEX_OBSERVABILITY_DB_ENABLED=1` and successful Alembic migrations. See `docs/development/OBSERVABILITY_AND_CONCURRENT_HANDOVER.md`.
