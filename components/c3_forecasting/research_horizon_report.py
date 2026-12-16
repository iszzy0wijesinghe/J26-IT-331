"""Multi-horizon research performance reporting for C3."""

from collections import defaultdict

from components.c3_forecasting.research_test_evaluator import (
    ResearchTestResult,
)


def build_research_horizon_report(
    result: ResearchTestResult,
) -> dict:
    """Summarize evaluated horizons by sensor and zone."""

    grouped = defaultdict(list)

    for evaluation in result.evaluations:
        group = evaluation.group

        key = (
            group.source_origin.value,
            group.zone_id,
            group.sensor_instance_id,
            group.family,
            group.canonical_unit,
            group.dataset_version,
            group.feature_version,
            group.registry_version,
            group.calibration_version,
            group.cross_sensor_version,
        )

        grouped[key].append(evaluation)

    sensors = []

    for key, evaluations in sorted(
        grouped.items(),
        key=lambda item: repr(item[0]),
    ):
        (
            source_origin,
            zone_id,
            sensor_id,
            family,
            unit,
            dataset_version,
            feature_version,
            registry_version,
            calibration_version,
            cross_sensor_version,
        ) = key

        evaluations.sort(key=lambda item: item.group.horizon_seconds)

        horizons = [item.group.horizon_seconds for item in evaluations]

        if len(horizons) != len(set(horizons)):
            raise ValueError("Duplicate evaluated sensor horizon")

        passed = [item.group.horizon_seconds for item in evaluations if item.passed_research_gate]

        failed = [
            item.group.horizon_seconds for item in evaluations if not item.passed_research_gate
        ]

        sensors.append(
            {
                "source_origin": source_origin,
                "zone_id": zone_id,
                "sensor_instance_id": sensor_id,
                "family": family,
                "canonical_unit": unit,
                "dataset_version": dataset_version,
                "feature_version": feature_version,
                "registry_version": registry_version,
                "calibration_version": calibration_version,
                "cross_sensor_version": cross_sensor_version,
                "evaluated_horizons_seconds": horizons,
                "passed_research_horizons_seconds": passed,
                "failed_research_horizons_seconds": failed,
                "longest_passed_horizon_seconds": (max(passed) if passed else None),
                "horizon_results": [
                    {
                        "horizon_seconds": (item.group.horizon_seconds),
                        "model_name": item.model_name,
                        "mae": item.metrics.mae,
                        "rmse": item.metrics.rmse,
                        "coverage": item.metrics.coverage,
                        "unique_targets": (item.unique_targets),
                        "improvement_percent": (item.improvement_percent),
                        "mean_alignment_error_seconds": (
                            item.mean_absolute_alignment_error_seconds
                        ),
                        "passed_research_gate": (item.passed_research_gate),
                        "rejection_reasons": list(item.rejection_reasons),
                    }
                    for item in evaluations
                ],
                "operationally_supported_horizons": [],
                "production_approval": False,
            }
        )

    return {
        "assessment_context": "RETROSPECTIVE",
        "split_sha256": result.split_sha256,
        "total_sensor_groups": len(sensors),
        "evaluated_models": result.evaluated_models,
        "passed_models": result.passed_models,
        "sensors": sensors,
        "production_approval": False,
    }
