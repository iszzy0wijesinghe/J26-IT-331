"""Automatic development candidate retraining for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting import (
    landslide_independent_evaluator as landslide_evaluator,
)
from components.c3_forecasting import (
    landslide_ml_training as landslide_training,
)
from components.c3_forecasting import (
    operational_independent_evaluator as environmental_evaluator,
)
from components.c3_forecasting import (
    operational_ml_training as environmental_training,
)
from components.c3_forecasting.operational_ml_adapter import (
    OperationalMLInputs,
    build_operational_ml_inputs,
    find_sensor_row,
    find_zone_row,
    group_key,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
    write_json,
)

ORCHESTRATOR_VERSION = "adaptive-retraining-orchestrator-1.0.0"

DEFAULT_POLICY_PATH = Path(__file__).with_name("adaptive_retraining_policy.json")

DEFAULT_HISTORY_PATH = Path("data/processed/c3/adaptive_retraining.sqlite3")

ENVIRONMENTAL = "ENVIRONMENTAL"

LANDSLIDE = "LANDSLIDE"

SUPPORTED_KINDS = {
    ENVIRONMENTAL,
    LANDSLIDE,
}

SUPPORTED_SOURCES = {
    "PHYSICAL_DEMO",
    "SIMULATED",
    "SYNTHETIC",
}

DEVELOPMENT_PARTITIONS = (
    "TRAINING",
    "VALIDATION",
)


class AdaptiveRetrainingPolicy(BaseModel):
    """Central configuration for development retraining."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = "adaptive-retraining-policy-1.0.0"

    environmental_training_enabled: bool = True

    landslide_training_enabled: bool = True

    minimum_new_development_examples: int = Field(
        default=20,
        strict=True,
        ge=1,
    )

    minimum_seconds_between_attempts: int = Field(
        default=86400,
        strict=True,
        ge=0,
    )

    allow_configuration_only_retraining: bool = False

    evaluate_fresh_holdout: bool = True


@dataclass(frozen=True, slots=True)
class PreparedEvidence:
    """Verified information needed for a retraining decision."""

    kind: str

    source_origin: str

    dataset_sha256: str

    split_sha256: str

    configuration_sha256: str

    development_fingerprint: str

    development_hashes: tuple[str, ...]

    eligible_group_count: int

    development_provenance: tuple[str, ...]

    holdout_start: str | None

    holdout_end: str | None

    holdout_provenance: tuple[str, ...]

    environmental_inputs: OperationalMLInputs | None = None

    @property
    def stream(self) -> str:
        """Keep different model families and sources separated."""

        return f"{self.kind}:{self.source_origin}"


def read_json(path: str | Path) -> dict:
    """Read a JSON object."""

    document = json.loads(
        Path(path).read_text(
            encoding="utf-8-sig",
        )
    )

    if not isinstance(document, dict):
        raise ValueError("Expected a JSON object")

    return document


def load_adaptive_retraining_policy(
    path: str | Path = DEFAULT_POLICY_PATH,
) -> AdaptiveRetrainingPolicy:
    """Load the central retraining policy."""

    return AdaptiveRetrainingPolicy.model_validate(read_json(path))


def timestamp(value: str) -> datetime:
    """Normalize a timezone-aware timestamp."""

    result = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if result.tzinfo is None or result.utcoffset() is None:
        raise ValueError("Retraining timestamps must be timezone-aware")

    return result.astimezone(UTC)


def verify_checksum(
    document: dict,
    field: str,
) -> str:
    """Verify the canonical checksum of an input document."""

    payload = dict(document)

    expected = payload.pop(field, None)

    actual = canonical_sha256(payload)

    if actual != expected:
        raise ValueError(f"Invalid document checksum: {field}")

    return actual


def verify_source(
    source_origin: str,
) -> None:
    """Prevent external research data entering operational training."""

    if source_origin not in SUPPORTED_SOURCES:
        raise ValueError("Unsupported adaptive retraining source")


