"""Read-only PostgreSQL monitoring for C4 security and operations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from math import ceil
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

        start_utc = window_start.astimezone(UTC)
        end_utc = window_end.astimezone(UTC)

        window_seconds = (
            end_utc - start_utc
        ).total_seconds()

        if window_seconds <= 0:
            raise ValueError("Invalid monitoring time window")

        if window_seconds <= 24 * 3600:
            bucket_seconds = 3600

        elif window_seconds <= 168 * 3600:
            bucket_seconds = 6 * 3600

        elif window_seconds <= 720 * 3600:
            bucket_seconds = 24 * 3600

        elif window_seconds <= 2160 * 3600:
            bucket_seconds = 72 * 3600

        else:
            bucket_seconds = (
                ceil(window_seconds / (30 * 3600))
                * 3600
            )

        bucket_count = ceil(
            window_seconds / bucket_seconds
        )

        row = self._session.execute(
            text("""
                WITH events AS (
                    SELECT
                        event_id,
                        occurred_at,
                        device_id,
                        packet_id,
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
                activity_counts AS (
                    SELECT
                        CAST(
                            FLOOR(
                                EXTRACT(
                                    EPOCH FROM (
                                        occurred_at
                                        - CAST(
                                            :window_start
                                            AS TIMESTAMPTZ
                                        )
                                    )
                                )
                                / CAST(:bucket_seconds AS NUMERIC)
                            )
                            AS INTEGER
                        ) AS bucket_index,

                        COUNT(*) AS total_events,

                        COUNT(*) FILTER (
                            WHERE p->>'routing_outcome' = 'ACCEPT'
                        ) AS accepted_events,

                        COUNT(*) FILTER (
                            WHERE p->>'routing_outcome' = 'QUARANTINE'
                        ) AS quarantined_events,

                        COUNT(*) FILTER (
                            WHERE p->>'routing_outcome' = 'REJECT'
                        ) AS rejected_events

                    FROM events

                    GROUP BY 1
                ),

                check_names AS (
                    SELECT *
                    FROM (
                        VALUES
                            ('IDENTITY', 1),
                            ('AUTHENTICATION', 2),
                            ('INTEGRITY', 3),
                            ('FRESHNESS', 4),
                            ('REPLAY', 5)
                    ) AS names(
                        check_name,
                        display_order
                    )
                ),

                recorded_checks AS (
                    SELECT
                        e.event_id,

                        check_item->>'name' AS check_name,

                        COUNT(*) AS entries,

                        MAX(
                            check_item->>'status'
                        ) AS check_status

                    FROM events AS e

                    CROSS JOIN LATERAL jsonb_array_elements(
                        CASE

                            WHEN jsonb_typeof(
                                e.p->'security_checks'
                            ) = 'array'

                            THEN e.p->'security_checks'

                            ELSE CAST('[]' AS JSONB)

                        END
                    ) AS checks(check_item)

                    WHERE jsonb_typeof(check_item)
                        = 'object'

                      AND check_item->>'name' IN (
                        SELECT check_name
                        FROM check_names
                      )

                    GROUP BY
                        e.event_id,
                        check_item->>'name'
                ),

                security_check_counts AS (
                    SELECT
                        n.check_name,
                        n.display_order,

                        COUNT(r.event_id)
                            AS recorded_events,

                        COUNT(*) FILTER (
                            WHERE r.entries = 1
                              AND r.check_status = 'PASS'
                        ) AS passed_events,

                        COUNT(*) FILTER (
                            WHERE r.entries = 1
                              AND r.check_status = 'FAIL'
                        ) AS failed_events,

                        COUNT(*) FILTER (
                            WHERE r.entries = 1
                              AND r.check_status = 'SKIPPED'
                        ) AS skipped_events,

                        COUNT(*) FILTER (
                            WHERE r.entries IS NOT NULL
                              AND (
                                  r.entries <> 1
                                  OR r.check_status IS NULL
                                  OR r.check_status NOT IN (
                                      'PASS',
                                      'FAIL',
                                      'SKIPPED'
                                  )
                              )
                        ) AS invalid_events

                    FROM check_names AS n

                    LEFT JOIN recorded_checks AS r
                        ON r.check_name = n.check_name

                    GROUP BY
                        n.check_name,
                        n.display_order
                ),

                ml_evidence AS (
                    SELECT
                        events.*,

                        CASE
                            WHEN jsonb_typeof(
                                p->'behavioural_score'
                            ) = 'number'
                            THEN CAST(
                                p->>'behavioural_score'
                                AS NUMERIC
                            )
                        END AS audit_score,

                        CASE
                            WHEN jsonb_typeof(
                                p->'model_version'
                            ) = 'string'
                            THEN NULLIF(
                                p->>'model_version', ''
                            )
                        END AS model_version

                    FROM events
                ),

                ml_classified AS (
                    SELECT
                        ml_evidence.*,

                        CASE
                            WHEN p->'mandatory_security_pass'
                                = CAST('false' AS JSONB)
                            THEN 'MANDATORY_FAILURE'

                            WHEN p->'is_idempotent_duplicate'
                                = CAST('true' AS JSONB)
                            THEN 'DUPLICATE'

                            WHEN p->'mandatory_security_pass'
                                IS DISTINCT FROM
                                CAST('true' AS JSONB)
                            OR p->'is_idempotent_duplicate'
                                IS DISTINCT FROM
                                CAST('false' AS JSONB)
                            THEN 'UNSCORED'

                            WHEN
                                p->>'security_event_category'
                                    = 'MODEL_UNAVAILABLE_QUARANTINE'
                                OR p->'reason_codes' @>
                                    CAST(
                                        '["MODEL_UNAVAILABLE"]'
                                        AS JSONB
                                    )
                            THEN 'MODEL_UNAVAILABLE'

                            WHEN audit_score BETWEEN 0 AND 1
                            THEN 'SCORED'

                            ELSE 'UNSCORED'

                        END AS ml_category

                    FROM ml_evidence
                ),

                ml_matched AS (
                    SELECT
                        m.*,

                        d.threshold AS matched_threshold,

                        CASE
                            WHEN d.threshold IS NOT NULL
                            THEN d.score >= d.threshold
                        END AS threshold_reached

                    FROM ml_classified AS m

                    LEFT JOIN c4_behavioral_decisions AS d
                        ON m.ml_category = 'SCORED'
                       AND d.device_id = m.device_id
                       AND d.packet_id = m.packet_id
                       AND d.payload_sha256 =
                            m.p->>'payload_sha256'
                       AND d.model_version = m.model_version
                       AND d.model_unavailable IS FALSE
                       AND d.score BETWEEN 0 AND 1
                       AND d.threshold BETWEEN 0 AND 1
                       AND to_jsonb(d.score) =
                            m.p->'behavioural_score'
                ),

                ml_summary AS (
                    SELECT

                        COUNT(*) AS total_events,

                        COUNT(*) FILTER (
                            WHERE ml_category = 'SCORED'
                        ) AS scored_events,

                        COUNT(*) FILTER (
                            WHERE ml_category = 'DUPLICATE'
                        ) AS duplicate_events,

                        COUNT(*) FILTER (
                            WHERE ml_category =
                                'MANDATORY_FAILURE'
                        ) AS mandatory_failure_events,

                        COUNT(*) FILTER (
                            WHERE ml_category =
                                'MODEL_UNAVAILABLE'
                        ) AS model_unavailable_events,

                        COUNT(*) FILTER (
                            WHERE ml_category = 'UNSCORED'
                        ) AS unscored_events,

                        COUNT(*) FILTER (
                            WHERE ml_category = 'SCORED'
                              AND matched_threshold IS NOT NULL
                        ) AS threshold_known_events,

                        COUNT(*) FILTER (
                            WHERE ml_category = 'SCORED'
                              AND matched_threshold IS NULL
                        ) AS threshold_unknown_events,

                        COUNT(*) FILTER (
                            WHERE threshold_reached IS FALSE
                        ) AS below_threshold_events,

                        COUNT(*) FILTER (
                            WHERE threshold_reached IS TRUE
                        ) AS at_or_above_threshold_events

                    FROM ml_matched
                ),

                ml_score_counts AS (
                    SELECT

                        LEAST(
                            9,
                            CAST(
                                FLOOR(audit_score * 10)
                                AS INTEGER
                            )
                        ) AS bucket_index,

                        COUNT(*) AS event_count

                    FROM ml_matched

                    WHERE ml_category = 'SCORED'

                    GROUP BY 1
                ),

                ml_model_groups AS (
                    SELECT
                        model_version,
                        matched_threshold AS threshold,

                        COUNT(*) AS scored_events,

                        COUNT(*) FILTER (
                            WHERE threshold_reached IS FALSE
                        ) AS below_threshold_events,

                        COUNT(*) FILTER (
                            WHERE threshold_reached IS TRUE
                        ) AS at_or_above_threshold_events

                    FROM ml_matched

                    WHERE ml_category = 'SCORED'

                    GROUP BY
                        model_version,
                        matched_threshold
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
                        ) AS c1_pending,
                        COUNT(d.observation_id) FILTER (
                            WHERE r.observation_id IS NULL
                              AND d.status = 'DEFERRED'
                        ) AS c1_deferred,
                        COUNT(d.observation_id) FILTER (
                            WHERE r.observation_id IS NULL
                              AND d.status = 'DEAD_LETTER'
                        ) AS c1_dead_lettered
                    FROM c4_accepted_telemetry AS a
                    LEFT JOIN c4_c1_delivery_receipts AS r
                        ON r.observation_id = a.observation_id
                    LEFT JOIN c4_c1_delivery_deferrals AS d
                        ON d.observation_id = a.observation_id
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

                    row_to_json(ml_summary) AS ml_summary,

                    (
                        SELECT COALESCE(
                            jsonb_agg(
                                row_to_json(
                                    security_check_counts
                                )
                                ORDER BY display_order
                            ),
                            CAST('[]' AS JSONB)
                        )
                        FROM security_check_counts
                    ) AS security_check_counts,

                    (
                        SELECT COALESCE(
                            jsonb_agg(
                                row_to_json(ml_score_counts)
                                ORDER BY bucket_index
                            ),
                            CAST('[]' AS JSONB)
                        )
                        FROM ml_score_counts
                    ) AS ml_score_counts,

                    (
                        SELECT COUNT(*)
                        FROM ml_model_groups
                    ) AS ml_model_group_count,

                    (
                        SELECT COALESCE(
                            jsonb_agg(
                                row_to_json(visible_groups)
                                ORDER BY
                                    scored_events DESC,
                                    model_version,
                                    threshold
                            ),
                            CAST('[]' AS JSONB)
                        )
                        FROM (
                            SELECT *
                            FROM ml_model_groups
                            ORDER BY
                                scored_events DESC,
                                model_version,
                                threshold
                            LIMIT 20
                        ) AS visible_groups
                    ) AS ml_model_groups,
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
                    (
                        SELECT COALESCE(
                            jsonb_agg(
                                row_to_json(activity_counts)
                                ORDER BY bucket_index
                            ),
                            CAST('[]' AS JSONB)
                        )
                        FROM activity_counts
                    ) AS activity_counts,

                    now() AS registry_snapshot_at
                FROM security
                CROSS JOIN inbox
                CROSS JOIN handover
                CROSS JOIN devices
                CROSS JOIN certificates
                CROSS JOIN ml_summary
            """),
            {
                "source_origin": source_origin.value,
                "window_start": window_start,
                "window_end": window_end,
                "zone_id": zone_id,
                "bucket_seconds": bucket_seconds,
            },
        ).mappings().one()

        security = dict(row["security"])
        total = security["total_events"]

        security["acceptance_percentage"] = (
            round(100.0 * security["accepted_events"] / total, 2)
            if total
            else None
        )

        grouped = {
            item["bucket_index"]: item
            for item in row["activity_counts"]
        }

        buckets = []

        for index in range(bucket_count):
            bucket_start = (
                start_utc
                + timedelta(
                    seconds=index * bucket_seconds
                )
            )

            bucket_end = bucket_start + min(
                timedelta(seconds=bucket_seconds),
                end_utc - bucket_start,
            )

            counts = grouped.get(index, {})

            total_events = counts.get(
                "total_events", 0
            )

            accepted = counts.get(
                "accepted_events", 0
            )

            quarantined = counts.get(
                "quarantined_events", 0
            )

            rejected = counts.get(
                "rejected_events", 0
            )

            buckets.append({
                "bucket_start": bucket_start.isoformat(),
                "bucket_end": bucket_end.isoformat(),
                "total_events": total_events,
                "accepted_events": accepted,
                "quarantined_events": quarantined,
                "rejected_events": rejected,
                "other_events": (
                    total_events
                    - accepted
                    - quarantined
                    - rejected
                ),
            })

        checks = []

        for item in row["security_check_counts"]:

            passed = item["passed_events"]

            failed = item["failed_events"]

            evaluated = passed + failed

            checks.append({
                "name": item["check_name"],
                "total_events": total,
                "recorded_events": item["recorded_events"],
                "passed_events": passed,
                "failed_events": failed,
                "skipped_events": item["skipped_events"],
                "invalid_events": item["invalid_events"],
                "not_recorded_events": (
                    total - item["recorded_events"]
                ),
                "evaluated_events": evaluated,
                "evaluated_pass_percentage": (
                    round(100.0 * passed / evaluated, 2)
                    if evaluated
                    else None
                ),
            })

        ml = dict(row["ml_summary"])

        score_counts = {
            item["bucket_index"]: item["event_count"]
            for item in row["ml_score_counts"]
        }

        ml["scope"] = "FILTERED_ASSESSMENT_EVENTS"

        ml["score_distribution"] = [
            {
                "lower_bound": index / 10,
                "upper_bound": (index + 1) / 10,
                "upper_inclusive": index == 9,
                "event_count": score_counts.get(index, 0),
            }
            for index in range(10)
        ]

        ml["model_group_count"] = row[
            "ml_model_group_count"
        ]

        ml["model_groups"] = row["ml_model_groups"]

        ml["model_groups_truncated"] = (
            ml["model_group_count"]
            > len(ml["model_groups"])
        )

        return {
            "source_origin": source_origin.value,
            "zone_id": zone_id,
            "window_start": window_start.isoformat(),
            "window_end": window_end.isoformat(),
            "security": security,
            "security_checks": {
                "scope": "FILTERED_ASSESSMENT_EVENTS",
                "checks": checks,
            },
            "behavioral_ml": ml,
            "activity_timeline": {
                "bucket_seconds": bucket_seconds,
                "buckets": buckets,
            },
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
