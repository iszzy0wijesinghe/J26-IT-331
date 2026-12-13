# GeoNex API module

The original `apps/api/` package is preserved. `apps/api/bootstrap.py` adds a **local-only read-only development bootstrap** for shared Admin/Customer UI and Markdown documents. It is not the final production authentication or business API.

```
$env:GEONEX_UI_PREVIEW_ENABLED="1"  # Windows PowerShell
python -m apps.api.bootstrap
```

The preview always binds to `127.0.0.1` and refuses remote clients even with the flag enabled. API endpoints under `/api/v1/bootstrap` expose only the public design topology fixture, proposed component status and allowlisted repository Markdown. No databases or AI models are touched.

For future secured operational APIs, write a separate reviewed service with authentication, RBAC, resource-scoped authorization, audit and tests. Do not make `/api/v1/bootstrap` a production public interface.