def provenance_tokens(
    kind: str,
    row: dict,
) -> set[str]:
    """Create source-scoped evidence identities without label values."""

    tokens = set()

    if kind == ENVIRONMENTAL:
        fields = (
            "actual_observation_id",
            "actual_event_id",
        )

        for field in fields:
            value = row.get(field)

            if value:
                tokens.add(
                    canonical_sha256(
                        {
                            "field": field,
                            "identity": value,
                        }
                    )
                )

    else:
        fields = (
            "outcome_record_ids",
            "incident_ids",
        )

        for field in fields:
            for value in row.get(field, []):
                tokens.add(
                    canonical_sha256(
                        {
                            "field": field,
                            "identity": value,
                        }
                    )
                )

    return tokens


def normalize_model_value(
    value,
) -> float | None:
    """Represent missing model inputs consistently in JSON."""

    number = float(value)

    if math.isnan(number):
        return None

    if not math.isfinite(number):
        raise ValueError("Non-finite model input encountered")

    return number


def collect_environmental_evidence(
    *,
    dataset: dict,
    split: dict,
    config,
) -> tuple:
    """Collect model-ready environmental development evidence."""

    inputs = build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    examples = {row["example_id"]: row for row in dataset["examples"]}

    snapshots = {row["snapshot_sha256"]: row for row in dataset["feature_snapshots"]}

    development = []

    development_provenance = set()

    holdout = []

    eligible_group_count = 0

    prepared_keys = set()

    for group in inputs.groups:
        if not environmental_training.validate_group(
            group,
            config,
        ):
            eligible_group_count += 1

        identity = {
            "source_origin": group.source_origin,
            "zone_id": group.group.zone_id,
            "sensor_instance_id": group.group.sensor_instance_id,
            "family": group.group.family,
            "canonical_unit": group.group.canonical_unit,
            "horizon_seconds": group.group.horizon_seconds,
            "calibration_version": group.calibration_version,
            "configuration_hashes": group.configuration_hashes,
            "feature_references": [
                reference.model_dump(mode="json") for reference in group.feature_references
            ],
        }

        prepared_keys.add(
            (
                group.source_origin,
                group.group.zone_id,
                group.group.sensor_instance_id,
                group.group.horizon_seconds,
            )
        )

        for partition in (
            group.training,
            group.validation,
        ):
            for index, example_id in enumerate(partition.row_ids):
                row = examples[example_id]

                snapshot = snapshots[row["feature_snapshot_sha256"]]

                sensor_row = find_sensor_row(
                    snapshot,
                    row,
                )

                includes_zone_features = any(
                    reference.scope == "ZONE" for reference in group.feature_references
                )

                zone_row = find_zone_row(snapshot, row) if includes_zone_features else None

                payload = {
                    "group": identity,
                    "forecast_origin": timestamp(row["forecast_origin"]).isoformat(),
                    "target_at": timestamp(row["target_at"]).isoformat(),
                    "actual_available_at": timestamp(row["actual_available_at"]).isoformat(),
                    "actual_observation_id": row["actual_observation_id"],
                    "actual_event_id": row["actual_event_id"],
                    "history_start": snapshot["history_start"],
                    "sensor_feature_evidence": sensor_row,
                    "zone_feature_evidence": zone_row,
                    "features": [normalize_model_value(value) for value in partition.X[index]],
                    "target": float(partition.y[index]),
                    "baseline": float(partition.persistence_predictions[index]),
                }

                development.append(
                    (
                        partition.partition,
                        canonical_sha256(payload),
                    )
                )

                development_provenance.update(
                    provenance_tokens(
                        ENVIRONMENTAL,
                        row,
                    )
                )

    for assignment in split["assignments"]:
        if assignment["partition"] != "TEST":
            continue

        if group_key(assignment) not in prepared_keys:
            continue

        row = examples[assignment["example_id"]]

        snapshot = snapshots[row["feature_snapshot_sha256"]]

        holdout.append(
            (
                snapshot["history_start"],
                row["target_at"],
                provenance_tokens(
                    ENVIRONMENTAL,
                    row,
                ),
            )
        )

    return (
        development,
        development_provenance,
        holdout,
        eligible_group_count,
        inputs,
    )


