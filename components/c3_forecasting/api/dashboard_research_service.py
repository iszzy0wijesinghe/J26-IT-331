"""Read archived C3 research evidence without executing models."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[3]

PROFILE_PATH = PROJECT_ROOT / "components" / "c3_forecasting" / "integration_profile.json"

SERVICE_VERSION = "c3-dashboard-research-1.0.0"

RUN_PATTERN = re.compile(r"hh_environmental_ml_\d{8}_\d{6}_\d{6}_[0-9a-f]{8}")

TIMELINE_PATTERN = re.compile(r"environmental_timeline_\d{8}_\d{6}\.json")

MAX_JSON_BYTES = 16 * 1024 * 1024

MAX_PREDICTION_BYTES = 128 * 1024 * 1024


def select_fields(
    document: dict,
    fields: tuple[str, ...],
) -> dict:
    """Expose only fields intended for dashboard use."""

    return {field: document.get(field) for field in fields}


def reject_nonfinite(value: str):
    raise ValueError(f"Non-finite JSON value: {value}")


def is_link(path: Path) -> bool:

    return path.is_symlink() or path.is_junction()


def resolve_artifact(
    directory: Path,
    relative_path: str,
) -> Path:
    """Reject paths outside the selected research directory."""

    root = directory.resolve()

    relative = Path(relative_path)

    if relative.is_absolute() or ".." in relative.parts:
        raise DashboardIntegrityError("Invalid research artifact path")

    current = root

    for part in relative.parts:
        current = current / part

        if is_link(current):
            raise DashboardIntegrityError("Linked research artifact rejected")

    resolved = current.resolve()

    if not resolved.is_relative_to(root):
        raise DashboardIntegrityError("Research artifact outside selected run")

    if not resolved.is_file():
        raise DashboardIntegrityError("Required research artifact not found")

    return resolved


def read_artifact(
    directory: Path,
    relative_path: str,
    *,
    expected_sha256: str | None = None,
    maximum_bytes: int = MAX_JSON_BYTES,
) -> tuple[bytes, str]:

    path = resolve_artifact(
        directory,
        relative_path,
    )

    with path.open("rb") as handle:
        data = handle.read(maximum_bytes + 1)

    if len(data) > maximum_bytes:
        raise DashboardIntegrityError("Research artifact exceeds configured size limit")

    digest = hashlib.sha256(data).hexdigest()

    if expected_sha256 is not None and digest != expected_sha256:
        raise DashboardIntegrityError("Research artifact checksum mismatch")

    return data, digest


def read_research_json(
    directory: Path,
    relative_path: str,
    *,
    expected_sha256: str | None = None,
) -> tuple[dict, str]:

    raw, digest = read_artifact(
        directory,
        relative_path,
        expected_sha256=expected_sha256,
    )

    document = json.loads(
        raw.decode("utf-8-sig"),
        parse_constant=reject_nonfinite,
    )

    if not isinstance(document, dict):
        raise DashboardIntegrityError("Invalid research report structure")

    if document.get("data_purpose") != "RESEARCH":
        raise DashboardIntegrityError("Non-research report rejected")

    if document.get("production_approval") is not False:
        raise DashboardIntegrityError("Unexpected research authorization")

    return document, digest


def require_version(
    report: dict,
    field: str,
    expected: str,
) -> None:

    if report.get(field) != expected:
        raise DashboardIntegrityError("Unsupported research report version")


def require_equal(
    left,
    right,
    message: str,
) -> None:

    if left != right:
        raise DashboardIntegrityError(message)


def load_research_root() -> Path:
    """Use the existing central C3 integration profile."""

    profile = json.loads(PROFILE_PATH.read_text(encoding="utf-8-sig"))

    configured = Path(profile["storage_paths"]["research_runs"])

    if configured.is_absolute():
        return configured.resolve()

    return (PROJECT_ROOT / configured).resolve()


def find_latest_evaluated_run(
    research_root: Path,
) -> Path | None:
    """Find the newest environmental run with evaluation reports."""

    if not research_root.exists():
        return None

    if not research_root.is_dir():
        raise DashboardIntegrityError("Invalid research directory")

    candidates = []

    for path in research_root.iterdir():
        if not RUN_PATTERN.fullmatch(path.name):
            continue

        if is_link(path):
            continue

        if not path.is_dir():
            continue

        independent_test = path / "independent_test"

        if (
            not (independent_test / "environmental_independent_test_report.json").is_file()
            or not (independent_test / "environmental_horizon_capability.json").is_file()
        ):
            continue

        candidates.append(path)

    if not candidates:
        return None

    return max(
        candidates,
        key=lambda path: path.name,
    )


def load_independent_evidence(
    directory: Path,
) -> tuple[dict, dict, dict, dict]:

    capability, capability_sha256 = read_research_json(
        directory,
        "independent_test/environmental_horizon_capability.json",
    )

    require_version(
        capability,
        "capability_version",
        "environmental-horizon-capability-1.0.0",
    )

    test, test_sha256 = read_research_json(
        directory,
        "independent_test/environmental_independent_test_report.json",
        expected_sha256=capability["source_test_report_sha256"],
    )

    require_version(
        test,
        "test_version",
        "environmental-independent-test-1.0.0",
    )

    require_equal(
        test.get("status"),
        "COMPLETED",
        "Independent test is not completed",
    )

    require_equal(
        test.get("test_evaluated"),
        True,
        "Independent evaluation evidence unavailable",
    )

    require_equal(
        test["parent_dataset_sha256"],
        capability["parent_dataset_sha256"],
        "Research dataset mismatch",
    )

    require_equal(
        test["selection_report_sha256"],
        capability["selection_report_sha256"],
        "Research model selection mismatch",
    )

    require_equal(
        test["test_prediction_sha256"],
        capability["source_test_prediction_sha256"],
        "Independent prediction identity mismatch",
    )

    require_equal(
        test["test_prediction_file"],
        "independent_test_predictions.jsonl.gz",
        "Unexpected independent prediction filename",
    )

    read_artifact(
        directory,
        "independent_test/independent_test_predictions.jsonl.gz",
        expected_sha256=test["test_prediction_sha256"],
        maximum_bytes=MAX_PREDICTION_BYTES,
    )

    ml, ml_sha256 = read_research_json(
        directory,
        "environmental_ml_report.json",
        expected_sha256=test["ml_report_sha256"],
    )

    require_version(
        ml,
        "ml_version",
        "environmental-ml-1.0.0",
    )

    selection, selection_sha256 = read_research_json(
        directory,
        "environmental_champion_selection.json",
        expected_sha256=test["selection_report_sha256"],
    )

    require_version(
        selection,
        "selection_version",
        "environmental-champion-selection-1.0.0",
    )

    require_equal(
        len(capability["sensors"]),
        capability["sensor_count"],
        "Research sensor count mismatch",
    )

    require_equal(
        len(test["groups"]),
        test["target_group_count"],
        "Independent test group count mismatch",
    )

    require_equal(
        capability["evaluated_group_count"],
        test["target_group_count"],
        "Research evaluated group mismatch",
    )

    require_equal(
        (test["scored_test_predictions"] + test["unscored_test_targets"]),
        test["total_test_targets"],
        "Independent test target count mismatch",
    )

    for capability_field, test_field in (
        (
            "passed_group_count",
            "groups_meeting_research_test_screen",
        ),
        (
            "review_required_group_count",
            "review_required_groups",
        ),
        (
            "abstained_group_count",
            "abstained_groups",
        ),
    ):
        require_equal(
            capability[capability_field],
            test[test_field],
            "Research screening count mismatch",
        )

    identity = {
        "capability_sha256": capability_sha256,
        "test_report_sha256": test_sha256,
        "selection_sha256": selection_sha256,
        "ml_report_sha256": ml_sha256,
        "test_prediction_sha256": test["test_prediction_sha256"],
    }

    return (
        capability,
        test,
        ml,
        identity,
    )


def build_sensor_capabilities(
    capability: dict,
) -> list[dict]:

    return [
        select_fields(
            sensor,
            (
                "zone_id",
                "sensor_instance_id",
                "family",
                "canonical_unit",
                "planned_horizons_seconds",
                "passed_horizons_seconds",
                "review_required_horizons_seconds",
                "abstained_horizons_seconds",
                "unevaluated_horizons_seconds",
                "maximum_passed_horizon_seconds",
                "maximum_contiguous_grid_horizon_seconds",
                "has_gap_before_maximum",
            ),
        )
        for sensor in capability["sensors"]
    ]


def build_model_performance(
    test: dict,
    sensors: list[dict],
) -> list[dict]:

    units = {
        (
            sensor["zone_id"],
            sensor["sensor_instance_id"],
        ): sensor["canonical_unit"]
        for sensor in sensors
    }

    groups = []

    seen = set()

    for group in test["groups"]:
        key = (
            group["zone_id"],
            group["sensor_instance_id"],
            group["horizon_seconds"],
        )

        if key in seen:
            raise DashboardIntegrityError("Duplicate independent evaluation group")

        seen.add(key)

        metrics = group.get("test_metrics") or {}

        comparison = group.get("matched_comparison") or {}

        item = select_fields(
            group,
            (
                "zone_id",
                "sensor_instance_id",
                "family",
                "horizon_seconds",
                "selected_model",
                "test_status",
            ),
        )

        item["canonical_unit"] = units.get(key[:2])

        item.update(
            select_fields(
                metrics,
                (
                    "scored_examples",
                    "coverage",
                    "mae",
                    "rmse",
                    "bias",
                ),
            )
        )

        item["matched_improvement_percent"] = comparison.get("matched_improvement_percent")

        groups.append(item)

    return sorted(
        groups,
        key=lambda group: (
            group["sensor_instance_id"],
            group["horizon_seconds"],
        ),
    )


def load_archived_timeline(
    directory: Path,
    identity: dict,
    test: dict,
) -> tuple[dict | None, dict | None, dict | None]:

    candidates = [
        path
        for path in directory.iterdir()
        if (TIMELINE_PATTERN.fullmatch(path.name) and path.is_file() and not is_link(path))
    ]

    if not candidates:
        return None, None, None

    latest = max(
        candidates,
        key=lambda path: path.name,
    )

    timeline, _ = read_research_json(
        directory,
        latest.name,
    )

    require_version(
        timeline,
        "timeline_version",
        "environmental-forecast-timeline-1.0.0",
    )

    for field, identity_key in (
        (
            "source_test_report_sha256",
            "test_report_sha256",
        ),
        (
            "source_capability_sha256",
            "capability_sha256",
        ),
        (
            "source_prediction_sha256",
            "test_prediction_sha256",
        ),
        (
            "selection_report_sha256",
            "selection_sha256",
        ),
    ):
        require_equal(
            timeline[field],
            identity[identity_key],
            "Archived timeline evidence mismatch",
        )

    require_equal(
        timeline["parent_dataset_sha256"],
        test["parent_dataset_sha256"],
        "Archived timeline dataset mismatch",
    )

    require_equal(
        timeline.get("archived_predictions_used"),
        True,
        "Expected archived research predictions",
    )

    require_equal(
        timeline.get("automatic_warning_authorized"),
        False,
        "Unexpected warning authorization",
    )

    threshold, _ = read_research_json(
        directory,
        "environmental_adaptive_thresholds.json",
        expected_sha256=timeline["source_threshold_sha256"],
    )

    require_version(
        threshold,
        "threshold_version",
        "adaptive-environmental-thresholds-1.0.0",
    )

    require_equal(
        threshold["parent_dataset_sha256"],
        test["parent_dataset_sha256"],
        "Research threshold dataset mismatch",
    )

    require_equal(
        threshold["hazard_threshold_validated"],
        False,
        "Unexpected hazard threshold authorization",
    )

    uncertainty, _ = read_research_json(
        directory,
        "environmental_uncertainty_readiness.json",
        expected_sha256=timeline["source_uncertainty_sha256"],
    )

    require_version(
        uncertainty,
        "calibration_version",
        "environmental-uncertainty-1.0.0",
    )

    require_equal(
        uncertainty["source_capability_sha256"],
        identity["capability_sha256"],
        "Uncertainty capability mismatch",
    )

    require_equal(
        uncertainty["source_test_report_sha256"],
        identity["test_report_sha256"],
        "Uncertainty evaluation mismatch",
    )

    return timeline, threshold, uncertainty


def build_archived_points(
    timeline: dict | None,
) -> list[dict]:

    if timeline is None:
        return []

    points = []

    for target in timeline["timeline"]:
        for sensor in target["sensors"]:
            item = select_fields(
                sensor,
                (
                    "target_at",
                    "zone_id",
                    "sensor_instance_id",
                    "horizon_seconds",
                    "predicted_value",
                    "canonical_unit",
                    "forecast_status",
                    "reference_status",
                    "interval_status",
                ),
            )

            if item["forecast_status"] != "ARCHIVED_RESEARCH_PREDICTION":
                item["predicted_value"] = None

            points.append(item)

    require_equal(
        len(points),
        timeline["total_forecast_points"],
        "Archived forecast count mismatch",
    )

    return points


def build_research_dashboard(
    *,
    research_root: Path,
) -> dict:

    result = {
        "service_version": SERVICE_VERSION,
        "status": "NO_EVALUATED_RESEARCH_RUN",
        "data_purpose": "RESEARCH",
        "source_origin": "EXTERNAL",
        "assessment_context": "RETROSPECTIVE",
        "source_id": "HH-SITE-RESEARCH",
        "run_id": None,
        "artifact_consistency_verified": False,
        "summary": None,
        "capability": None,
        "model_training": None,
        "sensor_capabilities": [],
        "model_performance": [],
        "archived_timeline": None,
        "archived_points": [],
        "thresholds": None,
        "uncertainty": None,
        "new_forecasts_generated": False,
        "models_retrained": False,
        "live_operational_forecasts": False,
        "field_probability_verified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    directory = find_latest_evaluated_run(research_root)

    if directory is None:
        return result

    capability, test, ml, identity = load_independent_evidence(directory)

    sensors = build_sensor_capabilities(capability)

    timeline, threshold, uncertainty = load_archived_timeline(
        directory,
        identity,
        test,
    )

    result.update(
        {
            "status": "RESEARCH_EVIDENCE_AVAILABLE",
            "run_id": directory.name,
            "artifact_consistency_verified": True,
            "artifact_identity": identity,
            "summary": select_fields(
                test,
                (
                    "created_at",
                    "boundaries",
                    "target_group_count",
                    "total_test_targets",
                    "scored_test_predictions",
                    "unscored_test_targets",
                    "overall_test_coverage",
                    "selected_strategy_test_coverage",
                    "groups_meeting_research_test_screen",
                    "review_required_groups",
                    "abstained_groups",
                ),
            ),
            "capability": select_fields(
                capability,
                (
                    "sensor_count",
                    "planned_horizons_seconds",
                    "maximum_planned_horizon_seconds",
                    "passed_group_count",
                    "review_required_group_count",
                    "abstained_group_count",
                    "all_reported_sensors_common_passed_horizons_seconds",
                    "maximum_common_grid_horizon_seconds",
                    "uncertainty_calibrated",
                ),
            ),
            "model_training": select_fields(
                ml,
                (
                    "feature_count",
                    "evaluated_group_count",
                    "candidate_attempt_count",
                    "fitted_candidate_count",
                    "eligible_candidate_count",
                    "validation_prediction_count",
                    "elapsed_seconds",
                ),
            ),
            "sensor_capabilities": sensors,
            "model_performance": build_model_performance(
                test,
                sensors,
            ),
            "archived_points": build_archived_points(timeline),
        }
    )

    if timeline is not None:
        result["archived_timeline"] = select_fields(
            timeline,
            (
                "forecast_origin",
                "requested_horizons_seconds",
                "total_forecast_points",
                "available_forecast_points",
                "available_reference_classifications",
                "available_intervals",
                "capability_screen_applied_post_test",
            ),
        )

    if threshold is not None:
        result["thresholds"] = select_fields(
            threshold,
            (
                "as_of",
                "window_start",
                "method",
                "total_sensor_profiles",
                "available_profiles",
                "unavailable_profiles",
                "total_reference_observations",
                "hazard_threshold_validated",
            ),
        )

        result["thresholds"]["sensors"] = [
            select_fields(
                sensor,
                (
                    "sensor_instance_id",
                    "family",
                    "canonical_unit",
                    "threshold_status",
                    "thresholds",
                    "reference_observations",
                    "reference_minimum",
                    "reference_maximum",
                    "reference_median",
                ),
            )
            for sensor in threshold["sensors"]
        ]

    if uncertainty is not None:
        result["uncertainty"] = select_fields(
            uncertainty,
            (
                "as_of",
                "requested_coverage",
                "total_groups",
                "total_calibration_examples",
                "estimated_radius_groups",
                "no_calibration_data_groups",
                "blocked_groups",
                "uncertainty_calibrated",
                "nominal_coverage_guaranteed",
                "independent_interval_evaluation_completed",
            ),
        )

    return result


def get_dashboard_research() -> dict:

    return build_research_dashboard(
        research_root=load_research_root(),
    )
