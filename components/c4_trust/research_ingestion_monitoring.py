"""Read-only C4 research ingestion monitoring snapshot."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.ingest_admission import (
    SlidingWindowIngestLimiter,
)
from components.c4_trust.packet_envelope import (
    MAX_ENVELOPE_BYTES,
)
from components.c4_trust.postgres_inbox_retention import (
    PostgresInboxRetentionPlanner,
)
from components.c4_trust.postgres_ingest_capacity import (
    PostgresInboxCapacityGuard,
)
from shared.enums import SourceOrigin


def build_research_ingestion_snapshot(
    session: Session,
    *,
    rate_limiter: SlidingWindowIngestLimiter,
    capacity_guard: PostgresInboxCapacityGuard,
    retention_planner: PostgresInboxRetentionPlanner,
    as_of: datetime,
) -> dict:
    """Return operational metrics for authorized research monitoring.

    Capacity is global to the current inbox.
    Retention review covers simulated observations only.
    """

    if as_of.utcoffset() is None:
        raise ValueError("Timezone-aware monitoring time required")

    counts = session.execute(
        text("""
            SELECT
                COUNT(*) AS stored_records,

                COUNT(*) FILTER (
                    WHERE status IN (
                        'PENDING', 'PROCESSING'
                    )
                ) AS active_records,

                COALESCE(
                    SUM(octet_length(raw_envelope)),
                    0
                ) AS raw_bytes

            FROM c4_ingest_inbox
        """)
    ).mappings().one()

    rate = rate_limiter.policy
    capacity = capacity_guard.policy

    retention = retention_planner.plan(
        session,
        source_origin=SourceOrigin.SIMULATED,
        as_of=as_of,
    )

    return {
        "snapshot_at": as_of.isoformat(),
        "scope": "GLOBAL_INBOX_CURRENT",
        "authentication_mode": "RESEARCH_BEARER_TOKEN",
        "max_envelope_bytes": MAX_ENVELOPE_BYTES,

        "rate_limit": {
            "window_seconds": rate.window_seconds,
            "per_binding_limit": rate.per_device_limit,
            "global_limit": rate.global_limit,
            "scope": "PROCESS_LOCAL",
        },

        "capacity": {
            "stored_records": counts["stored_records"],
            "active_records": counts["active_records"],
            "raw_bytes": counts["raw_bytes"],

            "max_stored_total":
                capacity.max_stored_total,

            "max_active_total":
                capacity.max_active_total,

            "max_active_per_binding":
                capacity.max_active_per_binding,
        },

        "retention": {
            "source_origin": "SIMULATED",

            "minimum_age_days":
                retention_planner.policy.minimum_age_days,

            "review_candidate_count":
                retention["review_candidate_count"],

            "review_candidate_bytes":
                retention["review_candidate_bytes"],

            "cutoff": retention["cutoff"],
            "review_only": True,
            "deletion_enabled": False,
        },

        "blocked_before_staging_count": None,
        "production_approved": False,
    }
