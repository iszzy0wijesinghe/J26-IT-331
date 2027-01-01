"""Read-only development dashboard API for GeoNex C3."""

import logging
from collections.abc import Callable
from datetime import date

from fastapi import (
    APIRouter,
    FastAPI,
    HTTPException,
    Query,
    Response,
)

from components.c3_forecasting.api.dashboard_readiness_service import (
    get_dashboard_readiness,
)
from components.c3_forecasting.api.dashboard_research_predictions_service import (
    get_dashboard_research_predictions,
)
from components.c3_forecasting.api.dashboard_research_service import (
    get_dashboard_research,
)
from components.c3_forecasting.api.dashboard_scheduler_service import (
    get_scheduler_overview,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
    get_dashboard_overview,
)
from components.c3_forecasting.api.dashboard_timeline_service import (
    get_dashboard_timeline,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/c3/dashboard",
    tags=[
        "C3 Forecasting Dashboard",
    ],
)


def read_dashboard_resource(
    reader: Callable[[], dict],
    response: Response,
) -> dict:
    """Execute a read-only dashboard operation."""

    response.headers["Cache-Control"] = "no-store"

    try:
        return reader()

    except DashboardIntegrityError as error:
        logger.exception("C3 dashboard evidence verification failed.")

        raise HTTPException(
            status_code=503,
            detail={
                "code": ("C3_PUBLICATION_UNAVAILABLE"),
                "message": ("The requested C3 evidence could not be verified."),
            },
            headers={
                "Cache-Control": "no-store",
            },
        ) from error

    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
    ) as error:
        logger.exception("C3 dashboard resource is unavailable.")

        raise HTTPException(
            status_code=503,
            detail={
                "code": ("C3_DASHBOARD_UNAVAILABLE"),
                "message": ("The requested C3 dashboard resource is temporarily unavailable."),
            },
            headers={
                "Cache-Control": "no-store",
            },
        ) from error


@router.get("/overview")
def dashboard_overview(
    response: Response,
) -> dict:
    """Return the verified forecasting overview."""

    return read_dashboard_resource(
        get_dashboard_overview,
        response,
    )


@router.get("/scheduler")
def dashboard_scheduler(
    response: Response,
) -> dict:
    """Return the verified scheduler monitoring report."""

    return read_dashboard_resource(
        get_scheduler_overview,
        response,
    )


@router.get("/timeline")
def dashboard_timeline(
    response: Response,
) -> dict:
    """Return current development forecast points."""

    return read_dashboard_resource(
        get_dashboard_timeline,
        response,
    )


@router.get("/readiness")
def dashboard_readiness(
    response: Response,
) -> dict:
    """Return verified sensor readiness and feature availability."""

    return read_dashboard_resource(
        get_dashboard_readiness,
        response,
    )


app = FastAPI(
    title=("GeoNex C3 Development Dashboard API"),
    description=(
        "Read-only development access to "
        "verified forecasting, timeline, readiness "
        "and scheduler evidence."
    ),
    version="1.3.1",
)


@router.get("/research")
def dashboard_research(
    response: Response,
):
    """Return archived C3 research dashboard evidence."""

    return read_dashboard_resource(
        reader=get_dashboard_research,
        response=response,
    )


@router.get("/research/predictions")
def dashboard_research_predictions(
    response: Response,
    sensor_instance_id: str = Query(
        min_length=1,
        max_length=128,
    ),
    horizon_seconds: int = Query(
        gt=0,
    ),
    run_id: str | None = Query(
        default=None,
        max_length=128,
    ),
    start_date: date | None = None,
    end_date: date | None = None,
    limit: int = Query(
        default=300,
        ge=1,
        le=500,
    ),
    offset: int = Query(
        default=0,
        ge=0,
    ),
):

    if start_date is not None and end_date is not None and start_date > end_date:
        raise HTTPException(
            status_code=422,
            detail="Invalid prediction date range",
        )

    return read_dashboard_resource(
        reader=lambda: get_dashboard_research_predictions(
            sensor_instance_id=sensor_instance_id,
            horizon_seconds=horizon_seconds,
            run_id=run_id,
            start_date=start_date,
            end_date=end_date,
            limit=limit,
            offset=offset,
        ),
        response=response,
    )


app.include_router(router)