def collect_landslide_evidence(
    *,
    dataset: dict,
    split: dict,
) -> tuple:
    """Collect verified landslide model-development evidence."""

    landslide_training.verify_training_documents(
        dataset=dataset,
        split_report=split,
    )

    examples = {row["example_id"]: row for row in dataset["examples"]}

    development = []

    development_provenance = set()

    holdout = []

    eligible_groups = [group for group in split["groups"] if group["candidate_split_eligible"]]

    for group in eligible_groups:
        for partition in DEVELOPMENT_PARTITIONS:
            example_ids = group["partitions"][partition]["example_ids"]

            for example_id in example_ids:
                row = examples[example_id]

                payload = {
                    "group_contract": row["group_contract"],
                    "history_start": timestamp(row["history_start"]).isoformat(),
                    "forecast_origin": timestamp(row["forecast_origin"]).isoformat(),
                    "target_at": timestamp(row["target_at"]).isoformat(),
                    "label_available_at": timestamp(row["label_available_at"]).isoformat(),
                    "features": row["features"],
                    "candidate_label": row["candidate_label"],
                    "label_status": row["label_status"],
                    "outcome_record_ids": sorted(row["outcome_record_ids"]),
                    "outcome_record_sha256_values": sorted(row["outcome_record_sha256_values"]),
                    "incident_ids": sorted(row["incident_ids"]),
                }

                development.append(
                    (
                        partition,
                        canonical_sha256(payload),
                    )
                )

                development_provenance.update(
                    provenance_tokens(
                        LANDSLIDE,
                        row,
                    )
                )

        test_ids = group["partitions"]["TEST"]["example_ids"]

        for example_id in test_ids:
            row = examples[example_id]

            holdout.append(
                (
                    row["history_start"],
                    row["target_at"],
                    provenance_tokens(
                        LANDSLIDE,
                        row,
                    ),
                )
            )

    return (
        development,
        development_provenance,
        holdout,
        len(eligible_groups),
        None,
    )


def prepare_evidence(
    *,
    kind: str,
    dataset: dict,
    split: dict,
    ml_config,
) -> PreparedEvidence:
    """Build a semantic fingerprint from verified development inputs."""

    if kind not in SUPPORTED_KINDS:
        raise ValueError("Unsupported retraining pipeline")

    source = dataset["source_origin"]

    verify_source(source)

    if split["source_origin"] != source:
        raise ValueError("Dataset and split source mismatch")

    if kind == ENVIRONMENTAL:
        result = collect_environmental_evidence(
            dataset=dataset,
            split=split,
            config=ml_config,
        )

        split_sha256 = split["split_sha256"]

        split_policy = split["configuration"]

        training_version = environmental_training.TRAINING_VERSION

    else:
        result = collect_landslide_evidence(
            dataset=dataset,
            split=split,
        )

        split_sha256 = split["split_report_sha256"]

        split_policy = split["split_policy"]

        training_version = landslide_training.TRAINING_VERSION

    (
        development,
        development_provenance,
        holdout,
        eligible_group_count,
        inputs,
    ) = result

    configuration_sha256 = canonical_sha256(
        {
            "orchestrator_version": ORCHESTRATOR_VERSION,
            "training_version": training_version,
            "ml_configuration": json.loads(ml_config.model_dump_json()),
            "split_policy": split_policy,
        }
    )

    # Partition assignments matter for model training.
    # The new-evidence count, however, must not treat moving
    # an unchanged example between partitions as new data.

    development_hashes = tuple(sorted({evidence_hash for _, evidence_hash in development}))

    fingerprint = canonical_sha256(
        {
            "kind": kind,
            "source_origin": source,
            "configuration_sha256": configuration_sha256,
            "development_assignments": sorted(development),
        }
    )

    holdout_start = None

    holdout_end = None

    holdout_provenance = set()

    if holdout:
        holdout_start = min(timestamp(row[0]) for row in holdout).isoformat()

        holdout_end = max(timestamp(row[1]) for row in holdout).isoformat()

        for _, _, tokens in holdout:
            holdout_provenance.update(tokens)

    return PreparedEvidence(
        kind=kind,
        source_origin=source,
        dataset_sha256=dataset["dataset_sha256"],
        split_sha256=split_sha256,
        configuration_sha256=configuration_sha256,
        development_fingerprint=fingerprint,
        development_hashes=development_hashes,
        eligible_group_count=eligible_group_count,
        development_provenance=tuple(sorted(development_provenance)),
        holdout_start=holdout_start,
        holdout_end=holdout_end,
        holdout_provenance=tuple(sorted(holdout_provenance)),
        environmental_inputs=inputs,
    )


