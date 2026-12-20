"""Read-only PostgreSQL monitoring for C4 security and operations."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from shared.enums import SourceOrigin


class PostgresC4Monitoring:
    """Build a consistent monitoring snapshot in one SQL statement."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def summary(
        self,
        *,
        source_origin: SourceOrigin,
        window_start: datetime,
        window_end: datetime,
        zone_id: str | None = None,
    ) -> dict[str, Any]:

        if not isinstance(source_origin, SourceOrigin):
            raise ValueError("Explicit source origin is required")

        if (
            window_start.utcoffset() is None
            or window_end.utcoffset() is None
            or window_start >= window_end
        ):
            raise ValueError("Invalid monitoring time window")

        if zone_id is not None and not zone_id.strip():
            raise ValueError("Invalid zone filter")

        row = self._session.execute(
            text("""
                WITH events AS (
                    SELECT
                        event_id,
                        CAST(payload AS JSONB) AS p
                    FROM component_evidence_events
                    WHERE component = 'C4'
                      AND event_type = 'ASSESSMENT'
                      AND source_origin = :source_origin
                      AND occurred_at >= :window_start
                      AND occurred_at < :window_end
                      AND (
                          CAST(:zone_id AS TEXT) IS NULL
                          OR zone_id = :zone_id
                      )
                ),
                security AS (
                    SELECT
                        COUNT(*) AS total_events,
                        COUNT(*) FILTER (
                            WHERE p->>'routing_outcome' = 'ACCEPT'
                        ) AS accepted_events,
                        COUNT(*) FILTER (
                            WHERE p->>'routing_outcome' = 'QUARANTINE'
                        ) AS quarantined_events,
                        COUNT(*) FILTER (
                            WHERE p->>'routing_outcome' = 'REJECT'
                        ) AS rejected_events,
                        COUNT(*) FILTER (
                            WHERE p->>'is_idempotent_duplicate' = 'true'
                        ) AS duplicate_events,
                        COUNT(*) FILTER (
                            WHERE p->>'security_event_category'
                                = 'PRE_ASSESSMENT_REJECTION'
                        ) AS pre_assessment_rejections
                    FROM events
                ),
                rejection_reasons AS (
                    SELECT
                        reason,
                        COUNT(DISTINCT event_id) AS event_count
                    FROM events
                    CROSS JOIN LATERAL jsonb_array_elements_text(
                        CASE
                            WHEN jsonb_typeof(p->'reason_codes') = 'array'
                            THEN p->'reason_codes'
                            ELSE CAST('[]' AS JSONB)
                        END
                    ) AS reasons(reason)
                    WHERE p->>'routing_outcome' = 'REJECT'
                    GROUP BY reason
                ),
                inbox AS (
                    SELECT
                        COUNT(*) AS received_count,
                        COUNT(*) FILTER (
                            WHERE status = 'PENDING'
                        ) AS pending,
                        COUNT(*) FILTER (
                            WHERE status = 'PROCESSING'
                        ) AS processing,
                        COUNT(*) FILTER (
                            WHERE status = 'ACCEPTED'
                        ) AS accepted,
                        COUNT(*) FILTER (
                            WHERE status = 'QUARANTINED'
                        ) AS quarantined,
                        COUNT(*) FILTER (
                            WHERE status = 'REJECTED'
                        ) AS rejected,
                        COUNT(*) FILTER (
                            WHERE status = 'FAILED'
                        ) AS failed,
                        COUNT(*) FILTER (
                            WHERE status = 'PENDING'
                              AND attempts > 0
                        ) AS retry_pending,
                        COUNT(*) FILTER (
                            WHERE status = 'FAILED'
                              AND error_code = 'MALFORMED_ENVELOPE'
                        ) AS malformed_failed,
                        COUNT(*) FILTER (
                            WHERE status = 'FAILED'
                              AND error_code IS DISTINCT FROM
                                  'MALFORMED_ENVELOPE'
                        ) AS operational_failed,
                        COUNT(*) FILTER (
                            WHERE status = 'FAILED'
                              AND error_code = 'INBOX_RETRY_EXHAUSTED'
                        ) AS retry_exhausted,
                        COALESCE(
                            SUM(GREATEST(attempts - 1, 0)),
                            0
                        ) AS additional_attempts
                    FROM c4_ingest_inbox
                    WHERE source_origin = :source_origin
                      AND received_at >= :window_start
                      AND received_at < :window_end
                      AND (
                          CAST(:zone_id AS TEXT) IS NULL
                          OR expected_zone = :zone_id
                      )
                ),
                handover AS (
                    SELECT
                        COUNT(*) AS accepted_observations,
                        COUNT(r.observation_id) AS c1_acknowledged,
                        COUNT(*) FILTER (
                            WHERE r.observation_id IS NULL
                        ) AS c1_pending
                    FROM c4_accepted_telemetry AS a
                    LEFT JOIN c4_c1_delivery_receipts AS r
                        ON r.observation_id = a.observation_id
                    WHERE a.c4_outcome = 'ACCEPT'
                      AND a.source_origin = :source_origin
                      AND a.received_at >= :window_start
                      AND a.received_at < :window_end
                      AND (
                          CAST(:zone_id AS TEXT) IS NULL
                          OR a.zone_id = :zone_id
                      )
                ),
                devices AS (
                    SELECT
                        COUNT(*) AS registered_devices,
                        COUNT(*) FILTER (
                            WHERE enabled
                        ) AS enabled_devices,
                        COUNT(*) FILTER (
                            WHERE NOT enabled
                        ) AS disabled_devices
                    FROM c4_devices
                    WHERE (
                        CAST(:zone_id AS TEXT) IS NULL
                        OR zone_id = :zone_id
                    )
                ),
                certificates AS (
                    SELECT
                        COUNT(*) AS registered_certificates,
                        COUNT(*) FILTER (
                            WHERE c.status = 'ACTIVE'
                        ) AS active_certificates,
                        COUNT(*) FILTER (
                            WHERE c.status = 'REVOKED'
                        ) AS revoked_certificates,
                        COUNT(*) FILTER (
                            WHERE c.status = 'SUPERSEDED'
                        ) AS superseded_certificates,
                        COUNT(*) FILTER (
                            WHERE c.status = 'ACTIVE'
                              AND c.not_before <= now()
                              AND c.not_after > now()
                        ) AS active_time_valid_certificates
                    FROM c4_device_certificates AS c
                    JOIN c4_devices AS d
                        ON d.device_id = c.device_id
                    WHERE (
                        CAST(:zone_id AS TEXT) IS NULL
                        OR d.zone_id = :zone_id
                    )
                )
                SELECT
                    row_to_json(security) AS security,
                    row_to_json(inbox) AS inbox,
                    row_to_json(handover) AS handover,
                    row_to_json(devices) AS devices,
                    row_to_json(certificates) AS certificates,
                    (
                        SELECT COALESCE(
                            jsonb_object_agg(reason, event_count),
                            CAST('{}' AS JSONB)
                        )
                        FROM rejection_reasons
                    ) AS rejection_reasons,
                    now() AS registry_snapshot_at
                FROM security
                CROSS JOIN inbox
                CROSS JOIN handover
                CROSS JOIN devices
                CROSS JOIN certificates
            """),
            {
                "source_origin": source_origin.value,
                "window_start": window_start,
                "window_end": window_end,
                "zone_id": zone_id,
            },
        ).mappings().one()

        security = dict(row["security"])
        total = security["total_events"]

        security["acceptance_percentage"] = (
            round(100.0 * security["accepted_events"] / total, 2)
            if total
            else None
        )

        return {
            "source_origin": source_origin.value,
            "zone_id": zone_id,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "security": security,
            "rejection_reasons": dict(row["rejection_reasons"]),
            "inbox": dict(row["inbox"]),
            "handover": dict(row["handover"]),
            "registry": {
                "snapshot_at": row["registry_snapshot_at"].isoformat(),
                "scope": "CURRENT_REGISTRY_NOT_SOURCE_FILTERED",
                **row["devices"],
                **row["certificates"],
            },
        }
