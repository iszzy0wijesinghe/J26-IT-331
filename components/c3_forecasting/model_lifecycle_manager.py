"""Persistent development-model lifecycle management for GeoNex C3."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.landslide_independent_evaluator import (
    checked_artifact_path,
    validate_model_group_id,
)
from components.c3_forecasting.landslide_live_inference import (
    verify_evaluation_report,
)
from components.c3_forecasting.operational_forecast_ledger import (
    review_reconciliation,
)
from components.c3_forecasting.operational_ml_inference import (
    verify_registered_candidate,
)
from components.c3_forecasting.operational_model_registration import (
    register_operational_candidates,
)
from components.c3_forecasting.operational_model_registry import (
    discover_manifests,
)

LIFECYCLE_VERSION = "model-lifecycle-manager-1.0.0"

DEFAULT_POLICY_PATH = Path(__file__).with_name("model_lifecycle_policy.json")

DEFAULT_STATE_PATH = Path("model_storage/c3/lifecycle/model_lifecycle.sqlite3")

DEFAULT_REGISTRY_DIRECTORY = Path("model_storage/c3/operational")

ModelKind = Literal["ENVIRONMENTAL", "LANDSLIDE"]


class ModelLifecyclePolicy(BaseModel):
    """Configurable development-model replacement policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = Field(min_length=1)

    allow_initial_development_activation: bool = True

    automatic_development_replacement: bool = True

    minimum_paired_environmental_examples: int = Field(
        default=30,
        ge=2,
        strict=True,
    )

    minimum_paired_landslide_examples: int = Field(
        default=100,
        ge=2,
        strict=True,
    )

    minimum_landslide_positive_examples: int = Field(
        default=10,
        ge=1,
        strict=True,
    )

    minimum_landslide_negative_examples: int = Field(
        default=10,
        ge=1,
        strict=True,
    )

    minimum_improvement_percent: float = Field(
        default=5.0,
        gt=0,
        le=100,
        allow_inf_nan=False,
    )


def load_model_lifecycle_policy(
    path: str | Path = DEFAULT_POLICY_PATH,
) -> ModelLifecyclePolicy:
    """Load the configurable lifecycle policy."""

    return ModelLifecyclePolicy.model_validate(load_json(path))


def load_json(path: str | Path) -> dict:
    """Load a JSON document."""

    document = json.loads(
        Path(path).read_text(
            encoding="utf-8-sig",
        )
    )

    if not isinstance(document, dict):
        raise ValueError("Expected a JSON object")

    return document


