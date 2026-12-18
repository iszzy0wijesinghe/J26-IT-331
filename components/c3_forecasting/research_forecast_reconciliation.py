"""Historical forecast reconciliation for GeoNex C3."""

from __future__ import annotations

import argparse
import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import fmean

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
    configuration_digest,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

RECONCILIATION_VERSION = "1.0.0"

ALIGNMENT_POLICY = "NEAREST_ELIGIBLE_UNAMBIGUOUS_V1"


def parse_timestamp(
    value: str | datetime,
) -> datetime:
    """Parse and normalize timezone-aware timestamps."""

    timestamp = datetime.fromisoformat(value) if isinstance(value, str) else value

    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return timestamp.astimezone(UTC)


def validate_tolerance(
    tolerance: float,
) -> None:
    """Reject invalid numerical comparison tolerances."""

    if (
        isinstance(tolerance, bool)
        or not isinstance(tolerance, (int, float))
        or not math.isfinite(tolerance)
        or tolerance < 0
    ):
        raise ValueError("Absolute tolerance must be finite and nonnegative")


def validate_forecast_record(
    forecast: dict,
) -> None:
    """Check original forecast integrity and timing."""

    original = dict(forecast)

    forecast_id = original.pop(
        "forecast_id",
        None,
    )

    expected_id = "research-forecast:" + fingerprint(original)

    if forecast_id != expected_id:
        raise ValueError("Original forecast identity mismatch")

    if (
        forecast["assessment_context"] != "RETROSPECTIVE"
        or forecast["source_origin"] != "EXTERNAL"
        or forecast["production_approval"] is not False
    ):
        raise ValueError("Research forecast required")

    origin = parse_timestamp(forecast["forecast_origin"])

    target = parse_timestamp(forecast["target_at"])

    horizon = forecast["horizon_seconds"]

    if type(horizon) is not int or horizon <= 0:
        raise ValueError("Invalid forecast horizon")

    if target != origin + timedelta(seconds=horizon):
        raise ValueError("Forecast target timing mismatch")

    value = forecast["predicted_value"]

    if forecast["status"] == "AVAILABLE":
        if (
            value is None
            or isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("Invalid predicted measurement")

    elif forecast["status"] == "UNAVAILABLE":
        if value is not None:
            raise ValueError("Unavailable forecast contains a value")

    else:
        raise ValueError("Unknown forecast status")


def finalize_reconciliation(
    record: dict,
) -> dict:
    """Create a deterministic reconciliation evidence identity."""

    result = dict(record)

    result["reconciliation_id"] = "research-reconciliation:" + fingerprint(result)

    return result


def reconcile_forecast(
    *,
    forecast: dict,
    replay: HistoricalReplayEngine,
    registry: SensorRegistry,
    as_of: datetime,
    absolute_tolerance: float,
) -> dict:
    """Compare one matured forecast with an actual observation."""

    validate_forecast_record(forecast)

    validate_tolerance(absolute_tolerance)

    as_of = parse_timestamp(as_of)

    origin = parse_timestamp(forecast["forecast_origin"])

    target = parse_timestamp(forecast["target_at"])

    if as_of < origin:
        raise ValueError("Reconciliation time precedes forecast origin")

    tolerance_seconds = replay.config.target_tolerance_seconds

    availability_delay_seconds = replay.config.assumed_availability_delay_seconds

    for value in (
        tolerance_seconds,
        availability_delay_seconds,
    ):
        if type(value) is not int or value < 0:
            raise ValueError("Invalid replay alignment policy")

    tolerance_window = timedelta(seconds=tolerance_seconds)

    window_start = max(
        target - tolerance_window,
        origin + timedelta(microseconds=1),
    )

    window_end = target + tolerance_window

    mature_at = window_end + timedelta(seconds=availability_delay_seconds)

    result = {
        "reconciliation_version": (RECONCILIATION_VERSION),
        "assessment_context": "RETROSPECTIVE",
        "source_origin": "EXTERNAL",
        "alignment_policy": ALIGNMENT_POLICY,
        "forecast_id": forecast["forecast_id"],
        "split_sha256": forecast["split_sha256"],
        "model_id": forecast["model_id"],
        "forecast_method": (forecast["forecast_method"]),
        "zone_id": forecast["zone_id"],
        "sensor_instance_id": (forecast["sensor_instance_id"]),
        "family": forecast["family"],
        "unit": forecast["unit"],
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "horizon_seconds": (forecast["horizon_seconds"]),
        "reconciled_as_of": as_of.isoformat(),
        "target_window_start": (window_start.isoformat()),
        "target_window_end": (window_end.isoformat()),
        "target_mature_at": mature_at.isoformat(),
        "target_tolerance_seconds": (tolerance_seconds),
        "assumed_availability_delay_seconds": (availability_delay_seconds),
        "absolute_tolerance": absolute_tolerance,
        "predicted_value": (forecast["predicted_value"]),
        "actual_value": None,
        "actual_observation_id": None,
        "actual_observed_at": None,
        "actual_assumed_available_at": None,
        "alignment_error_seconds": None,
        "signed_error": None,
        "absolute_error": None,
        "candidate_count": 0,
        "eligible_candidate_count": 0,
        "outcome": None,
        "status": None,
        "reason": None,
        "causal_attribution": ("NOT_ESTABLISHED"),
        "production_approval": False,
    }

    if forecast["status"] == "UNAVAILABLE":
        result["status"] = "FORECAST_UNAVAILABLE"

        result["reason"] = "original_forecast_has_no_prediction"

        return finalize_reconciliation(result)

    if as_of < mature_at:
        result["status"] = "PENDING"

        result["reason"] = "target_window_not_mature"

        return finalize_reconciliation(result)

    sensor = registry.get_sensor(
        forecast["zone_id"],
        forecast["sensor_instance_id"],
    )

    family = registry.get_family(sensor.family)

    if sensor.family != forecast["family"] or family.canonical_unit != forecast["unit"]:
        raise ValueError("Forecast and actual sensor metadata mismatch")

    # Unlike forecast execution, reconciliation
    # may retrieve actual target observations.
    candidates = replay.target_candidates(
        forecast["zone_id"],
        forecast["sensor_instance_id"],
        start_time=window_start,
        end_time=window_end,
    )

    result["candidate_count"] = len(candidates)

    eligible = []

    for point in candidates:
        observed_at = parse_timestamp(point.observed_at)

        available_at = parse_timestamp(point.assumed_available_at)

        if not (window_start <= observed_at <= window_end):
            raise ValueError("Actual candidate outside target window")

        if available_at < observed_at:
            raise ValueError("Invalid actual observation availability")

        if available_at > as_of:
            continue

        if not point.is_eligible:
            continue

        observation = point.observation

        if observation.registry_version != registry.version:
            raise ValueError("Actual observation registry mismatch")

        value = point.value

        if value is None or isinstance(value, bool) or not math.isfinite(value):
            raise ValueError("Invalid eligible actual value")

        if family.minimum is not None and value < family.minimum:
            raise ValueError("Actual value below physical bounds")

        if family.maximum is not None and value > family.maximum:
            raise ValueError("Actual value above physical bounds")

        alignment = (observed_at - target).total_seconds()

        eligible.append(
            (
                abs(alignment),
                alignment,
                point,
            )
        )

    result["eligible_candidate_count"] = len(eligible)

    if not eligible:
        result["status"] = "NO_ELIGIBLE_ACTUAL"

        result["reason"] = "no_available_eligible_target_observation"

        return finalize_reconciliation(result)

    best_distance = min(item[0] for item in eligible)

    nearest = [item for item in eligible if item[0] == best_distance]

    # Do not arbitrarily choose between equally
    # close observations.
    if len(nearest) != 1:
        result["status"] = "AMBIGUOUS_ACTUAL"

        result["reason"] = "multiple_equally_close_observations"

        return finalize_reconciliation(result)

    _, alignment_error, actual = nearest[0]

    actual_value = float(actual.value)

    predicted_value = float(forecast["predicted_value"])

    signed_error = actual_value - predicted_value

    absolute_error = abs(signed_error)

    if not math.isfinite(absolute_error):
        raise ValueError("Non-finite forecast error")

    if signed_error == 0.0:
        outcome = "EXACT_MATCH"

    elif absolute_error <= absolute_tolerance:
        outcome = "WITHIN_TOLERANCE"

    else:
        outcome = "OUTSIDE_TOLERANCE"

    result.update(
        {
            "status": "RECONCILED",
            "reason": None,
            "outcome": outcome,
            "actual_value": actual_value,
            "actual_observation_id": (actual.observation.observation_id),
            "actual_observed_at": (parse_timestamp(actual.observed_at).isoformat()),
            "actual_assumed_available_at": (
                parse_timestamp(actual.assumed_available_at).isoformat()
            ),
            "alignment_error_seconds": (alignment_error),
            "signed_error": signed_error,
            "absolute_error": absolute_error,
        }
    )

    return finalize_reconciliation(result)


def reconcile_forecast_timeline(
    *,
    timeline: dict,
    replay: HistoricalReplayEngine,
    registry: SensorRegistry,
    as_of: datetime,
    tolerances: dict[
        tuple[str, str],
        float,
    ],
) -> dict:
    """Reconcile a timeline while preserving its original records."""

    as_of = parse_timestamp(as_of)

    if (
        timeline["assessment_context"] != "RETROSPECTIVE"
        or timeline["production_approval"] is not False
    ):
        raise ValueError("Retrospective timeline required")

    plan = timeline["plan"]

    original_forecasts = timeline["forecasts"]

    if timeline["total_forecasts"] != len(original_forecasts):
        raise ValueError("Forecast timeline accounting mismatch")

    if original_forecasts:
        registry_sha256 = configuration_digest(registry.config)

        if registry_sha256 != timeline["registry_sha256"]:
            raise ValueError("Reconciliation registry identity mismatch")

        snapshot = replay.snapshot(
            parse_timestamp(plan["forecast_origin"]),
            zone_ids=[timeline["zone_id"]],
        )

        if snapshot.replay_policy_sha256 != timeline["replay_policy_sha256"]:
            raise ValueError("Reconciliation replay policy mismatch")

    results = []

    seen_forecasts = set()

    for forecast in original_forecasts:
        forecast_id = forecast["forecast_id"]

        if forecast_id in seen_forecasts:
            raise ValueError("Duplicate original forecast")

        seen_forecasts.add(forecast_id)

        if (
            forecast["zone_id"] != timeline["zone_id"]
            or forecast["split_sha256"] != plan["split_sha256"]
            or parse_timestamp(forecast["forecast_origin"])
            != parse_timestamp(plan["forecast_origin"])
        ):
            raise ValueError("Forecast timeline identity mismatch")

        policy_key = (
            forecast["family"],
            forecast["unit"],
        )

        if policy_key not in tolerances:
            raise ValueError(
                f"Missing reconciliation tolerance for {policy_key[0]}/{policy_key[1]}"
            )

        result = reconcile_forecast(
            forecast=forecast,
            replay=replay,
            registry=registry,
            as_of=as_of,
            absolute_tolerance=(tolerances[policy_key]),
        )

        results.append(result)

    reconciled = [item for item in results if item["status"] == "RECONCILED"]

    errors = [item["absolute_error"] for item in reconciled]

    unique_actual_ids = {item["actual_observation_id"] for item in reconciled}

    exact_matches = sum(item["outcome"] == "EXACT_MATCH" for item in reconciled)

    within_tolerance = sum(item["outcome"] == "WITHIN_TOLERANCE" for item in reconciled)

    outside_tolerance = sum(item["outcome"] == "OUTSIDE_TOLERANCE" for item in reconciled)

    pending_count = sum(item["status"] == "PENDING" for item in results)

    return {
        "reconciliation_version": (RECONCILIATION_VERSION),
        "assessment_context": "RETROSPECTIVE",
        "alignment_policy": ALIGNMENT_POLICY,
        "zone_id": timeline["zone_id"],
        "split_sha256": plan["split_sha256"],
        "reconciled_as_of": as_of.isoformat(),
        "original_timeline_sha256": fingerprint(timeline),
        "total_forecasts": len(results),
        "reconciled_forecasts": len(reconciled),
        "pending_forecasts": pending_count,
        "other_unresolved_forecasts": (len(results) - len(reconciled) - pending_count),
        "exact_matches": exact_matches,
        "within_tolerance": within_tolerance,
        "outside_tolerance": outside_tolerance,
        "within_or_exact_count": (exact_matches + within_tolerance),
        "unique_actual_targets": len(unique_actual_ids),
        "mean_absolute_error": (fmean(errors) if errors else None),
        "reconciliations": results,
        "production_approval": False,
    }


def main() -> None:
    """Reconcile an external historical forecast timeline."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 research forecast reconciliation"))

    parser.add_argument(
        "--forecast",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--csv",
        default=DEFAULT_SOURCE,
    )

    parser.add_argument(
        "--as-of",
        type=parse_timestamp,
        required=True,
    )

    parser.add_argument(
        "--absolute-tolerance",
        type=float,
        required=True,
    )

    args = parser.parse_args()

    validate_tolerance(args.absolute_tolerance)

    timeline = json.loads(args.forecast.read_text(encoding="utf-8-sig"))

    manifest_path = args.forecast.parent / "experiment_manifest.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))

    if (
        manifest["status"] != "COMPLETED"
        or manifest["assessment_context"] != "RETROSPECTIVE"
        or manifest["production_approval"] is not False
    ):
        raise ValueError("Invalid research experiment manifest")

    if timeline["plan"]["split_sha256"] != manifest["split_sha256"]:
        raise ValueError("Forecast and manifest split mismatch")

    replay_config = build_hollin_hill_replay_config(
        origin_stride_seconds=(manifest["origin_stride_seconds"]),
    )

    research = ingest_hollin_hill_moisture(
        args.csv,
        replay_config=replay_config,
    )

    if research.ingestion.source_file_sha256 != manifest["source_file_sha256"]:
        raise ValueError("Actual observation source fingerprint mismatch")

    result = reconcile_forecast_timeline(
        timeline=timeline,
        replay=research.replay,
        registry=research.registry,
        as_of=args.as_of,
        tolerances={
            (
                "soil_moisture",
                "fraction",
            ): args.absolute_tolerance,
        },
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