def read_monitoring_signal(
    *,
    kind: str,
    source_origin: str,
    report: dict | None,
    as_of: datetime,
) -> dict:
    """Check an optional monitoring report without changing its data."""

    if report is None:
        return {
            "monitor_available": False,
            "monitor_sha256": None,
            "performance_review_requested": False,
        }

    if kind == ENVIRONMENTAL:
        expected_version = "operational-performance-monitor-1.0.0"

        checksum_field = "performance_monitor_sha256"

        review_field = "drift_review_required"

    else:
        expected_version = "landslide-performance-monitor-1.0.0"

        checksum_field = "performance_report_sha256"

        review_field = "retraining_review_requested"

    checksum = verify_checksum(
        report,
        checksum_field,
    )

    if report["monitor_version"] != expected_version:
        raise ValueError("Unsupported performance monitoring version")

    if report["source_origin"] != source_origin:
        raise ValueError("Performance monitoring source mismatch")

    if timestamp(report["monitored_as_of"]) > as_of:
        raise ValueError("Future monitoring evidence is not permitted")

    if type(report[review_field]) is not bool:
        raise ValueError("Invalid performance monitoring review signal")

    return {
        "monitor_available": True,
        "monitor_sha256": checksum,
        "performance_review_requested": report[review_field],
    }


def open_history(
    path: str | Path,
) -> sqlite3.Connection:
    """Open the persistent local retraining history."""

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    connection = sqlite3.connect(
        path,
        timeout=30,
    )

    connection.row_factory = sqlite3.Row

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS retraining_attempts (
            stream TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            configuration_sha256 TEXT NOT NULL,
            development_hashes TEXT NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL,
            holdout_start TEXT,
            holdout_end TEXT,
            holdout_provenance TEXT,
            result_json TEXT,
            PRIMARY KEY (stream, fingerprint)
        )
        """
    )

    connection.commit()

    return connection


def claim_attempt(
    *,
    history_path: str | Path,
    evidence: PreparedEvidence,
    policy: AdaptiveRetrainingPolicy,
    now: datetime,
    execute: bool,
) -> tuple[str, int]:
    """Atomically decide whether a development attempt can begin."""

    if evidence.eligible_group_count == 0:
        return "NO_ELIGIBLE_TRAINING_GROUPS", 0

    if not evidence.development_hashes:
        return "NO_DEVELOPMENT_EVIDENCE", 0

    enabled = (
        policy.environmental_training_enabled
        if evidence.kind == ENVIRONMENTAL
        else policy.landslide_training_enabled
    )

    if not enabled:
        return "TRAINING_DISABLED_BY_POLICY", 0

    history_path = Path(history_path)

    if not execute and not history_path.exists():
        return (
            "READY_FOR_INITIAL_DEVELOPMENT_TRAINING",
            len(evidence.development_hashes),
        )

    with closing(open_history(history_path)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")

            attempts = connection.execute(
                """
                SELECT *
                FROM retraining_attempts
                WHERE stream = ?
                ORDER BY started_at DESC
                """,
                (evidence.stream,),
            ).fetchall()

            if any(row["status"] == "RUNNING" for row in attempts):
                return "TRAINING_ATTEMPT_IN_PROGRESS", 0

            previous_hashes = set()

            for row in attempts:
                previous_hashes.update(json.loads(row["development_hashes"]))

            new_example_count = len(set(evidence.development_hashes).difference(previous_hashes))

            if any(row["fingerprint"] == evidence.development_fingerprint for row in attempts):
                return (
                    "DEVELOPMENT_EVIDENCE_ALREADY_ATTEMPTED",
                    new_example_count,
                )

            if attempts:
                latest = attempts[0]

                elapsed = (now - timestamp(latest["started_at"])).total_seconds()

                if elapsed < policy.minimum_seconds_between_attempts:
                    return (
                        "RETRAINING_COOLDOWN_ACTIVE",
                        new_example_count,
                    )

                configuration_changed = (
                    latest["configuration_sha256"] != evidence.configuration_sha256
                )

                configuration_override = (
                    configuration_changed and policy.allow_configuration_only_retraining
                )

                if (
                    new_example_count < policy.minimum_new_development_examples
                    and not configuration_override
                ):
                    return (
                        "INSUFFICIENT_NEW_DEVELOPMENT_EVIDENCE",
                        new_example_count,
                    )

            if not execute:
                return (
                    "READY_FOR_ADAPTIVE_RETRAINING"
                    if attempts
                    else "READY_FOR_INITIAL_DEVELOPMENT_TRAINING",
                    new_example_count,
                )

            connection.execute(
                """
                INSERT INTO retraining_attempts (
                    stream,
                    fingerprint,
                    configuration_sha256,
                    development_hashes,
                    started_at,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence.stream,
                    evidence.development_fingerprint,
                    evidence.configuration_sha256,
                    json.dumps(evidence.development_hashes),
                    now.isoformat(),
                    "RUNNING",
                ),
            )

            return (
                "TRAINING_ATTEMPT_CLAIMED",
                new_example_count,
            )


