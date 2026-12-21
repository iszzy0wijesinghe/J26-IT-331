"""Read-only retention review for simulated C4 inbox records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.orm import Session

from shared.enums import SourceOrigin


@dataclass(frozen=True)
class InboxRetentionPolicy:
    minimum_age_days: int = 30
    max_candidates: int = 1000

    def __post_init__(self) -> None:
        if (
            type(self.minimum_age_days) is not int
            or not 1 <= self.minimum_age_days <= 3650
        ):
            raise ValueError("Invalid retention age")

        if (
            type(self.max_candidates) is not int
            or not 1 <= self.max_candidates <= 1000
        ):
            raise ValueError("Invalid candidate limit")


class PostgresInboxRetentionPlanner:
    """Identify review candidates without modifying stored evidence."""

    def __init__(
        self,
        policy: InboxRetentionPolicy | None = None,
    ) -> None:
        self.policy = policy or InboxRetentionPolicy()

    def plan(
        self,
        session: Session,
        *,
        source_origin: SourceOrigin,
        as_of: datetime,
    ) -> dict:

        if source_origin is not SourceOrigin.SIMULATED:
            raise ValueError(
                "Only simulated retention review is enabled"
            )

        if as_of.utcoffset() is None:
            raise ValueError(
                "Timezone-aware review time required"
            )

        cutoff = as_of - timedelta(
            days=self.policy.minimum_age_days
        )

        rows = session.execute(
            text("""
                WITH scoped AS (
                    SELECT
                        staging_id,
                        status,
                        processed_at,
                        assessment_id,
                        octet_length(raw_envelope) AS raw_bytes,
                        CASE
                            WHEN status IN (
                                'REJECTED',
                                'QUARANTINED',
                                'FAILED'
                            )
                            AND processed_at <= :cutoff
                            THEN TRUE
                            ELSE FALSE
                        END AS review_candidate
                    FROM c4_ingest_inbox
                    WHERE source_origin = :source_origin
                ),
                summary AS (
                    SELECT
                        COUNT(*) AS total_records,

                        COALESCE(
                            SUM(raw_bytes), 0
                        ) AS total_raw_bytes,

                        COUNT(*) FILTER (
                            WHERE review_candidate
                        ) AS review_count,

                        COALESCE(
                            SUM(raw_bytes) FILTER (
                                WHERE review_candidate
                            ), 0
                        ) AS review_bytes,

                        COUNT(*) FILTER (
                            WHERE status = 'ACCEPTED'
                        ) AS accepted_retained,

                        COUNT(*) FILTER (
                            WHERE status IN (
                                'PENDING', 'PROCESSING'
                            )
                        ) AS active_retained

                    FROM scoped
                ),
                candidates AS (
                    SELECT *
                    FROM scoped
                    WHERE review_candidate
                    ORDER BY processed_at, staging_id
                    LIMIT :max_candidates
                )
                SELECT
                    summary.*,
                    candidates.staging_id,
                    candidates.status,
                    candidates.processed_at,
                    candidates.assessment_id,
                    candidates.raw_bytes
                FROM summary
                LEFT JOIN candidates ON TRUE
                ORDER BY
                    candidates.processed_at,
                    candidates.staging_id
            """),
            {
                "source_origin": source_origin.value,
                "cutoff": cutoff,
                "max_candidates": self.policy.max_candidates,
            },
        ).mappings().all()

        summary = rows[0]

        candidates = [
            {
                "staging_id": row["staging_id"],
                "status": row["status"],
                "processed_at": row["processed_at"].isoformat(),
                "assessment_id": row["assessment_id"],
                "raw_bytes": row["raw_bytes"],
            }
            for row in rows
            if row["staging_id"] is not None
        ]

        return {
            "source_origin": source_origin.value,
            "cutoff": cutoff.isoformat(),
            "total_records": summary["total_records"],
            "total_raw_bytes": summary["total_raw_bytes"],
            "review_candidate_count": summary["review_count"],
            "review_candidate_bytes": summary["review_bytes"],
            "accepted_retained": summary["accepted_retained"],
            "active_retained": summary["active_retained"],
            "review_candidates": candidates,
            "review_only": True,
            "deletion_performed": False,
            "production_approved": False,
        }
