"""C4 monitoring router for authenticated Core integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from components.c4_trust.postgres_monitoring import PostgresC4Monitoring
from shared.enums import SourceOrigin


@dataclass(frozen=True)
class MonitoringAccess:
    """Access scope supplied exclusively by Core authorization."""

    allowed_origins: frozenset[SourceOrigin]
    allowed_zones: frozenset[str] = frozenset()
    allow_all_zones: bool = False
    allow_global_ingestion: bool = False


def build_c4_monitoring_router(
    *,
    session_factory: Callable[[], Session],
    authorize: Callable[..., MonitoringAccess],
    ingestion_snapshot: Callable[[Session, datetime], dict] | None = None,
) -> APIRouter:
    """Create the router without mounting it or bypassing Core auth."""

    router = APIRouter(
        prefix="/api/v1/c4/monitoring",
        tags=["C4 Monitoring"],
    )

    authorization_dependency = Depends(authorize)

    @router.get("/summary")
    def summary(
        response: Response,
        source: SourceOrigin,
        access: MonitoringAccess = authorization_dependency,
        window_hours: int = Query(default=168),
        zone: str | None = Query(default=None, max_length=128),
    ) -> dict:
        response.headers["Cache-Control"] = "no-store"

        if not isinstance(access, MonitoringAccess):
            raise HTTPException(
                status_code=403,
                detail="Monitoring access denied",
            )

        if source.value == "ALL" or source not in access.allowed_origins:
            raise HTTPException(
                status_code=403,
                detail="Data origin access denied",
            )

        if window_hours not in (24, 168, 720, 2160):
            raise HTTPException(
                status_code=400,
                detail="Unsupported monitoring time window",
            )

        if zone is not None and (
            not zone
            or not all(c.isalnum() or c in "-_" for c in zone)
        ):
            raise HTTPException(
                status_code=400,
                detail="Invalid zone identifier",
            )

        if access.allow_all_zones is not True:
            if zone is None or zone not in access.allowed_zones:
                raise HTTPException(
                    status_code=403,
                    detail="Zone access denied",
                )

        end = datetime.now(UTC)
        start = end - timedelta(hours=window_hours)

        try:
            with session_factory() as session:
                result = PostgresC4Monitoring(session).summary(
                    source_origin=source,
                    window_start=start,
                    window_end=end,
                    zone_id=zone,
                )

                if (
                    ingestion_snapshot is not None
                    and access.allow_global_ingestion is True
                    and access.allow_all_zones is True
                    and source is SourceOrigin.SIMULATED
                    and zone is None
                ):
                    result["ingestion"] = ingestion_snapshot(
                        session,
                        end,
                    )

        except Exception:
            # Never expose database credentials or internal SQL errors.
            raise HTTPException(
                status_code=503,
                detail="C4 monitoring store unavailable",
                headers={"Cache-Control": "no-store"},
            ) from None

        return {
            "schema_version": "1.0",
            "status": "AVAILABLE",
            **result,
        }

    return router
