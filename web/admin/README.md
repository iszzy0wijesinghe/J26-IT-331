# GeoNex Admin Dashboard — Development Foundation

Entrypoint: `/ui/admin/` via `apps.api.bootstrap` **on loopback only**, or `web/admin/index.html` via the approved local static server. It shares its components and styles with Customer Portal in `web/shared/`.

Navigation is implemented for overview, sites, devices, monitoring, C3 forecasts, ML candidates, incidents, users/RBAC, customer property registry, SMS/email, audit logs and Markdown documentation. Pages clearly state that live services have **not** been connected. No account registration, permission changes, physical commands or ML promotion are available yet.

**Owned by Core UI.** C1–C4 owners may propose required read API payload schemas and screenshots but should not alter shared navigation or privilege boundaries independently.

Next integrations: authenticated VPS API, site/device registry, source-backed monitoring, C3 uncertainty timeline, model registry workflows, audited notifications and authorized emergency lifecycle.
