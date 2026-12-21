"""Learn descriptive environmental thresholds from Golden DB evidence."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FiniteFloat,
    StrictInt,
    field_validator,
    model_validator,
)

from components.c3_forecasting.config import load_golden_schema
from components.c3_forecasting.golden_reader import GoldenDBReader
from components.c3_forecasting.operational_ml_training import canonical_sha256
from components.c3_forecasting.replay_features import configuration_digest
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    load_sensor_registry,
)
from database.session import create_database_engine
from shared.enums import SourceOrigin

THRESHOLD_VERSION = "environmental-threshold-learning-1.0.0"

DEFAULT_POLICY_PATH = Path(__file__).with_name("environmental_threshold_policy.json")


class EnvironmentalThresholdPolicy(BaseModel):
    """Configurable descriptive threshold-learning policy."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = Field(
        default="1.0.0",
        min_length=1,
    )

    lookback_seconds: StrictInt = Field(
        default=7776000,
        gt=0,
    )

    minimum_samples: StrictInt = Field(
        default=100,
        ge=2,
    )

    minimum_history_seconds: StrictInt = Field(
        default=604800,
        gt=0,
    )

    minimum_distinct_days: StrictInt = Field(
        default=7,
        ge=2,
    )

    maximum_latest_age_seconds: StrictInt = Field(
        default=86400,
        gt=0,
    )

    quantile_levels: tuple[FiniteFloat, ...] = (
        0.05,
        0.50,
        0.90,
        0.95,
        0.99,
    )

    allowed_recovery_provenance: tuple[str, ...] = ()

    @field_validator("quantile_levels", mode="before")
    @classmethod
    def reject_boolean_quantiles(cls, values):
        if not isinstance(values, (list, tuple)):
            raise ValueError("Quantile levels must be a sequence")

        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            raise ValueError("Quantile levels must be numeric")

        return values

    @model_validator(mode="after")
    def validate_policy(self):
        if self.minimum_history_seconds > self.lookback_seconds:
            raise ValueError("Minimum history cannot exceed the learning window")

        if self.maximum_latest_age_seconds > self.lookback_seconds:
            raise ValueError("Maximum observation age cannot exceed the learning window")

        if not self.quantile_levels:
            raise ValueError("At least one quantile is required")

        if any(not 0 < level < 1 for level in self.quantile_levels):
            raise ValueError("Quantiles must be between zero and one")

        if tuple(sorted(set(self.quantile_levels))) != self.quantile_levels:
            raise ValueError("Quantiles must be unique and increasing")

        if any(not value.strip() for value in self.allowed_recovery_provenance):
            raise ValueError("Empty provenance labels are not permitted")

        if len(set(self.allowed_recovery_provenance)) != len(self.allowed_recovery_provenance):
            raise ValueError("Duplicate provenance labels")

        return self


def load_threshold_policy(
    path: str | Path | None = None,
) -> EnvironmentalThresholdPolicy:
    """Load the configurable threshold policy."""

    policy_path = DEFAULT_POLICY_PATH if path is None else Path(path)

    return EnvironmentalThresholdPolicy.model_validate_json(
        policy_path.read_text(encoding="utf-8-sig")
    )


