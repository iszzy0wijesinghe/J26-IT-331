"""Research forecast timeline execution for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import math
from datetime import UTC, datetime
from pathlib import Path

from components.c3_forecasting.baseline_forecasting import (
    BaselineForecaster,
)
from components.c3_forecasting.forecast_horizon_planner import (
    CapabilityReport,
    SensorCapability,
    build_forecast_horizon_plan,
    find_required_sensors,
    load_capability_report,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.hollin_hill_experiment import (
    DEFAULT_SOURCE,
)
from components.c3_forecasting.hollin_hill_ingestion import (
    build_hollin_hill_replay_config,
    ingest_hollin_hill_moisture,
)
from components.c3_forecasting.replay_features import (
    ReplayFeatureEngineer,
    configuration_digest,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)
from shared.enums import SourceOrigin

EXECUTOR_VERSION = "1.0.0"


def persistence_model_identity(
    baseline: BaselineForecaster,
) -> str:
    """Reproduce the qualified persistence configuration identity."""

    registry_sha256 = configuration_digest(baseline.registry.config)

    baseline_configuration_sha256 = fingerprint(baseline.config.model_dump(mode="json"))

    return "persistence:" + fingerprint(
        {
            "baseline_configuration_sha256": (baseline_configuration_sha256),
            "registry_sha256": registry_sha256,
        }
    )


def verify_research_feature_identity(
    capability: SensorCapability,
    *,
    feature_engineer: ReplayFeatureEngineer,
    replay_policy_sha256: str,
) -> None:
    """Verify the retrospective feature configuration identity."""

    dataset_version, separator, existing_digest = capability.dataset_version.rpartition(":")

    if not separator or not dataset_version or not existing_digest:
        raise ValueError("Invalid research model dataset identity")

    expected_digest = fingerprint(
        {
            "dataset_version": dataset_version,
            "replay_policy": replay_policy_sha256,
            "feature_config": (feature_engineer.feature_config_sha256),
            "registry": (feature_engineer.registry_sha256),
        }
    )

    if expected_digest != existing_digest:
        raise ValueError("Research replay or feature configuration mismatch")


def validate_forecast_time(
    forecast_origin: datetime,
    evaluation_label_cutoff: datetime,
) -> None:
    """Prevent forecasts using qualification from later labels."""

    for timestamp in (
        forecast_origin,
        evaluation_label_cutoff,
    ):
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("Timezone-aware timestamps required")

    if forecast_origin < evaluation_label_cutoff:
        raise ValueError("Forecast origin precedes evaluation label cutoff")


def build_forecast_record(
    *,
    zone_id: str,
    origin: datetime,
    target_at: datetime,
    horizon_seconds: int,
    sensor_instance_id: str,
    family: str,
    unit: str,
    method: str,
    model_id: str,
    split_sha256: str,
    status: str,
    predicted_value: float | None = None,
    input_event_ids: tuple[str, ...] = (),
    feature_sha256: str | None = None,
    latest_observation_id: str | None = None,
    latest_observed_at: datetime | None = None,
    latest_available_at: datetime | None = None,
    reason: str | None = None,
) -> dict:
    """Build an auditable research forecast record."""

    record = {
        "executor_version": EXECUTOR_VERSION,
        "assessment_context": "RETROSPECTIVE",
        "source_origin": "EXTERNAL",
        "zone_id": zone_id,
        "sensor_instance_id": sensor_instance_id,
        "family": family,
        "unit": unit,
        "forecast_origin": (origin.astimezone(UTC).isoformat()),
        "target_at": (target_at.astimezone(UTC).isoformat()),
        "horizon_seconds": horizon_seconds,
        "forecast_method": method,
        "model_id": model_id,
        "split_sha256": split_sha256,
        "status": status,
        "predicted_value": predicted_value,
        "input_event_ids": list(input_event_ids),
        "feature_sha256": feature_sha256,
        "latest_observation_id": (latest_observation_id),
        "latest_observed_at": (
            latest_observed_at.astimezone(UTC).isoformat()
            if latest_observed_at is not None
            else None
        ),
        "latest_assumed_available_at": (
            latest_available_at.astimezone(UTC).isoformat()
            if latest_available_at is not None
            else None
        ),
        "reason": reason,
        "production_approval": False,
    }

    record["forecast_id"] = "research-forecast:" + fingerprint(record)

    return record


def execute_research_forecasts(
    *,
    report: CapabilityReport,
    replay: HistoricalReplayEngine,
    feature_engineer: ReplayFeatureEngineer,
    baseline: BaselineForecaster,
    zone_id: str,
    required_sensors: list[str],
    forecast_origin: datetime,
    evaluation_label_cutoff: datetime,
    requested_duration_seconds: int | None = None,
    requested_step_seconds: int | None = None,
) -> dict:
    """Execute qualified sensor forecasts without future targets."""

    validate_forecast_time(
        forecast_origin,
        evaluation_label_cutoff,
    )

    origin = forecast_origin.astimezone(UTC)

    plan = build_forecast_horizon_plan(
        report=report,
        zone_id=zone_id,
        required_sensors=required_sensors,
        forecast_origin=origin,
        requested_duration_seconds=(requested_duration_seconds),
        requested_step_seconds=(requested_step_seconds),
    )

    baseline_registry_sha256 = configuration_digest(baseline.registry.config)

    if baseline_registry_sha256 != feature_engineer.registry_sha256:
        raise ValueError("Forecasting and feature registry mismatch")

    if configuration_digest(feature_engineer.registry.config) != feature_engineer.registry_sha256:
        raise ValueError("Feature registry configuration changed")

    if configuration_digest(feature_engineer.config) != feature_engineer.feature_config_sha256:
        raise ValueError("Feature configuration changed")

    if "persistence" not in baseline.config.enabled_models:
        raise ValueError("Persistence forecasting is disabled")

    model_id = persistence_model_identity(baseline)

    records = []

    if not plan.points:
        return {
            "executor_version": EXECUTOR_VERSION,
            "assessment_context": "RETROSPECTIVE",
            "zone_id": zone_id,
            "evaluation_label_cutoff": (evaluation_label_cutoff.isoformat()),
            "plan": plan.model_dump(mode="json"),
            "execution_status": "UNAVAILABLE",
            "total_forecasts": 0,
            "available_forecasts": 0,
            "unavailable_forecasts": 0,
            "forecasts": records,
            "production_approval": False,
        }

    # Reconstruct only evidence that was available
    # at this historical forecast origin.
    snapshot = replay.snapshot(
        origin,
        zone_ids=[zone_id],
    )

    if (
        snapshot.source_origin != SourceOrigin.EXTERNAL
        or snapshot.assessment_context != "RETROSPECTIVE"
        or snapshot.forecast_origin != origin
    ):
        raise ValueError("Historical replay snapshot identity mismatch")

    capabilities, missing = find_required_sensors(
        report,
        zone_id=zone_id,
        required_sensors=plan.required_sensors,
    )

    if missing:
        raise ValueError("Required research capability missing")

    capability_index = {item.sensor_instance_id: item for item in capabilities}

    for capability in capabilities:
        verify_research_feature_identity(
            capability,
            feature_engineer=feature_engineer,
            replay_policy_sha256=(snapshot.replay_policy_sha256),
        )

        if capability.registry_version != feature_engineer.registry.version:
            raise ValueError("Capability registry version mismatch")

    feature_rows = feature_engineer.transform(snapshot)

    features_by_sensor = {}

    for row in feature_rows:
        if row.zone_id != zone_id:
            raise ValueError("Unexpected feature zone")

        if row.source_origin != SourceOrigin.EXTERNAL:
            raise ValueError("Invalid research feature source")

        if row.forecast_origin != origin:
            raise ValueError("Feature origin mismatch")

        if row.sensor_instance_id in features_by_sensor:
            raise ValueError("Duplicate sensor feature rows")

        features_by_sensor[row.sensor_instance_id] = row

    for planned_point in plan.points:
        for selected in planned_point.sensor_forecasts:
            sensor_id = selected.sensor_instance_id

            common_fields = {
                "zone_id": zone_id,
                "origin": origin,
                "target_at": planned_point.target_at,
                "horizon_seconds": (planned_point.horizon_seconds),
                "sensor_instance_id": sensor_id,
                "family": selected.family,
                "unit": selected.unit,
                "method": selected.method,
                "model_id": selected.model_id,
                "split_sha256": report.split_sha256,
            }

            if selected.method != "PERSISTENCE":
                records.append(
                    build_forecast_record(
                        **common_fields,
                        status="UNAVAILABLE",
                        reason=("selected_model_artifact_unavailable"),
                    )
                )

                continue

            if selected.model_id != model_id:
                raise ValueError("Qualified persistence model identity mismatch")

            row = features_by_sensor.get(sensor_id)

            history = snapshot.get_history(
                zone_id,
                sensor_id,
            )

            if row is None or history is None:
                records.append(
                    build_forecast_record(
                        **common_fields,
                        status="UNAVAILABLE",
                        reason="sensor_history_unavailable",
                    )
                )

                continue

            capability = capability_index[sensor_id]

            if (
                row.family != selected.family
                or row.canonical_unit != selected.unit
                or row.feature_version != capability.feature_version
                or row.registry_version != capability.registry_version
                or row.calibration_version != capability.calibration_version
            ):
                raise ValueError("Sensor feature compatibility mismatch")

            latest = history.latest_eligible_point

            evidence_fields = {
                "input_event_ids": tuple(row.input_event_ids),
                "feature_sha256": fingerprint(row.features),
            }

            if latest is None:
                records.append(
                    build_forecast_record(
                        **common_fields,
                        **evidence_fields,
                        status="UNAVAILABLE",
                        reason="no_eligible_history",
                    )
                )

                continue

            if latest.observed_at > origin or latest.assumed_available_at > origin:
                raise ValueError("Future observation in forecast inputs")

            latest_id = latest.observation.observation_id

            if latest_id not in row.input_event_ids:
                raise ValueError("Latest observation provenance missing")

            if row.features.get("latest_value") != latest.value:
                raise ValueError("Latest feature value mismatch")

            evidence_fields.update(
                {
                    "latest_observation_id": latest_id,
                    "latest_observed_at": (latest.observed_at),
                    "latest_available_at": (latest.assumed_available_at),
                }
            )

            prediction = baseline.predict(
                "persistence",
                features=row.features,
                family=selected.family,
                horizon_seconds=(planned_point.horizon_seconds),
            )

            if (
                prediction.model_name != "persistence"
                or prediction.family != selected.family
                or prediction.canonical_unit != selected.unit
            ):
                raise ValueError("Baseline prediction identity mismatch")

            if not prediction.is_available:
                records.append(
                    build_forecast_record(
                        **common_fields,
                        **evidence_fields,
                        status="UNAVAILABLE",
                        reason=str(prediction.status),
                    )
                )

                continue

            value = prediction.predicted_value

            if value is None or isinstance(value, bool) or not math.isfinite(value):
                raise ValueError("Invalid numerical forecast value")

            records.append(
                build_forecast_record(
                    **common_fields,
                    **evidence_fields,
                    status="AVAILABLE",
                    predicted_value=float(value),
                )
            )

    available_count = sum(record["status"] == "AVAILABLE" for record in records)

    unavailable_count = len(records) - available_count

    if available_count == 0:
        execution_status = "UNAVAILABLE"

    elif unavailable_count:
        execution_status = "PARTIAL"

    else:
        execution_status = "COMPLETE"

    return {
        "executor_version": EXECUTOR_VERSION,
        "assessment_context": "RETROSPECTIVE",
        "zone_id": zone_id,
        "evaluation_label_cutoff": (evaluation_label_cutoff.astimezone(UTC).isoformat()),
        "replay_policy_sha256": (snapshot.replay_policy_sha256),
        "feature_config_sha256": (feature_engineer.feature_config_sha256),
        "registry_sha256": (feature_engineer.registry_sha256),
        "plan": plan.model_dump(mode="json"),
        "execution_status": execution_status,
        "total_forecasts": len(records),
        "available_forecasts": available_count,
        "unavailable_forecasts": unavailable_count,
        "forecasts": records,
        "production_approval": False,
    }


def main() -> None:
    """Run an actual historical persistence forecast timeline."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 research forecast execution"))

    parser.add_argument(
        "--report",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--csv",
        default=DEFAULT_SOURCE,
    )

    parser.add_argument(
        "--zone",
        required=True,
    )

    parser.add_argument(
        "--sensor",
        required=True,
        action="append",
    )

    parser.add_argument(
        "--origin",
        required=True,
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--duration-seconds",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--step-seconds",
        type=int,
        default=None,
    )

    args = parser.parse_args()

    report = load_capability_report(args.report)

    manifest_path = args.report.parent / "experiment_manifest.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    if (
        manifest["status"] != "COMPLETED"
        or manifest["assessment_context"] != "RETROSPECTIVE"
        or manifest["forecast_method"] != "PERSISTENCE"
        or manifest["production_approval"] is not False
    ):
        raise ValueError("Invalid baseline experiment manifest")

    if manifest["split_sha256"] != report.split_sha256:
        raise ValueError("Capability and manifest identity mismatch")

    label_cutoff = datetime.fromisoformat(manifest["label_cutoff"])

    validate_forecast_time(
        args.origin,
        label_cutoff,
    )

    replay_config = build_hollin_hill_replay_config(
        origin_stride_seconds=(manifest["origin_stride_seconds"]),
    )

    research = ingest_hollin_hill_moisture(
        args.csv,
        replay_config=replay_config,
    )

    if research.ingestion.source_file_sha256 != manifest["source_file_sha256"]:
        raise ValueError("Historical source file identity mismatch")

    feature_engineer = ReplayFeatureEngineer(registry=research.registry)

    baseline = BaselineForecaster(registry=research.registry)

    if persistence_model_identity(baseline) != manifest["baseline_model_id"]:
        raise ValueError("Baseline manifest model identity mismatch")

    result = execute_research_forecasts(
        report=report,
        replay=research.replay,
        feature_engineer=feature_engineer,
        baseline=baseline,
        zone_id=args.zone,
        required_sensors=args.sensor,
        forecast_origin=args.origin,
        evaluation_label_cutoff=label_cutoff,
        requested_duration_seconds=(args.duration_seconds),
        requested_step_seconds=(args.step_seconds),
    )

    print(
        json.dumps(
            result,
            indent=4,
            allow_nan=False,
        )
    )


if __name__ == "__main__":
    main()
