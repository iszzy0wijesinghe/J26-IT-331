"""Loopback-only C4 research API and background worker."""

import asyncio
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from apps.observability.read import get_dashboard_page
from components.c4_trust.ingest_admission import SlidingWindowIngestLimiter
from components.c4_trust.ingest_api import (
    IngestBinding,
    build_c4_ingest_router,
)
from components.c4_trust.monitoring_api import (
    MonitoringAccess,
    build_c4_monitoring_router,
)
from components.c4_trust.postgres_inbox_retention import PostgresInboxRetentionPlanner
from components.c4_trust.postgres_ingest_capacity import PostgresInboxCapacityGuard
from components.c4_trust.research_ingestion_monitoring import (
    build_research_ingestion_snapshot,
)
from components.c4_trust.research_runtime import (
    ResearchRuntime,
    running_research_runtime,
)
from shared.enums import SourceOrigin

logger = logging.getLogger(__name__)
_DEMO_LOCK = Lock()


async def worker_loop(
    runtime: ResearchRuntime,
    stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        try:
            result = await asyncio.to_thread(
                runtime.worker.process_next
            )

            delay = 0.1 if result is not None else 0.5

        except Exception as error:
            logger.warning(
                "Research worker error: %s",
                type(error).__name__,
            )
            delay = 1.0

        try:
            await asyncio.wait_for(
                stop.wait(), timeout=delay
            )
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    directory = Path(
        os.environ["GEONEX_C4_RESEARCH_MODEL_DIR"]
    )

    digest = os.environ[
        "GEONEX_C4_RESEARCH_BUNDLE_SHA256"
    ]

    ingest_token = os.environ[
        "GEONEX_C4_RESEARCH_INGEST_TOKEN"
    ]

    monitor_token = os.environ[
        "GEONEX_C4_RESEARCH_MONITOR_TOKEN"
    ]

    if (
        len(ingest_token) < 32
        or len(monitor_token) < 32
        or ingest_token == monitor_token
    ):
        raise RuntimeError(
            "Separate research authentication tokens required"
        )

    with running_research_runtime(
        directory,
        expected_bundle_sha256=digest,
    ) as runtime:

        app.state.runtime = runtime
        app.state.demo_generated = False
        app.state.ingest_token = ingest_token
        app.state.monitor_token = monitor_token

        stop = asyncio.Event()

        task = asyncio.create_task(
            worker_loop(runtime, stop)
        )

        try:
            yield
        finally:
            stop.set()
            await task


app = FastAPI(
    title="GeoNex C4 Research API",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost"],
)


def require_token(
    authorization: str | None,
    expected: str,
) -> None:
    if authorization is None or not secrets.compare_digest(
        authorization.encode(),
        f"Bearer {expected}".encode(),
    ):
        raise HTTPException(
            status_code=401,
            detail="Research authentication required",
        )


def authorize_ingest(
    authorization: str | None = Header(default=None),
) -> IngestBinding:

    require_token(
        authorization,
        app.state.ingest_token,
    )

    device = app.state.runtime.device

    return IngestBinding(
        device.device_id,
        device.zone_id,
        SourceOrigin.SIMULATED,
    )


def authorize_monitoring(
    authorization: str | None = Header(default=None),
) -> MonitoringAccess:

    require_token(
        authorization,
        app.state.monitor_token,
    )

    return MonitoringAccess(
        allowed_origins=frozenset({
            SourceOrigin.SIMULATED
        }),
        allow_all_zones=True,
        allow_global_ingestion=True,
    )


def session_factory():
    return app.state.runtime.session_factory()


research_rate_limiter = SlidingWindowIngestLimiter()

research_capacity_guard = PostgresInboxCapacityGuard()

research_retention_planner = PostgresInboxRetentionPlanner()


def research_ingestion_snapshot(session, as_of):
    return build_research_ingestion_snapshot(
        session,
        rate_limiter=research_rate_limiter,
        capacity_guard=research_capacity_guard,
        retention_planner=research_retention_planner,
        as_of=as_of,
    )


app.include_router(
    build_c4_ingest_router(
        session_factory=session_factory,
        authorize=authorize_ingest,
        rate_limiter=research_rate_limiter,
        capacity_guard=research_capacity_guard,
    )
)

app.include_router(
    build_c4_monitoring_router(
        session_factory=session_factory,
        authorize=authorize_monitoring,
        ingestion_snapshot=research_ingestion_snapshot,
    )
)


@app.get(
    "/research/status",
    dependencies=[Depends(authorize_monitoring)],
)
def research_status():
    runtime = app.state.runtime

    return {
        "status": "RUNNING",
        "device_id": runtime.device.device_id,
        "zone_id": runtime.device.zone_id,
        "model_version": runtime.model.model_version,
        "threshold": runtime.model.threshold,
        "source_origin": "SIMULATED",
        "production_approved": False,
    }



@app.post(
    "/research/demo/envelopes",
    dependencies=[Depends(authorize_ingest)],
)
def generate_demo_envelopes():
    """Generate one bounded signed simulation batch per runtime."""

    with _DEMO_LOCK:
        if app.state.demo_generated:
            raise HTTPException(
                status_code=409,
                detail="Demo batch already generated",
            )

        runtime = app.state.runtime
        device = runtime.device

        observed = datetime.now(UTC) - timedelta(seconds=45)

        packets = []

        for index in range(10):
            observed += timedelta(
                seconds=5 if index < 5 else 1
            )

            envelope = device.simulator.sign_telemetry(
                packet_id=f"{device.device_id}-HTTP-{index}",
                observed_at=observed,
                measurements=[
                    {
                        "sensor_instance_id": "rain-1",
                        "sensor_type": "RAINGAUGE",
                        "value": 1.5,
                        "unit": "mm",
                    }
                ],
                device_health={
                    "battery_voltage": 4.1,
                    "restart_count": 0,
                    "sensor_read_error": False,
                },
            ).envelope

            envelope["gateway"] = {
                "received_at": datetime.now(UTC).isoformat(),
                "rssi_dbm": -70,
                "snr_db": 9,
                "retry_count": 0,
                "gateway_id": "SIM-GATEWAY",
            }

            raw = json.dumps(envelope)

            packets.append({
                "scenario": "NORMAL" if index < 5 else "BURST",
                "raw_envelope": raw,
            })

        packets.append({
            "scenario": "DUPLICATE",
            "raw_envelope": raw,
        })

        modified = json.loads(raw)
        modified["signed_fields"]["sequence_no"] += 1

        packets.append({
            "scenario": "MODIFIED_SIGNATURE",
            "raw_envelope": json.dumps(modified),
        })

        app.state.demo_generated = True

        return {
            "source_origin": "SIMULATED",
            "packets": packets,
        }



@app.get(
    "/api/v1/bootstrap/evidence/{page}",
    dependencies=[Depends(authorize_monitoring)],
)
def research_evidence_page(
    page: str,
    response: Response,
    window_hours: int = 168,
    source: str = "SIMULATED",
    zone: str | None = None,
):
    response.headers["Cache-Control"] = "no-store"

    if page not in {
        "security",
        "c4",
        "security-alerts",
        "rejections",
    }:
        raise HTTPException(
            status_code=404,
            detail="Only C4 research evidence is available",
        )

    if source != "SIMULATED":
        raise HTTPException(
            status_code=403,
            detail="Select SIMULATED data origin",
        )

    try:
        with session_factory() as session:
            result = get_dashboard_page(
                session,
                page=page,
                window_hours=window_hours,
                source=source,
                zone=zone,
            )
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="Invalid research evidence filters",
        ) from None

    result["research_schema"] = "c4_research_local"
    result["production_approved"] = False

    return result


def main() -> None:
    uvicorn.run(
        app,
        host="127.0.0.1",
        port=8012,
    )


if __name__ == "__main__":
    main()