def utc_timestamp(value: datetime) -> datetime:
    """Require an aware timestamp and normalize it to UTC."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("A timezone-aware timestamp is required")

    return value.astimezone(UTC)


def label_value(value) -> str:
    """Convert contract enum values into their exact string labels."""

    return str(getattr(value, "value", value))


def nearest_rank_quantile(
    values: list[float],
    level: float,
) -> float:
    """Calculate an empirical nearest-rank quantile."""

    if not values:
        raise ValueError("Quantile calculation requires observations")

    if (
        isinstance(level, bool)
        or not isinstance(level, (int, float))
        or not math.isfinite(level)
        or not 0 < level < 1
    ):
        raise ValueError("Invalid quantile level")

    for value in values:
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("Invalid observation value")

    ordered = sorted(values)

    rank = math.ceil(level * len(ordered))

    return float(ordered[rank - 1])


def registered_primary_sensors(
    registry: SensorRegistry,
) -> dict:
    """Return enabled primary sensors only."""

    return {
        (sensor.zone_id, sensor.sensor_instance_id): sensor
        for sensor in registry.list_sensors(enabled_only=True)
        if sensor.backup_for_sensor_id is None
    }


def sensor_key(record) -> tuple[str, str]:
    observation = record.observation

    return (
        observation.zone_id,
        observation.sensor_instance_id,
    )


def select_historical_records(
    records,
    *,
    source_origin: SourceOrigin,
    history_start: datetime,
    as_of: datetime,
    primary_sensors: dict,
) -> tuple[dict, set, Counter]:
    """Separate histories and detect ambiguous observation identities."""

    grouped = defaultdict(list)
    counters = Counter()
    conflicting_sensors = set()

    event_index = {}
    observation_index = {}
    timestamp_index = {}

    for record in records:
        observation = record.observation

        if SourceOrigin(record.source_origin) != source_origin:
            counters["wrong_source"] += 1
            continue

        if not record.is_available_as_of(as_of):
            counters["future_or_unavailable"] += 1
            continue

        observed_at = utc_timestamp(observation.observed_at)

        if not history_start <= observed_at <= as_of:
            counters["outside_learning_window"] += 1
            continue

        key = sensor_key(record)

        if key not in primary_sensors:
            counters["unregistered_or_backup_sensor"] += 1
            continue

        if not record.event_id or not observation.golden_observation_id:
            counters["missing_identity"] += 1
            conflicting_sensors.add(key)
            continue

        timestamp_key = (*key, observed_at)

        identities = (
            (event_index, record.event_id),
            (
                observation_index,
                observation.golden_observation_id,
            ),
            (timestamp_index, timestamp_key),
        )

        duplicate = False
        conflict = False

        for index, identity in identities:
            previous = index.get(identity)

            if previous is None:
                index[identity] = record
                continue

            if previous == record:
                duplicate = True
            else:
                conflict = True

                conflicting_sensors.add(sensor_key(previous))

                conflicting_sensors.add(key)

        if conflict:
            counters["conflicting_records"] += 1
            continue

        if duplicate:
            counters["duplicate_records"] += 1
            continue

        grouped[key].append(record)

    return grouped, conflicting_sensors, counters


def normalize_eligible_record(
    record,
    *,
    registry: SensorRegistry,
    policy: EnvironmentalThresholdPolicy,
) -> tuple[dict | None, str | None]:
    """Select and normalize direct, eligible historical evidence."""

    observation = record.observation

    if observation.is_estimated:
        return None, "estimated_observation"

    if observation.c2_recovery_event_id is not None:
        return None, "recovered_observation"

    provenance = label_value(observation.recovery_provenance)

    if provenance not in policy.allowed_recovery_provenance:
        return None, "unapproved_provenance"

    if (
        isinstance(observation.value, bool)
        or not isinstance(observation.value, (float, int))
        or not math.isfinite(observation.value)
    ):
        return None, "invalid_observation_value"

    if not record.is_eligible:
        return None, "ineligible_observation"

    if not observation.c4_assessment_id or not observation.c1_assessment_id:
        return None, "missing_assessment_provenance"

    if not (observation.observed_at <= observation.available_at <= record.stored_at):
        return None, "invalid_evidence_timing"

    try:
        value = registry.normalize(
            zone_id=observation.zone_id,
            sensor_instance_id=observation.sensor_instance_id,
            device_id=observation.device_id,
            value=observation.value,
            unit=observation.unit,
        )
    except (LookupError, ValueError, TypeError):
        return None, "normalization_failed"

    if value is None or not math.isfinite(value):
        return None, "normalization_failed"

    return {
        "event_id": record.event_id,
        "golden_observation_id": (observation.golden_observation_id),
        "observed_at": utc_timestamp(observation.observed_at).isoformat(),
        "available_at": utc_timestamp(observation.available_at).isoformat(),
        "stored_at": utc_timestamp(record.stored_at).isoformat(),
        "normalized_value": float(value),
        "c4_assessment_id": str(observation.c4_assessment_id),
        "c1_assessment_id": str(observation.c1_assessment_id),
        "recovery_provenance": provenance,
    }, None


def learn_sensor_thresholds(
    *,
    sensor,
    records,
    registry: SensorRegistry,
    source_origin: SourceOrigin,
    as_of: datetime,
    policy: EnvironmentalThresholdPolicy,
    conflicting: bool = False,
    rejected_database_records: int = 0,
) -> dict:
    """Calculate descriptive quantiles for one sensor."""

    samples = []
    exclusions = Counter()

    for record in records:
        sample, issue = normalize_eligible_record(
            record,
            registry=registry,
            policy=policy,
        )

        if sample is None:
            exclusions[issue] += 1
            continue

        samples.append(sample)

    samples.sort(
        key=lambda sample: (
            datetime.fromisoformat(sample["observed_at"]),
            sample["event_id"],
        )
    )

    count = len(samples)

    first_at = None
    latest_at = None
    duration = 0.0
    latest_age = None
    distinct_days = 0

    if samples:
        first_at = datetime.fromisoformat(samples[0]["observed_at"])

        latest_at = datetime.fromisoformat(samples[-1]["observed_at"])

        duration = (latest_at - first_at).total_seconds()

        latest_age = (as_of - latest_at).total_seconds()

        distinct_days = len(
            {datetime.fromisoformat(sample["observed_at"]).date() for sample in samples}
        )

    reasons = []

    if not policy.allowed_recovery_provenance:
        reasons.append("DIRECT_PROVENANCE_NOT_CONFIGURED")

    if conflicting:
        reasons.append("CONFLICTING_EVIDENCE_IDENTITIES")

    if rejected_database_records:
        reasons.append("DATABASE_RECORD_REJECTIONS_PRESENT")

    if count < policy.minimum_samples:
        reasons.append("INSUFFICIENT_SAMPLE_COUNT")

    if duration < policy.minimum_history_seconds:
        reasons.append("INSUFFICIENT_HISTORY_DURATION")

    if distinct_days < policy.minimum_distinct_days:
        reasons.append("INSUFFICIENT_DISTINCT_DAYS")

    if latest_age is None:
        reasons.append("NO_ELIGIBLE_OBSERVATIONS")
    elif latest_age > policy.maximum_latest_age_seconds:
        reasons.append("STALE_HISTORICAL_EVIDENCE")

    thresholds = []
    minimum = None
    maximum = None

    if not reasons:
        values = [sample["normalized_value"] for sample in samples]

        minimum = min(values)
        maximum = max(values)

        thresholds = [
            {
                "quantile": level,
                "value": nearest_rank_quantile(
                    values,
                    level,
                ),
            }
            for level in policy.quantile_levels
        ]

    family = registry.get_family(sensor.family)

    row = {
        "source_origin": source_origin.value,
        "zone_id": sensor.zone_id,
        "sensor_instance_id": sensor.sensor_instance_id,
        "device_id": sensor.device_id,
        "family": sensor.family,
        "canonical_unit": family.canonical_unit,
        "calibration_version": sensor.calibration_version,
        "registry_version": registry.version,
        "status": ("DESCRIPTIVE_THRESHOLDS_AVAILABLE" if thresholds else "THRESHOLDS_UNAVAILABLE"),
        "input_record_count": len(records),
        "eligible_sample_count": count,
        "excluded_sample_count": sum(exclusions.values()),
        "exclusion_reasons": dict(sorted(exclusions.items())),
        "first_observed_at": (first_at.isoformat() if first_at is not None else None),
        "latest_observed_at": (latest_at.isoformat() if latest_at is not None else None),
        "history_duration_seconds": duration,
        "latest_observation_age_seconds": latest_age,
        "distinct_observation_days": distinct_days,
        "minimum_observed_value": minimum,
        "maximum_observed_value": maximum,
        "constant_history": (minimum is not None and minimum == maximum),
        "thresholds": thresholds,
        "unavailability_reasons": reasons,
        "evidence_sha256": canonical_sha256(samples),
        "thresholds_learned": bool(thresholds),
        "reporting_schedule_coverage_verified": False,
        "historical_calibration_continuity_verified": False,
        "landslide_thresholds_validated": False,
        "risk_classification_authorized": False,
        "production_approval": False,
    }

    row["sensor_threshold_sha256"] = canonical_sha256(row)

    return row


def build_environmental_threshold_report(
    *,
    records,
    registry: SensorRegistry,
    source_origin: str | SourceOrigin,
    as_of: datetime,
    policy: EnvironmentalThresholdPolicy,
    rejected_database_records: int = 0,
    database_read_performed: bool = False,
    golden_schema_sha256: str | None = None,
) -> dict:
    """Learn independent descriptive thresholds for each primary sensor."""

    origin = SourceOrigin(source_origin)

    as_of = utc_timestamp(as_of)

    if (
        isinstance(rejected_database_records, bool)
        or not isinstance(rejected_database_records, int)
        or rejected_database_records < 0
    ):
        raise ValueError("Invalid rejected database record count")

    history_start = as_of - timedelta(seconds=policy.lookback_seconds)

    records = list(records)

    sensors = registered_primary_sensors(registry)

    histories, conflicts, exclusions = select_historical_records(
        records,
        source_origin=origin,
        history_start=history_start,
        as_of=as_of,
        primary_sensors=sensors,
    )

    rows = []

    for key, sensor in sorted(sensors.items()):
        rows.append(
            learn_sensor_thresholds(
                sensor=sensor,
                records=histories.get(key, []),
                registry=registry,
                source_origin=origin,
                as_of=as_of,
                policy=policy,
                conflicting=key in conflicts,
                rejected_database_records=(rejected_database_records),
            )
        )

    learned_count = sum(row["thresholds_learned"] for row in rows)

    if not sensors:
        status = "NO_REGISTERED_PRIMARY_SENSORS"

    elif not policy.allowed_recovery_provenance:
        status = "DIRECT_PROVENANCE_NOT_CONFIGURED"

    elif learned_count == 0:
        status = "NO_ELIGIBLE_THRESHOLD_GROUPS"

    elif learned_count < len(sensors):
        status = "PARTIAL_DESCRIPTIVE_THRESHOLDS"

    else:
        status = "DESCRIPTIVE_THRESHOLDS_AVAILABLE"

    report = {
        "threshold_version": THRESHOLD_VERSION,
        "status": status,
        "source_origin": origin.value,
        "learned_as_of": as_of.isoformat(),
        "history_start": history_start.isoformat(),
        "registry_sha256": configuration_digest(registry.config),
        "golden_schema_sha256": golden_schema_sha256,
        "policy": policy.model_dump(mode="json"),
        "method": "EMPIRICAL_NEAREST_RANK_QUANTILE",
        "database_read_performed": (database_read_performed),
        "input_record_count": len(records),
        "rejected_database_record_count": (rejected_database_records),
        "registered_primary_sensor_count": (len(sensors)),
        "learned_sensor_count": learned_count,
        "unavailable_sensor_count": (len(sensors) - learned_count),
        "conflicting_sensor_count": len(conflicts),
        "total_eligible_sample_count": sum(row["eligible_sample_count"] for row in rows),
        "record_exclusions": dict(sorted(exclusions.items())),
        "sensors": rows,
        "environmental_thresholds_learned": (learned_count > 0),
        "dynamic_threshold_learning_enabled": True,
        "descriptive_environmental_thresholds_only": True,
        "rainfall_aggregation_performed": False,
        "rainfall_warning_thresholds_validated": False,
        "historical_calibration_continuity_verified": False,
        "landslide_outcomes_used": False,
        "landslide_risk_thresholds_learned": False,
        "risk_classification_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["threshold_report_sha256"] = canonical_sha256(report)

    return report


def learn_from_golden_database(
    *,
    source_origin: str | SourceOrigin,
    registry: SensorRegistry,
    golden_schema,
    policy: EnvironmentalThresholdPolicy,
    as_of: datetime,
) -> dict:
    """Read Golden DB without modifying upstream observations."""

    origin = SourceOrigin(source_origin)

    as_of = utc_timestamp(as_of)

    primary = registered_primary_sensors(registry)

    records = []
    rejected_count = 0
    database_read_performed = False

    if primary:
        engine = create_database_engine()

        try:
            reader = GoldenDBReader(
                engine,
                config=golden_schema,
            )

            history_start = as_of - timedelta(seconds=policy.lookback_seconds)

            result = reader.read(
                as_of=as_of,
                source_origins=[origin],
                zone_ids=sorted({key[0] for key in primary}),
                sensor_instance_ids=sorted({key[1] for key in primary}),
                start_time=history_start,
                end_time=as_of,
            )

            records = result.records

            rejected_count = len(result.rejected_records)

            database_read_performed = True

        finally:
            engine.dispose()

    return build_environmental_threshold_report(
        records=records,
        registry=registry,
        source_origin=origin,
        as_of=as_of,
        policy=policy,
        rejected_database_records=rejected_count,
        database_read_performed=database_read_performed,
        golden_schema_sha256=configuration_digest(golden_schema),
    )


def main() -> None:
    """Generate a versioned local environmental threshold report."""

    parser = argparse.ArgumentParser(
        description=("Learn descriptive environmental thresholds from Golden DB observations.")
    )

    parser.add_argument(
        "--source-origin",
        required=True,
        choices=[origin.value for origin in SourceOrigin],
    )

    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--golden-schema",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--policy",
        type=Path,
        default=None,
    )

    parser.add_argument(
        "--as-of",
        default=None,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    policy = load_threshold_policy(args.policy)

    registry = SensorRegistry(load_sensor_registry(args.registry))

    golden_schema = load_golden_schema(args.golden_schema)

    as_of = (
        datetime.now(UTC)
        if args.as_of is None
        else utc_timestamp(datetime.fromisoformat(args.as_of))
    )

    report = learn_from_golden_database(
        source_origin=args.source_origin,
        registry=registry,
        golden_schema=golden_schema,
        policy=policy,
        as_of=as_of,
    )

    payload = json.dumps(
        report,
        indent=4,
        ensure_ascii=False,
        allow_nan=False,
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
        "x",
        encoding="utf-8",
    ) as stream:
        stream.write(payload)
        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "sensors"}

    print(
        json.dumps(
            summary,
            indent=4,
            ensure_ascii=False,
        )
    )

    print(f"Environmental threshold report: {args.output}")


if __name__ == "__main__":
    main()