def reserve_holdout(
    *,
    history_path: str | Path,
    evidence: PreparedEvidence,
) -> str:
    """Reserve unused test evidence before exposing evaluation results."""

    if (
        evidence.holdout_start is None
        or evidence.holdout_end is None
        or not evidence.holdout_provenance
    ):
        return "NO_HOLDOUT_EVIDENCE"

    if timestamp(evidence.holdout_start) >= timestamp(evidence.holdout_end):
        raise ValueError("Invalid holdout time window")

    current_provenance = set(evidence.holdout_provenance)

    if current_provenance.intersection(evidence.development_provenance):
        return "HOLDOUT_OVERLAPS_DEVELOPMENT_EVIDENCE"

    with closing(open_history(history_path)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")

            current = connection.execute(
                """
                SELECT *
                FROM retraining_attempts
                WHERE stream = ?
                  AND fingerprint = ?
                """,
                (
                    evidence.stream,
                    evidence.development_fingerprint,
                ),
            ).fetchone()

            if current is None or current["status"] != "RUNNING":
                raise ValueError("An active training attempt is required")

            if current["holdout_end"] is not None:
                return "HOLDOUT_ALREADY_RESERVED"

            older_reservations = connection.execute(
                """
                SELECT holdout_end, holdout_provenance
                FROM retraining_attempts
                WHERE stream = ?
                  AND holdout_end IS NOT NULL
                """,
                (evidence.stream,),
            ).fetchall()

            for row in older_reservations:
                if timestamp(evidence.holdout_start) < timestamp(row["holdout_end"]):
                    return "HOLDOUT_TIME_WINDOW_NOT_FRESH"

                used_provenance = set(json.loads(row["holdout_provenance"]))

                if current_provenance.intersection(used_provenance):
                    return "HOLDOUT_OUTCOME_EVIDENCE_REUSED"

            connection.execute(
                """
                UPDATE retraining_attempts
                SET holdout_start = ?,
                    holdout_end = ?,
                    holdout_provenance = ?
                WHERE stream = ?
                  AND fingerprint = ?
                """,
                (
                    evidence.holdout_start,
                    evidence.holdout_end,
                    json.dumps(evidence.holdout_provenance),
                    evidence.stream,
                    evidence.development_fingerprint,
                ),
            )

    return "FRESH_HOLDOUT_RESERVED"


def finish_attempt(
    *,
    history_path: str | Path,
    evidence: PreparedEvidence,
    report: dict,
) -> None:
    """Complete an attempt while preserving its original identity."""

    with closing(open_history(history_path)) as connection:
        with connection:
            cursor = connection.execute(
                """
                UPDATE retraining_attempts
                SET completed_at = ?,
                    status = ?,
                    result_json = ?
                WHERE stream = ?
                  AND fingerprint = ?
                  AND status = 'RUNNING'
                """,
                (
                    datetime.now(UTC).isoformat(),
                    report["status"],
                    json.dumps(
                        report,
                        allow_nan=False,
                    ),
                    evidence.stream,
                    evidence.development_fingerprint,
                ),
            )

            if cursor.rowcount != 1:
                raise ValueError("Active retraining attempt not found")


def run_adaptive_retraining(
    *,
    kind: str,
    dataset: dict,
    split: dict,
    source_origin: str,
    policy: AdaptiveRetrainingPolicy,
    history_path: str | Path,
    output_root: str | Path,
    performance_report: dict | None = None,
    execute_development: bool = False,
    confirm_holdout_history_reviewed: bool = False,
    ml_config=None,
    evaluation_config=None,
) -> dict:
    """Plan or execute a persistent development retraining attempt."""

    now = datetime.now(UTC)

    verify_source(source_origin)

    if dataset["source_origin"] != source_origin:
        raise ValueError("Requested source does not match dataset source")

    if kind == ENVIRONMENTAL:
        cutoff = dataset["configuration"]["label_cutoff"]

        if ml_config is None:
            ml_config = environmental_training.load_environmental_ml_config()

    elif kind == LANDSLIDE:
        cutoff = dataset["dataset_as_of"]

        if ml_config is None:
            ml_config = landslide_training.load_landslide_ml_config()

    else:
        raise ValueError("Unsupported retraining pipeline")

    if timestamp(cutoff) > now:
        raise ValueError("Future-dated training evidence is not permitted")

    monitoring = read_monitoring_signal(
        kind=kind,
        source_origin=source_origin,
        report=performance_report,
        as_of=now,
    )

    evidence = prepare_evidence(
        kind=kind,
        dataset=dataset,
        split=split,
        ml_config=ml_config,
    )

    decision, new_count = claim_attempt(
        history_path=history_path,
        evidence=evidence,
        policy=policy,
        now=now,
        execute=execute_development,
    )

    report = {
        "orchestrator_version": ORCHESTRATOR_VERSION,
        "created_at": now.isoformat(),
        "kind": kind,
        "source_origin": evidence.source_origin,
        "status": decision,
        "policy": policy.model_dump(mode="json"),
        "dataset_sha256": evidence.dataset_sha256,
        "split_sha256": evidence.split_sha256,
        "configuration_sha256": (evidence.configuration_sha256),
        "development_fingerprint": (evidence.development_fingerprint),
        "development_example_count": len(evidence.development_hashes),
        "new_development_example_count": new_count,
        "eligible_training_group_count": (evidence.eligible_group_count),
        **monitoring,
        "development_execution_requested": (execute_development),
        "training_attempt_claimed": (decision == "TRAINING_ATTEMPT_CLAIMED"),
        "training_report_path": None,
        "training_report_sha256": None,
        "selected_candidate_count": 0,
        "holdout_start": evidence.holdout_start,
        "holdout_end": evidence.holdout_end,
        "holdout_reservation_status": ("NOT_ATTEMPTED"),
        "evaluation_report_path": None,
        "evaluation_report_sha256": None,
        "evaluation_policy_passed_count": 0,
        "models_trained": False,
        "independent_evaluation_attempted": False,
        "independent_test_scores_used_for_retraining_decision": False,
        "holdout_history_review_acknowledged": (confirm_holdout_history_reviewed),
        "historical_holdout_usage_independently_verified": False,
        "retraining_error": None,
        "development_training_only": True,
        "champion_model_replaced": False,
        "operational_models_registered": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    if decision != "TRAINING_ATTEMPT_CLAIMED":
        report["retraining_report_sha256"] = canonical_sha256(report)

        return report

    try:
        output_root = Path(output_root)

        if kind == ENVIRONMENTAL:
            if evidence.environmental_inputs is None:
                raise ValueError("Environmental training inputs missing")

            training_report = environmental_training.run_operational_training(
                inputs=evidence.environmental_inputs,
                config=ml_config,
                output_root=output_root,
                acknowledge_development_training=True,
            )

            training_path = output_root / training_report["run_id"] / "training_report.json"

        else:
            training_report, training_path = landslide_training.run_landslide_training(
                dataset=dataset,
                split_report=split,
                config=ml_config,
                output_root=output_root,
                acknowledge_development_training=True,
                confirmed_dataset_sha256=(evidence.dataset_sha256),
            )

        stored_training_report = read_json(training_path)

        verify_checksum(
            stored_training_report,
            "training_report_sha256",
        )

        if stored_training_report != training_report:
            raise ValueError("Saved training report mismatch")

        report["training_report_path"] = str(training_path)

        report["training_report_sha256"] = training_report["training_report_sha256"]

        report["models_trained"] = training_report["models_trained"]

        report["selected_candidate_count"] = training_report["selected_candidate_count"]

        if not training_report["selected_candidate_count"]:
            report["status"] = "NO_VALIDATION_SELECTED_CANDIDATES"

        elif not policy.evaluate_fresh_holdout:
            report["status"] = "CANDIDATES_AWAITING_EVALUATION"

        elif not confirm_holdout_history_reviewed:
            report["status"] = "CANDIDATES_AWAITING_HOLDOUT_HISTORY_REVIEW"

        else:
            reservation = reserve_holdout(
                history_path=history_path,
                evidence=evidence,
            )

            report["holdout_reservation_status"] = reservation

            if reservation != "FRESH_HOLDOUT_RESERVED":
                report["status"] = "CANDIDATES_AWAITING_FRESH_HOLDOUT"

            else:
                evaluation_path = training_path.parent / "independent_evaluation.json"

                report["independent_evaluation_attempted"] = True

                if kind == ENVIRONMENTAL:
                    evaluation = environmental_evaluator.run_independent_evaluation(
                        dataset=dataset,
                        split=split,
                        training_report_path=training_path,
                        trust_local_candidates=True,
                    )

                    write_json(
                        evaluation_path,
                        evaluation,
                    )

                    passed_count = evaluation["test_policy_passed_count"]

                else:
                    if evaluation_config is None:
                        evaluation_config = landslide_evaluator.load_landslide_evaluation_config()

                    evaluation = landslide_evaluator.run_landslide_independent_evaluation(
                        dataset=dataset,
                        split_report=split,
                        training_report_path=training_path,
                        config=evaluation_config,
                        output_path=evaluation_path,
                        trust_local_models=True,
                    )

                    passed_count = evaluation["evaluation_policy_passed_count"]

                stored_evaluation = read_json(evaluation_path)

                verify_checksum(
                    stored_evaluation,
                    "evaluation_report_sha256",
                )

                if stored_evaluation != evaluation:
                    raise ValueError("Saved evaluation report mismatch")

                report["evaluation_report_path"] = str(evaluation_path)

                report["evaluation_report_sha256"] = evaluation["evaluation_report_sha256"]

                report["evaluation_policy_passed_count"] = passed_count

                report["status"] = (
                    "EVALUATED_DEVELOPMENT_CANDIDATES_AVAILABLE"
                    if passed_count
                    else "CANDIDATES_DID_NOT_PASS_EVALUATION"
                )

    except Exception as error:
        # Preserve failed attempts to avoid endless automatic retrying.
        # No model is registered or promoted after an execution failure.

        report["status"] = "RETRAINING_EXECUTION_FAILED"

        report["retraining_error"] = {
            "type": type(error).__name__,
            "message": str(error),
        }

    report["retraining_report_sha256"] = canonical_sha256(report)

    finish_attempt(
        history_path=history_path,
        evidence=evidence,
        report=report,
    )

    return report


def main() -> None:
    """Command-line entry point for C3 development retraining."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 adaptive development retraining"))

    parser.add_argument(
        "--kind",
        choices=sorted(SUPPORTED_KINDS),
        required=True,
    )

    parser.add_argument(
        "--source-origin",
        required=True,
    )

    parser.add_argument(
        "--dataset",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--split",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--performance-report",
        type=Path,
    )

    parser.add_argument(
        "--policy",
        type=Path,
        default=DEFAULT_POLICY_PATH,
    )

    parser.add_argument(
        "--history",
        type=Path,
        default=DEFAULT_HISTORY_PATH,
    )

    parser.add_argument(
        "--output-root",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--execute-development",
        action="store_true",
    )

    parser.add_argument(
        "--confirm-holdout-history-reviewed",
        action="store_true",
    )

    args = parser.parse_args()

    if args.output.exists():
        raise FileExistsError("Retraining report already exists")

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    performance = (
        read_json(args.performance_report) if args.performance_report is not None else None
    )

    report = run_adaptive_retraining(
        kind=args.kind,
        dataset=read_json(args.dataset),
        split=read_json(args.split),
        source_origin=args.source_origin,
        policy=load_adaptive_retraining_policy(args.policy),
        history_path=args.history,
        output_root=args.output_root,
        performance_report=performance,
        execute_development=args.execute_development,
        confirm_holdout_history_reviewed=(args.confirm_holdout_history_reviewed),
    )

    write_json(
        args.output,
        report,
    )

    print(
        json.dumps(
            report,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Adaptive retraining report:",
        args.output,
    )

    if report["status"] == "RETRAINING_EXECUTION_FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
