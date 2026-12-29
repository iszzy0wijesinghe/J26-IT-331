"""Local-only GeoNex UI and read-only documentation bootstrap (not production API).

Run on 127.0.0.1 with GEONEX_UI_PREVIEW_ENABLED=1. The preview is intentionally
NOT authenticated; therefore no API or web route is accessible by default or
from non-loopback clients, even when the preview flag is enabled.

This module neither creates users nor modifies the database, device configuration,
models, operating modes, or forecasts. Its role is to provide a contract-safe UI
foundation for the concurrent development teams.
"""

from __future__ import annotations

import ipaddress
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from shared.config.topology_registry import load_topology_fixture
from apps.observability.read import ALLOWED_PAGES, get_dashboard_page
from database.session import create_database_engine, create_session_factory

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
DOC_ROOT = ROOT / "docs"
DOC_LIMIT_BYTES = 512 * 1024

app = FastAPI(
    title="GeoNex Local UI Bootstrap",
    description="Local developer-only preview. Not the authenticated production API.",
    version="0.2.0-dev",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _preview_allowed(request: Request) -> bool:
    return (
        os.getenv("GEONEX_UI_PREVIEW_ENABLED", "").strip() == "1"
        and _is_loopback(request.client.host if request.client else None)
    )


def _require_preview(request: Request) -> None:
    if not _preview_allowed(request):
        raise HTTPException(status_code=404, detail="Unavailable")


def _permitted_docs() -> dict[str, Path]:
    """An explicit read-only catalog. Never accept arbitrary file paths."""
    paths: list[Path] = []
    root_docs = (
        "README.md", "AGENTS.md", "DEVELOPMENT_START_HERE.md",
        "DEVELOPMENT_HANDOVER_2026-12-07.md",
    )
    for candidate in root_docs:
        file = ROOT / candidate
        if file.is_file():
            paths.append(file)
    if DOC_ROOT.is_dir():
        paths.extend(sorted(DOC_ROOT.rglob("*.md")))
    catalog: dict[str, Path] = {}
    for file in paths:
        try:
            resolved = file.resolve(strict=True)
            # Defend against symlink escapes (especially from docs/).
            if not resolved.is_relative_to(ROOT) or not resolved.is_file():
                continue
            if resolved.stat().st_size > DOC_LIMIT_BYTES:
                continue
            rel = file.relative_to(ROOT).as_posix()
            catalog[rel] = resolved
        except (OSError, ValueError):
            continue
    return catalog


@app.get("/api/v1/health")
def health() -> dict[str, str]:
    # No auth/user/system state, health safe even without preview.
    return {"service": "geonex-ui-bootstrap", "state": "BOOTSTRAP_ONLY", "live_data": "NO"}


@app.get("/api/v1/bootstrap/topology")
def topology(request: Request) -> dict:
    _require_preview(request)
    fixture = load_topology_fixture(ROOT / "configs/demo/two_arm_topology.json")
    return {
        "source": "DESIGN_FIXTURE_NOT_LIVE",
        "is_live": False,
        "data": fixture.model_dump(mode="json"),
    }


@app.get("/api/v1/bootstrap/modules")
def modules(request: Request) -> dict:
    _require_preview(request)
    return {
        "source": "DEVELOPMENT_PLAN",
        "is_live": False,
        "modules": [
            {"id": "C1", "title": "Sensor credibility", "owner": "C1", "state": "NOT_CONNECTED"},
            {"id": "C2", "title": "Silence diagnosis", "owner": "C2", "state": "NOT_CONNECTED"},
            {"id": "C3", "title": "Environmental and risk forecasting",
             "owner": "C3", "state": "NOT_CONNECTED"},
            {"id": "C4", "title": "Telemetry trust", "owner": "C4", "state": "NOT_CONNECTED"},
            {"id": "CORE", "title": "Decision engine / IoT / VPS",
             "owner": "Core", "state": "NOT_CONNECTED"},
        ],
    }


@app.get("/api/v1/bootstrap/docs")
def docs_catalog(request: Request) -> dict:
    _require_preview(request)
    items = []
    for identifier, file in _permitted_docs().items():
        group = (
            identifier.split("/")[1]
            if identifier.startswith("docs/") and identifier.count("/") >= 2
            else "root"
        )
        items.append({"id": identifier, "title": file.stem.replace("_", " "), "group": group})
    return {"source": "REPOSITORY_MARKDOWN_READ_ONLY", "documents": items}


@app.get("/api/v1/bootstrap/docs/{document_path:path}")
def docs_content(document_path: str, request: Request) -> dict:
    _require_preview(request)
    # A strict catalog lookup prevents traversal, files outside docs, and secrets.
    file = _permitted_docs().get(document_path)
    if file is None:
        raise HTTPException(status_code=404, detail="Document not found")
    try:
        markdown = file.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise HTTPException(status_code=404, detail="Document unavailable") from None
    return {"id": document_path, "format": "markdown", "markdown": markdown}


@app.get("/api/v1/bootstrap/evidence/{page}")
def evidence_page(
    page: str,
    request: Request,
    window_hours: int = Query(default=168),
    source: str = Query(default="PHYSICAL_DEMO"),
    zone: str | None = Query(default=None),
) -> dict:
    """Explicit opt-in read-only view of actually persisted GeoNex records.

    No synthetic fallback, no assessment generation, no production commands.
    This endpoint is NOT a production authenticated Admin interface.
    """
    _require_preview(request)
    if page not in ALLOWED_PAGES or window_hours not in (24, 168, 720, 2160):
        raise HTTPException(status_code=400, detail="Unsupported page or time window")
    if source not in {"PHYSICAL_DEMO", "SYNTHETIC", "SIMULATED", "EXTERNAL", "ALL"}:
        raise HTTPException(status_code=400, detail="Unsupported evidence origin")
    if zone is not None and (not zone or len(zone) > 128 or
                             not all(c.isalnum() or c in "-_" for c in zone)):
        raise HTTPException(status_code=400, detail="Invalid zone identifier")
    if os.getenv("GEONEX_OBSERVABILITY_DB_ENABLED", "").strip() != "1":
        return {
            "schema_version": "1.0", "status": "NOT_CONNECTED", "is_live": False,
            "source": "NO_DATABASE_ACCESS", "rows": [], "totals": {}, "security": None,
            "series": {"raw": [], "c1_clean": [], "golden": [], "backup_recovered": []},
            "sensor_options": [], "correlations": [], "recent_reason_counts": [],
            "message": "Set GEONEX_OBSERVABILITY_DB_ENABLED=1 for local read-only DB preview.",
        }
    # Fresh, short-lived session per request. The production API will replace
    # this with an authenticated, RBAC-scoped read service.
    try:
        engine = create_database_engine()
        try:
            factory = create_session_factory(engine)
            with factory() as session:
                return get_dashboard_page(session, page=page, window_hours=window_hours,
                                          zone=zone, source=source)
        finally:
            engine.dispose()
    except Exception:
        # Do not expose database DSNs or internal exceptions to the browser.
        raise HTTPException(status_code=503, detail="Local evidence store unavailable or migration missing") from None


# C4 monitoring preview: mount the component router read-only, behind the
# same loopback + GEONEX_UI_PREVIEW_ENABLED gate as every other preview
# route. The authorize callback re-checks the preview gate per request and
# grants only local read scopes — no production auth is implied. This is a
# Core-owned file; the mount is dev-preview only and needs Core review.
if os.getenv("GEONEX_OBSERVABILITY_DB_ENABLED", "").strip() == "1":
    from components.c4_trust.monitoring_api import (
        MonitoringAccess,
        build_c4_monitoring_router,
    )
    from shared.enums import SourceOrigin

    _preview_monitoring_engine = create_database_engine()
    _preview_monitoring_factory = create_session_factory(
        _preview_monitoring_engine
    )

    def _preview_c4_authorize(request: Request) -> MonitoringAccess:
        _require_preview(request)
        return MonitoringAccess(
            allowed_origins=frozenset({
                SourceOrigin.SIMULATED,
                SourceOrigin.SYNTHETIC,
                SourceOrigin.PHYSICAL_DEMO,
                SourceOrigin.EXTERNAL,
            }),
            allow_all_zones=True,
        )

    app.include_router(
        build_c4_monitoring_router(
            session_factory=_preview_monitoring_factory,
            authorize=_preview_c4_authorize,
        )
    )


@app.get("/")
def index(request: Request):
    _require_preview(request)
    return RedirectResponse(url="/ui/admin/")


@app.middleware("http")
async def protect_static_preview(request: Request, call_next):
    if request.url.path.startswith("/ui") and not _preview_allowed(request):
        return JSONResponse(status_code=404, content={"detail": "Unavailable"})
    return await call_next(request)


if WEB.is_dir():
    app.mount("/ui", StaticFiles(directory=WEB, html=True), name="local-ui")


if __name__ == "__main__":
    import uvicorn

    print("GeoNex UI bootstrap: loopback-only, no accounts, no live data, no production commands")
    print("Set GEONEX_UI_PREVIEW_ENABLED=1 to enable the local preview")
    uvicorn.run("apps.api.bootstrap:app", host="127.0.0.1", port=8000)