def canonical_sha256(document: dict) -> str:
    """Calculate a deterministic document identity."""

    encoded = json.dumps(
        document,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(encoded).hexdigest()


def verify_checksum(
    document: dict,
    checksum_field: str,
) -> None:
    """Verify a sealed document."""

    payload = dict(document)

    expected = payload.pop(
        checksum_field,
        None,
    )

    if expected is None or expected != canonical_sha256(payload):
        raise ValueError(f"Invalid checksum: {checksum_field}")


def parse_time(value: str | datetime) -> datetime:
    """Normalize a timezone-aware timestamp."""

    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return value.astimezone(UTC)


def finite_number(value) -> float:
    """Accept finite numeric evidence only."""

    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Invalid numeric evidence")

    return float(value)


def verify_adaptive_report(
    report: dict,
    as_of: datetime,
) -> None:
    """Verify adaptive retraining report identity."""

    verify_checksum(
        report,
        "retraining_report_sha256",
    )

    if report["orchestrator_version"] != "adaptive-retraining-orchestrator-1.0.0":
        raise ValueError("Unsupported adaptive retraining report")

    if report["kind"] not in (
        "ENVIRONMENTAL",
        "LANDSLIDE",
    ):
        raise ValueError("Unknown model kind")

    if parse_time(report["created_at"]) > as_of:
        raise ValueError("Adaptive report is future-dated")

    for field in (
        "production_approval",
        "automatic_warning_authorized",
        "forecasting_authorized",
        "champion_model_replaced",
    ):
        if report.get(field) is not False:
            raise ValueError(f"Unexpected authorization: {field}")


def create_candidate(
    *,
    kind: ModelKind,
    source_origin: str,
    zone_id: str,
    sensor_instance_id: str | None,
    horizon_seconds: int,
    contract: dict,
    identity: dict,
    evaluated_at: str | datetime,
    references: dict,
) -> dict:
    """Create an immutable lifecycle candidate identity."""

    if (
        isinstance(horizon_seconds, bool)
        or not isinstance(horizon_seconds, int)
        or horizon_seconds <= 0
    ):
        raise ValueError("Invalid candidate horizon")

    slot = {
        "kind": kind,
        "source_origin": source_origin,
        "zone_id": zone_id,
        "sensor_instance_id": sensor_instance_id,
        "horizon_seconds": horizon_seconds,
    }

    candidate = {
        "slot": slot,
        "slot_id": canonical_sha256(slot),
        "contract_sha256": canonical_sha256(contract),
        "identity": identity,
        "evaluated_at": parse_time(evaluated_at).isoformat(),
        "references": references,
    }

    candidate["candidate_id"] = canonical_sha256(
        {
            "slot": slot,
            "identity": identity,
            "contract_sha256": candidate["contract_sha256"],
        }
    )

    return candidate


def discover_environmental_candidates(
    *,
    registry_directory: str | Path,
    source_origin: str,
    as_of: datetime,
) -> tuple[list[dict], list[dict]]:
    """Discover and independently verify registered models."""

    root = Path(registry_directory).resolve()

    discovered, rejected = discover_manifests(root)

    candidates = []

    for directory, manifest in discovered:
        if manifest.source_origin.value != source_origin:
            continue

        try:
            receipt, _, verification = verify_registered_candidate(
                directory=directory,
                root=root,
                manifest=manifest,
            )

            if verification.get("evaluation_policy_passed") is not True:
                raise ValueError("Independent evaluation failed")

            if (
                parse_time(manifest.evaluation_completed_at) > as_of
                or parse_time(receipt["registered_at"]) > as_of
            ):
                raise ValueError("Future-dated candidate")

            contract = {
                "family": manifest.target_family,
                "canonical_unit": (manifest.target_canonical_unit),
                "calibration_version": (manifest.target_calibration_version),
                "registry_sha256": (manifest.registry_sha256),
                "readiness_policy_sha256": (manifest.readiness_policy_sha256),
                "feature_config_sha256": (manifest.feature_config_sha256),
                "cross_sensor_config_sha256": (manifest.cross_sensor_config_sha256),
                "feature_references": [
                    reference.model_dump(mode="json") for reference in manifest.feature_references
                ],
            }

            identity = {
                "model_id": manifest.model_id,
                "model_artifact_sha256": (manifest.model_artifact_sha256),
                "model_contract_sha256": (receipt["model_contract_sha256"]),
                "registration_receipt_sha256": (receipt["registration_receipt_sha256"]),
            }

            candidates.append(
                create_candidate(
                    kind="ENVIRONMENTAL",
                    source_origin=source_origin,
                    zone_id=manifest.zone_id,
                    sensor_instance_id=(manifest.target_sensor_instance_id),
                    horizon_seconds=(manifest.horizon_seconds),
                    contract=contract,
                    identity=identity,
                    evaluated_at=(manifest.evaluation_completed_at),
                    references={
                        "registry_directory": str(root),
                        "candidate_directory": str(directory),
                        "model_name": receipt["model_name"],
                        "training_dataset_sha256": (manifest.training_dataset_sha256),
                    },
                )
            )

        except (
            ValueError,
            KeyError,
            TypeError,
            OSError,
        ) as error:
            rejected.append(
                {
                    "model_id": manifest.model_id,
                    "reason": str(error),
                }
            )

    return candidates, rejected


def collect_landslide_candidates(
    *,
    references: dict,
    source_origin: str,
    as_of: datetime,
) -> list[dict]:
    """Verify evaluated landslide artifacts without loading models."""

    dataset = load_json(references["dataset_path"])

    split = load_json(references["split_path"])

    training = load_json(references["training_report_path"])

    evaluation = load_json(references["evaluation_report_path"])

    verify_evaluation_report(
        evaluation_report=evaluation,
        training_report=training,
        split_report=split,
        dataset=dataset,
    )

    if evaluation["source_origin"] != source_origin:
        raise ValueError("Landslide candidate source mismatch")

    evaluated_at = parse_time(evaluation["created_at"])

    if evaluated_at > as_of:
        raise ValueError("Future-dated landslide evaluation")

    run_directory = Path(references["training_report_path"]).resolve().parent

    artifacts = {item["group_id"]: item for item in training["artifacts"]}

    trained_groups = {group["group_id"]: group for group in training["groups"]}

    candidates = []

    for group in evaluation["groups"]:
        if (
            group["evaluation"]["evaluation_policy_passed"] is not True
            or group["calibration"]["fitted"] is not True
        ):
            continue

        group_id = group["group_id"]

        validate_model_group_id(group_id)

        artifact = artifacts[group_id]

        trained = trained_groups[group_id]

        expected_prefix = f"models/{group_id}"

        if (
            artifact["artifact_path"] != f"{expected_prefix}/model.joblib"
            or artifact["manifest_path"] != f"{expected_prefix}/manifest.json"
        ):
            raise ValueError("Invalid landslide artifact layout")

        model_path = checked_artifact_path(
            run_directory,
            artifact["artifact_path"],
        )

        manifest_path = checked_artifact_path(
            run_directory,
            artifact["manifest_path"],
        )

        manifest = load_json(manifest_path)

        verify_checksum(
            manifest,
            "manifest_sha256",
        )

        expected_manifest = {
            "manifest_version": ("landslide-candidate-manifest-1.0.0"),
            "model_purpose": ("LANDSLIDE_CLASSIFICATION"),
            "group_id": group_id,
            "group_contract": group["group_contract"],
            "model": group["model"],
            "feature_names": group["feature_names"],
            "class_labels": [0, 1],
            "artifact_filename": "model.joblib",
            "artifact_sha256": group["artifact_sha256"],
            "manifest_sha256": group["manifest_sha256"],
            "dataset_sha256": dataset["dataset_sha256"],
            "split_report_sha256": split["split_report_sha256"],
            "validation_result": trained["selected_candidate"],
            "ml_configuration": training["ml_configuration"],
            "independent_test_completed": False,
            "production_approval": False,
        }

        for field, expected in expected_manifest.items():
            if manifest.get(field) != expected:
                raise ValueError(f"Landslide manifest mismatch: {field}")

        with model_path.open("rb") as handle:
            digest = hashlib.file_digest(
                handle,
                "sha256",
            ).hexdigest()

        if digest != group["artifact_sha256"]:
            raise ValueError("Landslide model artifact changed")

        contract = group["group_contract"]

        if contract["source_origin"] != source_origin:
            raise ValueError("Landslide group source mismatch")

        identity = {
            "group_id": group_id,
            "model": group["model"],
            "artifact_sha256": group["artifact_sha256"],
            "manifest_sha256": group["manifest_sha256"],
            "calibration_sha256": group["calibration"]["calibration_sha256"],
            "group_evaluation_sha256": group["group_evaluation_sha256"],
        }

        candidates.append(
            create_candidate(
                kind="LANDSLIDE",
                source_origin=source_origin,
                zone_id=contract["zone_id"],
                sensor_instance_id=None,
                horizon_seconds=contract["horizon_seconds"],
                contract=contract,
                identity=identity,
                evaluated_at=evaluated_at,
                references={
                    **references,
                    "model_artifact_path": str(model_path),
                },
            )
        )

    return candidates


def prepare_adaptive_references(
    *,
    adaptive_report: dict,
    dataset_path: str | Path,
    split_path: str | Path,
) -> dict:
    """Bind an adaptive report to its original input documents."""

    dataset = load_json(dataset_path)

    split = load_json(split_path)

    training_path = Path(adaptive_report["training_report_path"]).resolve()

    evaluation_path = Path(adaptive_report["evaluation_report_path"]).resolve()

    training = load_json(training_path)

    evaluation = load_json(evaluation_path)

    verify_checksum(
        training,
        "training_report_sha256",
    )

    verify_checksum(
        evaluation,
        "evaluation_report_sha256",
    )

    split_checksum = split.get(
        "split_report_sha256",
        split.get("split_sha256"),
    )

    expected = (
        (
            dataset["dataset_sha256"],
            adaptive_report["dataset_sha256"],
        ),
        (
            split_checksum,
            adaptive_report["split_sha256"],
        ),
        (
            training["training_report_sha256"],
            adaptive_report["training_report_sha256"],
        ),
        (
            evaluation["evaluation_report_sha256"],
            adaptive_report["evaluation_report_sha256"],
        ),
    )

    if any(actual != required for actual, required in expected):
        raise ValueError("Adaptive report parent identity mismatch")

    for document in (
        dataset,
        training,
        evaluation,
    ):
        if document["source_origin"] != adaptive_report["source_origin"]:
            raise ValueError("Adaptive candidate source mismatch")

    return {
        "dataset_path": str(Path(dataset_path).resolve()),
        "split_path": str(Path(split_path).resolve()),
        "training_report_path": str(training_path),
        "evaluation_report_path": str(evaluation_path),
    }


def load_environmental_evidence(
    *,
    report_paths: list[str | Path],
    ledger_path: str | Path,
    source_origin: str,
    as_of: datetime,
) -> list[dict]:
    """Retrieve ledger-verified prospective reconciliation rows."""

    latest = {}

    for path in report_paths:
        report = load_json(path)

        if report["source_origin"] != source_origin:
            continue

        cutoff = parse_time(report["reconciled_as_of"])

        if cutoff > as_of:
            continue

        review = review_reconciliation(
            reconciliation_report=report,
            ledger_path=ledger_path,
        )

        for row in review["rows"]:
            prediction_id = row["prediction_id"]

            existing = latest.get(prediction_id)

            if existing is not None:
                old_cutoff, old_row = existing

                if cutoff < old_cutoff:
                    continue

                if cutoff == old_cutoff and old_row != row:
                    raise ValueError("Conflicting reconciliation revision")

            latest[prediction_id] = (
                cutoff,
                row,
            )

    evidence = []

    for _, row in latest.values():
        if not row["eligible_for_development_calibration"]:
            continue

        item = dict(row["reconciliation_row"])

        item["issued_at"] = row["issued_at"]

        evidence.append(item)

    return evidence


def load_landslide_evidence(
    *,
    ledger_path: str | Path,
    outcome_report_path: str | Path,
    source_origin: str,
    as_of: datetime,
) -> list[dict]:
    """Reconcile stored landslide predictions against actual outcomes."""

    from components.c3_forecasting.landslide_forecast_ledger import (
        load_ledger_forecasts,
    )
    from components.c3_forecasting.landslide_forecast_reconciliation import (
        build_landslide_reconciliation,
    )

    entries = load_ledger_forecasts(
        ledger_path=ledger_path,
        source_origin=source_origin,
    )

    report = build_landslide_reconciliation(
        ledger_entries=entries,
        outcome_report=load_json(outcome_report_path),
        source_origin=source_origin,
        as_of=as_of,
    )

    return [row for row in report["rows"] if row.get("candidate_scoring_eligible") is True]


def identity_matches(
    candidate: dict,
    row: dict,
) -> bool:
    """Require exact model and prediction identity."""

    slot = candidate["slot"]

    for field in (
        "source_origin",
        "zone_id",
        "horizon_seconds",
    ):
        if row.get(field) != slot[field]:
            return False

    if slot["kind"] == "ENVIRONMENTAL":
        if row.get("sensor_instance_id") != slot["sensor_instance_id"]:
            return False

    return all(row.get(field) == expected for field, expected in candidate["identity"].items())


def evidence_key(
    row: dict,
    *,
    kind: ModelKind,
) -> tuple:
    """Identify the exact shared prediction opportunity."""

    key = (
        parse_time(row["forecast_origin"]),
        parse_time(row["target_at"]),
        row["snapshot_sha256"],
    )

    if kind == "LANDSLIDE":
        return (
            *key,
            row["evaluation_timing_stratum"],
        )

    return key


def index_candidate_evidence(
    *,
    candidate: dict,
    rows: list[dict],
    start: datetime,
    as_of: datetime,
) -> dict:
    """Index eligible prospective evidence for one model."""

    indexed = {}

    kind = candidate["slot"]["kind"]

    for row in rows:
        if not identity_matches(
            candidate,
            row,
        ):
            continue

        origin = parse_time(row["forecast_origin"])

        target_at = parse_time(row["target_at"])

        if kind == "ENVIRONMENTAL":
            issued_at = parse_time(row["issued_at"])

            available_at = max(
                parse_time(row["actual_available_at"]),
                parse_time(row["actual_stored_at"]),
            )

        else:
            issued_at = parse_time(row["first_recorded_at"])

            available_at = parse_time(row["candidate_scoring_available_at"])

        if (
            origin < start
            or issued_at < origin
            or target_at <= issued_at
            or target_at > as_of
            or available_at <= issued_at
            or available_at > as_of
        ):
            continue

        duration = (target_at - origin).total_seconds()

        if duration != candidate["slot"]["horizon_seconds"]:
            continue

        key = evidence_key(
            row,
            kind=kind,
        )

        existing = indexed.get(key)

        if existing is not None and existing != row:
            raise ValueError("Conflicting candidate forecast evidence")

        indexed[key] = row

    return indexed


def compare_candidates(
    *,
    incumbent: dict,
    challenger: dict,
    rows: list[dict],
    start: datetime,
    as_of: datetime,
    policy: ModelLifecyclePolicy,
) -> dict:
    """Compare models using identical prospective outcomes."""

    if incumbent["slot_id"] != challenger["slot_id"]:
        raise ValueError("Candidates belong to different slots")

    if incumbent["contract_sha256"] != challenger["contract_sha256"]:
        return {
            "status": "INCOMPATIBLE_MODEL_CONTRACT",
            "replacement_recommended": False,
        }

    kind = incumbent["slot"]["kind"]

    current = index_candidate_evidence(
        candidate=incumbent,
        rows=rows,
        start=start,
        as_of=as_of,
    )

    new = index_candidate_evidence(
        candidate=challenger,
        rows=rows,
        start=start,
        as_of=as_of,
    )

    common = sorted(set(current).intersection(new))

    current_errors = []

    new_errors = []

    used_actuals = set()

    used_incidents = set()

    previous_window_end = None

    positives = 0

    negatives = 0

    for key in common:
        old_row = current[key]

        new_row = new[key]

        if kind == "ENVIRONMENTAL":
            actual_fields = (
                "actual_observation_id",
                "actual_event_id",
                "actual_value",
                "actual_available_at",
                "actual_stored_at",
            )

            if any(old_row.get(field) != new_row.get(field) for field in actual_fields):
                continue

            actual_id = old_row["actual_observation_id"]

            if not actual_id or actual_id in used_actuals:
                continue

            actual = finite_number(old_row["actual_value"])

            current_error = abs(finite_number(old_row["predicted_value"]) - actual)

            new_error = abs(finite_number(new_row["predicted_value"]) - actual)

            used_actuals.add(actual_id)

        else:
            actual_fields = (
                "candidate_actual_outcome",
                "outcome_catalog_id",
                "outcome_record_ids",
                "outcome_record_sha256_values",
                "incident_ids",
                "candidate_scoring_available_at",
            )

            if any(old_row.get(field) != new_row.get(field) for field in actual_fields):
                continue

            origin, target_at = key[:2]

            if previous_window_end is not None and origin < previous_window_end:
                continue

            actual = finite_number(old_row["candidate_actual_outcome"])

            if actual not in (0.0, 1.0):
                raise ValueError("Invalid landslide outcome")

            incidents = set(old_row["incident_ids"])

            if actual == 1.0:
                if not incidents or used_incidents.intersection(incidents):
                    continue

            old_score = finite_number(old_row["calibrated_development_score"])

            new_score = finite_number(new_row["calibrated_development_score"])

            if not (0 <= old_score <= 1 and 0 <= new_score <= 1):
                raise ValueError("Invalid landslide model score")

            current_error = (old_score - actual) ** 2

            new_error = (new_score - actual) ** 2

            previous_window_end = target_at

            used_incidents.update(incidents)

            if actual == 1.0:
                positives += 1
            else:
                negatives += 1

        current_errors.append(current_error)

        new_errors.append(new_error)

        # Determine the comparison cohort without
        # choosing observations according to errors.
        count = len(current_errors)

        if kind == "ENVIRONMENTAL":
            if count >= policy.minimum_paired_environmental_examples:
                break

        elif (
            count >= policy.minimum_paired_landslide_examples
            and positives >= policy.minimum_landslide_positive_examples
            and negatives >= policy.minimum_landslide_negative_examples
        ):
            break

    count = len(current_errors)

    if kind == "ENVIRONMENTAL":
        sufficient = count >= policy.minimum_paired_environmental_examples

    else:
        sufficient = (
            count >= policy.minimum_paired_landslide_examples
            and positives >= policy.minimum_landslide_positive_examples
            and negatives >= policy.minimum_landslide_negative_examples
        )

    current_loss = mean(current_errors) if count else None

    new_loss = mean(new_errors) if count else None

    improvement = None

    if current_loss is not None and current_loss > 0 and new_loss is not None:
        improvement = (current_loss - new_loss) / current_loss * 100.0

    replacement = (
        sufficient and improvement is not None and improvement >= policy.minimum_improvement_percent
    )

    if not sufficient:
        status = "INSUFFICIENT_PAIRED_EVIDENCE"

    elif replacement:
        status = "CHALLENGER_IMPROVED"

    else:
        status = "INCUMBENT_RETAINED"

    return {
        "status": status,
        "metric": ("MAE" if kind == "ENVIRONMENTAL" else "BRIER_SCORE"),
        "incumbent_evidence_count": len(current),
        "challenger_evidence_count": len(new),
        "common_opportunity_count": len(common),
        "paired_example_count": count,
        "positive_example_count": positives,
        "negative_example_count": negatives,
        "incumbent_loss": current_loss,
        "challenger_loss": new_loss,
        "improvement_percent": improvement,
        "replacement_recommended": replacement,
    }


def empty_state(
    kind: ModelKind,
    source_origin: str,
) -> dict:
    """Initialize one source-scoped lifecycle."""

    return {
        "state_version": LIFECYCLE_VERSION,
        "kind": kind,
        "source_origin": source_origin,
        "candidates": {},
        "active_models": {},
        "events": [],
        "landslide_runs": [],
    }


def initialize_state_database(
    connection: sqlite3.Connection,
) -> None:
    """Initialize local transactional lifecycle storage."""

    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS lifecycle_state (
            kind TEXT NOT NULL,
            source_origin TEXT NOT NULL,
            state_json TEXT NOT NULL,
            PRIMARY KEY (kind, source_origin)
        )
        """
    )


def read_state(
    connection: sqlite3.Connection,
    *,
    kind: ModelKind,
    source_origin: str,
) -> dict:
    """Read and verify persisted lifecycle state."""

    row = connection.execute(
        """
        SELECT state_json
        FROM lifecycle_state
        WHERE kind = ? AND source_origin = ?
        """,
        (kind, source_origin),
    ).fetchone()

    if row is None:
        return empty_state(
            kind,
            source_origin,
        )

    state = json.loads(row[0])

    verify_checksum(
        state,
        "state_sha256",
    )

    state.pop("state_sha256")

    if (
        state["state_version"] != LIFECYCLE_VERSION
        or state["kind"] != kind
        or state["source_origin"] != source_origin
    ):
        raise ValueError("Lifecycle state identity mismatch")

    return state


def persist_state(
    connection: sqlite3.Connection,
    state: dict,
) -> None:
    """Seal and persist lifecycle state transactionally."""

    document = dict(state)

    document["state_sha256"] = canonical_sha256(document)

    connection.execute(
        """
        INSERT INTO lifecycle_state (
            kind,
            source_origin,
            state_json
        )
        VALUES (?, ?, ?)
        ON CONFLICT(kind, source_origin)
        DO UPDATE SET
            state_json = excluded.state_json
        """,
        (
            state["kind"],
            state["source_origin"],
            json.dumps(
                document,
                sort_keys=True,
                allow_nan=False,
            ),
        ),
    )


def append_event(
    state: dict,
    event: dict,
) -> None:
    """Preserve lifecycle decisions."""

    payload = dict(event)

    payload["event_sha256"] = canonical_sha256(payload)

    state["events"].append(payload)


def update_lifecycle(
    *,
    state: dict,
    candidates: list[dict],
    evidence: list[dict],
    policy: ModelLifecyclePolicy,
    as_of: datetime,
) -> dict:
    """Stage candidates and update development-model pointers."""

    now = as_of.isoformat()

    verified = {}

    for candidate in candidates:
        slot = candidate["slot"]

        if slot["kind"] != state["kind"] or slot["source_origin"] != state["source_origin"]:
            raise ValueError("Candidate lifecycle scope mismatch")

        if parse_time(candidate["evaluated_at"]) > as_of:
            raise ValueError("Future candidate cannot be admitted")

        candidate_id = candidate["candidate_id"]

        verified[candidate_id] = candidate

        if candidate_id not in state["candidates"]:
            state["candidates"][candidate_id] = {
                **candidate,
                "admitted_at": now,
            }

            append_event(
                state,
                {
                    "action": "CANDIDATE_ADMITTED",
                    "candidate_id": candidate_id,
                    "slot_id": candidate["slot_id"],
                    "occurred_at": now,
                },
            )

    slots = {}

    for candidate_id in verified:
        candidate = state["candidates"][candidate_id]

        slots.setdefault(
            candidate["slot_id"],
            [],
        ).append(candidate)

    decisions = []

    for slot_id in sorted(set(slots).union(state["active_models"])):
        pool = sorted(
            slots.get(slot_id, []),
            key=lambda candidate: (
                parse_time(candidate["admitted_at"]),
                parse_time(candidate["evaluated_at"]),
                candidate["candidate_id"],
            ),
        )

        active = state["active_models"].get(slot_id)

        if active is None:
            if not pool or not policy.allow_initial_development_activation:
                continue

            selected = pool[0]

            state["active_models"][slot_id] = {
                "candidate_id": selected["candidate_id"],
                "activated_at": now,
                "review_after": now,
            }

            event = {
                "action": "INITIAL_DEVELOPMENT_ACTIVATION",
                "slot_id": slot_id,
                "candidate_id": selected["candidate_id"],
                "occurred_at": now,
            }

            append_event(
                state,
                event,
            )

            decisions.append(event)

            continue

        active_id = active["candidate_id"]

        if active_id not in verified:
            decisions.append(
                {
                    "slot_id": slot_id,
                    "candidate_id": active_id,
                    "action": ("ACTIVE_ARTIFACT_UNAVAILABLE"),
                }
            )

            # Never silently substitute a model.
            continue

        incumbent = state["candidates"][active_id]

        completed_pairs = {
            (
                item.get("incumbent_id"),
                item.get("challenger_id"),
            )
            for item in state["events"]
            if item.get("action")
            in (
                "CHALLENGER_REPLACED_INCUMBENT",
                "CHALLENGER_REVIEW_COMPLETED",
            )
        }

        challengers = [
            item
            for item in pool
            if (
                item["candidate_id"] != active_id
                and (
                    active_id,
                    item["candidate_id"],
                )
                not in completed_pairs
                and item["contract_sha256"] == incumbent["contract_sha256"]
            )
        ]

        if not challengers:
            continue

        # Choose the challenger before reading its losses.
        challenger = challengers[0]

        start = max(
            parse_time(active["activated_at"]),
            parse_time(active["review_after"]),
            parse_time(challenger["admitted_at"]),
        )

        comparison = compare_candidates(
            incumbent=incumbent,
            challenger=challenger,
            rows=evidence,
            start=start,
            as_of=as_of,
            policy=policy,
        )

        decision = {
            "slot_id": slot_id,
            "incumbent_id": active_id,
            "challenger_id": challenger["candidate_id"],
            "comparison_start": (start.isoformat()),
            "occurred_at": now,
            "comparison": comparison,
            "action": "AWAITING_PROSPECTIVE_EVIDENCE",
        }

        if comparison["status"] in (
            "CHALLENGER_IMPROVED",
            "INCUMBENT_RETAINED",
        ):
            if comparison["replacement_recommended"] and policy.automatic_development_replacement:
                decision["action"] = "CHALLENGER_REPLACED_INCUMBENT"

                state["active_models"][slot_id] = {
                    "candidate_id": challenger["candidate_id"],
                    "activated_at": now,
                    "review_after": now,
                }

            elif comparison["replacement_recommended"]:
                decision["action"] = "REPLACEMENT_DISABLED_BY_POLICY"

            else:
                decision["action"] = "CHALLENGER_REVIEW_COMPLETED"

                active["review_after"] = now

            if decision["action"] != "REPLACEMENT_DISABLED_BY_POLICY":
                append_event(
                    state,
                    decision,
                )

        decisions.append(decision)

    active_models = []

    for slot_id, pointer in sorted(state["active_models"].items()):
        candidate_id = pointer["candidate_id"]

        active_models.append(
            {
                "slot_id": slot_id,
                **pointer,
                "artifact_verified": (candidate_id in verified),
                "candidate": state["candidates"][candidate_id],
            }
        )

    active_ids = {item["candidate_id"] for item in active_models}

    staged_candidates = [
        candidate for candidate in verified.values() if candidate["candidate_id"] not in active_ids
    ]

    return {
        "verified_candidate_count": len(verified),
        "active_model_count": len(active_models),
        "verified_active_model_count": sum(item["artifact_verified"] for item in active_models),
        "staged_candidate_count": len(staged_candidates),
        "replacement_count": sum(
            decision["action"] == "CHALLENGER_REPLACED_INCUMBENT" for decision in decisions
        ),
        "active_models": active_models,
        "staged_candidates": staged_candidates,
        "decisions": decisions,
        "lifecycle_event_count": len(state["events"]),
    }


def run_model_lifecycle(
    *,
    adaptive_report: dict,
    policy: ModelLifecyclePolicy,
    state_path: str | Path = DEFAULT_STATE_PATH,
    registry_directory: str | Path = (DEFAULT_REGISTRY_DIRECTORY),
    dataset_path: str | Path | None = None,
    split_path: str | Path | None = None,
    reconciliation_paths: list[str | Path] | None = None,
    forecast_ledger_path: str | Path | None = None,
    outcome_report_path: str | Path | None = None,
    apply_development: bool = False,
) -> dict:
    """Run one lifecycle review with optional persistence."""

    as_of = datetime.now(UTC)

    verify_adaptive_report(
        adaptive_report,
        as_of,
    )

    kind = adaptive_report["kind"]

    source = adaptive_report["source_origin"]

    path = Path(state_path).resolve()

    references = None

    registration_report = None

    rejected = []

    has_evaluated_candidates = (
        adaptive_report["status"] == "EVALUATED_DEVELOPMENT_CANDIDATES_AVAILABLE"
        and adaptive_report["evaluation_policy_passed_count"] > 0
    )

    if has_evaluated_candidates:
        if dataset_path is None or split_path is None:
            raise ValueError("Dataset and split paths are required")

        references = prepare_adaptive_references(
            adaptive_report=adaptive_report,
            dataset_path=dataset_path,
            split_path=split_path,
        )

    if apply_development:
        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        connection = sqlite3.connect(
            path,
            timeout=30.0,
        )

    elif path.is_file():
        connection = sqlite3.connect(
            path.as_uri() + "?mode=ro",
            uri=True,
            timeout=30.0,
        )

    else:
        connection = sqlite3.connect(":memory:")

        initialize_state_database(connection)

    with closing(connection):
        try:
            if apply_development:
                initialize_state_database(connection)

                connection.commit()

                connection.execute("BEGIN IMMEDIATE")

            state = read_state(
                connection,
                kind=kind,
                source_origin=source,
            )

            if kind == "ENVIRONMENTAL":
                if references is not None and apply_development:
                    registration_report = register_operational_candidates(
                        dataset=load_json(references["dataset_path"]),
                        split=load_json(references["split_path"]),
                        training_report_path=references["training_report_path"],
                        evaluation_report_path=references["evaluation_report_path"],
                        registry_directory=(registry_directory),
                        acknowledge_local_registration=True,
                    )

                # Registration may have completed after
                # the beginning of this invocation.
                as_of = datetime.now(UTC)

                candidates, rejected = discover_environmental_candidates(
                    registry_directory=(registry_directory),
                    source_origin=source,
                    as_of=as_of,
                )

            else:
                if references is not None and references not in state["landslide_runs"]:
                    state["landslide_runs"].append(references)

                candidates = []

                for run in state["landslide_runs"]:
                    try:
                        candidates.extend(
                            collect_landslide_candidates(
                                references=run,
                                source_origin=source,
                                as_of=as_of,
                            )
                        )

                    except (
                        ValueError,
                        KeyError,
                        TypeError,
                        OSError,
                    ) as error:
                        rejected.append(
                            {
                                "references": run,
                                "reason": str(error),
                            }
                        )

            evidence = []

            if kind == "ENVIRONMENTAL" and reconciliation_paths:
                if forecast_ledger_path is None:
                    raise ValueError("Environmental ledger is required")

                evidence = load_environmental_evidence(
                    report_paths=(reconciliation_paths),
                    ledger_path=(forecast_ledger_path),
                    source_origin=source,
                    as_of=as_of,
                )

            if kind == "LANDSLIDE" and outcome_report_path is not None:
                if forecast_ledger_path is None:
                    raise ValueError("Landslide ledger is required")

                evidence = load_landslide_evidence(
                    ledger_path=forecast_ledger_path,
                    outcome_report_path=(outcome_report_path),
                    source_origin=source,
                    as_of=as_of,
                )

            result = update_lifecycle(
                state=state,
                candidates=candidates,
                evidence=evidence,
                policy=policy,
                as_of=as_of,
            )

            if apply_development:
                persist_state(
                    connection,
                    state,
                )

                connection.commit()

        except Exception:
            connection.rollback()

            raise

    if result["verified_candidate_count"] == 0:
        status = "NO_VERIFIED_MODEL_CANDIDATES"

    elif result["replacement_count"]:
        status = "DEVELOPMENT_REPLACEMENT_AVAILABLE"

    elif result["verified_active_model_count"]:
        status = "DEVELOPMENT_ACTIVE_MODELS_AVAILABLE"

    else:
        status = "NO_VERIFIED_ACTIVE_MODELS"

    report = {
        "lifecycle_version": LIFECYCLE_VERSION,
        "created_at": as_of.isoformat(),
        "kind": kind,
        "source_origin": source,
        "status": status,
        "parent_adaptive_report_sha256": (adaptive_report["retraining_report_sha256"]),
        "policy": policy.model_dump(mode="json"),
        "state_path": str(path),
        "dry_run": not apply_development,
        "state_persisted": apply_development,
        "candidate_registration_attempted": (registration_report is not None),
        "registration_report": registration_report,
        "rejected_candidates": rejected,
        "prospective_evidence_count": len(evidence),
        **result,
        "new_environmental_registration_pending": (
            kind == "ENVIRONMENTAL" and has_evaluated_candidates and not apply_development
        ),
        "independent_test_ranking_performed": False,
        "development_model_replaced": (apply_development and result["replacement_count"] > 0),
        "model_artifacts_deserialized": False,
        "predictions_generated": False,
        "development_only": True,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["lifecycle_report_sha256"] = canonical_sha256(report)

    return report


def write_report(
    path: str | Path,
    report: dict,
) -> None:
    """Create a new lifecycle report without overwriting."""

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with path.open(
        "x",
        encoding="utf-8",
    ) as handle:
        json.dump(
            report,
            handle,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )

        handle.write("\n")


def main() -> None:
    """Command-line lifecycle entry point."""

    parser = argparse.ArgumentParser(description=("Manage C3 development-model lifecycles"))

    parser.add_argument(
        "--adaptive-report",
        required=True,
    )

    parser.add_argument("--dataset")

    parser.add_argument("--split")

    parser.add_argument(
        "--policy",
        default=str(DEFAULT_POLICY_PATH),
    )

    parser.add_argument(
        "--state",
        default=str(DEFAULT_STATE_PATH),
    )

    parser.add_argument(
        "--registry-directory",
        default=str(DEFAULT_REGISTRY_DIRECTORY),
    )

    parser.add_argument(
        "--reconciliation-report",
        action="append",
        default=[],
    )

    parser.add_argument("--forecast-ledger")

    parser.add_argument("--outcome-report")

    parser.add_argument(
        "--apply-development",
        action="store_true",
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    args = parser.parse_args()

    if Path(args.output).exists():
        raise FileExistsError("Lifecycle report already exists")

    report = run_model_lifecycle(
        adaptive_report=load_json(args.adaptive_report),
        policy=load_model_lifecycle_policy(args.policy),
        dataset_path=args.dataset,
        split_path=args.split,
        state_path=args.state,
        registry_directory=(args.registry_directory),
        reconciliation_paths=(args.reconciliation_report),
        forecast_ledger_path=(args.forecast_ledger),
        outcome_report_path=(args.outcome_report),
        apply_development=(args.apply_development),
    )

    write_report(
        args.output,
        report,
    )

    summary = {
        field: report[field]
        for field in (
            "lifecycle_version",
            "status",
            "kind",
            "source_origin",
            "dry_run",
            "state_persisted",
            "verified_candidate_count",
            "active_model_count",
            "verified_active_model_count",
            "staged_candidate_count",
            "prospective_evidence_count",
            "replacement_count",
            "development_model_replaced",
            "production_approval",
            "lifecycle_report_sha256",
        )
    }

    print(
        json.dumps(
            summary,
            indent=4,
        )
    )

    print(f"Lifecycle report: {args.output}")


if __name__ == "__main__":
    main()
