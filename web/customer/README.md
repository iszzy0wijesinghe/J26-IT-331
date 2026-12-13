# GeoNex Customer Portal — Development Foundation

Entrypoint: `/ui/customer/` via loopback-only `apps.api.bootstrap`. Uses the same `web/shared/` components as the Admin dashboard.

Implemented: responsive preview navigation and safe, explicitly unavailable states for property overview, C3 risk forecasts, warnings, customer properties and profile preferences.

Not implemented: authentication, real account data, location verification, production forecasting, warning delivery and user edits. **Never display missing risk predictions as LOW or SAFE.** Property-location corrections require review and version history before affecting targeted alerts.

**Owned by Core UI and Customer/API team.** C3 supplies approved forecast contracts, not direct frontend model execution.
