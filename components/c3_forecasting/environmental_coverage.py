"""Environmental timeline coverage auditing for GeoNex C3."""

import argparse
import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from components.c3_forecasting.hollin_hill_environment import (
    ENVIRONMENT_VERSION,
    EnvironmentalSourceAssumptions,
    HollinHillEnvironmentalData,
    ingest_hollin_hill_environment,
)

COVERAGE_VERSION = "environmental-coverage-1.0.0"

UTC_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

DEFAULT_COMMON_INTERVAL_SECONDS = 1800

DEFAULT_MAXIMUM_SLOTS = 1000000


def validate_positive_integer(
    value: int,
    name: str,
) -> None:

    if type(value) is not int or value <= 0:

        raise ValueError(
            f"{name} must be a positive integer"
        )


def normalize_timestamp(
    value: datetime,
) -> datetime:

    if not isinstance(value, datetime):

        raise ValueError("Timestamp must be a datetime")

    if value.tzinfo is None or value.utcoffset() is None:

        raise ValueError("Timestamp must be timezone-aware")

    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class CoveragePoint:

    observed_at: datetime

    eligible: bool

    def __post_init__(self) -> None:

        normalize_timestamp(self.observed_at)

        if type(self.eligible) is not bool:

            raise ValueError("Eligibility must be boolean")


@dataclass(frozen=True, slots=True)
class CoverageSeries:

    zone_id: str

    sensor_instance_id: str

    family: str

    unit: str

    interval_seconds: int

    points: tuple[CoveragePoint, ...]

    def __post_init__(self) -> None:

        for value in (
            self.zone_id,
            self.sensor_instance_id,
            self.family,
            self.unit,
        ):

            if not isinstance(value, str) or not value.strip():

                raise ValueError(
                    "Sensor identity fields cannot be empty"
                )

        validate_positive_integer(
            self.interval_seconds,
            "Sensor interval",
        )

        if not self.points:

            raise ValueError(
                "Coverage series cannot be empty"
            )

    @property
    def first_observation(self) -> datetime:

        return min(
            normalize_timestamp(point.observed_at)
            for point in self.points
        )

    @property
    def last_observation(self) -> datetime:

        return max(
            normalize_timestamp(point.observed_at)
            for point in self.points
        )

    @property
    def key(self) -> tuple[str, str]:

        return (
            self.zone_id,
            self.sensor_instance_id,
        )


def generate_grid(
    *,
    start: datetime,
    end: datetime,
    interval_seconds: int,
    maximum_slots: int = DEFAULT_MAXIMUM_SLOTS,
) -> tuple[datetime, ...]:
    """Generate exact UTC-aligned slots inside inclusive bounds."""

    start = normalize_timestamp(start)

    end = normalize_timestamp(end)

    validate_positive_integer(
        interval_seconds,
        "Grid interval",
    )

    validate_positive_integer(
        maximum_slots,
        "Maximum slots",
    )

    if end < start:

        raise ValueError("Invalid coverage window")

    step = timedelta(
        seconds=interval_seconds
    )

    quotient, remainder = divmod(
        start - UTC_EPOCH,
        step,
    )

    if remainder:

        quotient += 1

    first = UTC_EPOCH + quotient * step

    if first > end:

        return ()

    count = (end - first) // step + 1

    if count > maximum_slots:

        raise ValueError(
            "Coverage grid exceeds maximum slot budget"
        )

    return tuple(
        first + index * step
        for index in range(count)
    )


@dataclass(frozen=True, slots=True)
class CoverageIndex:

    observed: frozenset[datetime]

    eligible: frozenset[datetime]

    duplicate_timestamps: frozenset[datetime]

    record_counts: dict[datetime, int]


def build_coverage_index(
    series: CoverageSeries,
) -> CoverageIndex:
    """Quarantine repeated sensor timestamps."""

    groups: dict[datetime, list[bool]] = defaultdict(list)

    for point in series.points:

        timestamp = normalize_timestamp(
            point.observed_at
        )

        groups[timestamp].append(
            point.eligible
        )

    observed = frozenset(groups)

    eligible = frozenset(
        timestamp
        for timestamp, statuses in groups.items()
        if len(statuses) == 1 and statuses[0]
    )

    duplicates = frozenset(
        timestamp
        for timestamp, statuses in groups.items()
        if len(statuses) > 1
    )

    return CoverageIndex(
        observed=observed,
        eligible=eligible,
        duplicate_timestamps=duplicates,
        record_counts={
            timestamp: len(statuses)
            for timestamp, statuses in groups.items()
        },
    )


def coverage_fraction(
    numerator: int,
    denominator: int,
) -> float | None:

    if denominator == 0:

        return None

    return numerator / denominator


def longest_eligible_run(
    slots: tuple[datetime, ...],
    eligible: frozenset[datetime],
    interval_seconds: int,
) -> dict:
    """Find the longest consecutive run of eligible grid points."""

    validate_positive_integer(
        interval_seconds,
        "Run interval",
    )

    step = timedelta(
        seconds=interval_seconds
    )

    best_count = 0

    best_start = None

    best_end = None

    current_count = 0

    current_start = None

    previous_slot = None

    for slot in slots:

        if previous_slot is not None:

            if slot <= previous_slot:

                raise ValueError(
                    "Coverage slots must be chronological"
                )

            if slot - previous_slot != step:

                current_start = None

                current_count = 0

        previous_slot = slot

        if slot not in eligible:

            current_start = None

            current_count = 0

            continue

        if current_start is None:

            current_start = slot

        current_count += 1

        if current_count > best_count:

            best_count = current_count

            best_start = current_start

            best_end = slot

    return {
        "slot_count": best_count,
        "first_slot": (
            best_start.isoformat()
            if best_start is not None
            else None
        ),
        "last_slot": (
            best_end.isoformat()
            if best_end is not None
            else None
        ),
        "elapsed_seconds": (
            max(0, best_count - 1)
            * interval_seconds
        ),
    }


def audit_sensor_grid(
    *,
    series: CoverageSeries,
    index: CoverageIndex,
    start: datetime,
    end: datetime,
    interval_seconds: int,
    maximum_slots: int = DEFAULT_MAXIMUM_SLOTS,
) -> dict:
    """Audit exact expected, observed and eligible slots."""

    start = normalize_timestamp(start)

    end = normalize_timestamp(end)

    slots = generate_grid(
        start=start,
        end=end,
        interval_seconds=interval_seconds,
        maximum_slots=maximum_slots,
    )

    slot_set = frozenset(slots)

    observed_slots = slot_set & index.observed

    eligible_slots = slot_set & index.eligible

    absent_slots = slot_set - index.observed

    unavailable_slots = (
        observed_slots - eligible_slots
    )

    duplicate_slots = (
        slot_set & index.duplicate_timestamps
    )

    expected_count = len(slots)

    return {
        "zone_id": series.zone_id,
        "sensor_instance_id": series.sensor_instance_id,
        "family": series.family,
        "unit": series.unit,
        "window_start": start.isoformat(),
        "window_end_inclusive": end.isoformat(),
        "grid_interval_seconds": interval_seconds,
        "expected_slots": expected_count,
        "observed_slots": len(observed_slots),
        "eligible_slots": len(eligible_slots),
        "absent_slots": len(absent_slots),
        "unavailable_slots": len(unavailable_slots),
        "duplicate_slots": len(duplicate_slots),
        "observed_coverage": coverage_fraction(
            len(observed_slots),
            expected_count,
        ),
        "eligible_coverage": coverage_fraction(
            len(eligible_slots),
            expected_count,
        ),
        "longest_eligible_run": longest_eligible_run(
            slots,
            eligible_slots,
            interval_seconds,
        ),
    }


def audit_native_sensor(
    series: CoverageSeries,
    *,
    maximum_slots: int = DEFAULT_MAXIMUM_SLOTS,
) -> dict:
    """Audit the full observed span at the native sensor interval."""

    index = build_coverage_index(series)

    start = series.first_observation

    end = series.last_observation

    result = audit_sensor_grid(
        series=series,
        index=index,
        start=start,
        end=end,
        interval_seconds=series.interval_seconds,
        maximum_slots=maximum_slots,
    )

    step = timedelta(
        seconds=series.interval_seconds
    )

    off_grid = {
        timestamp
        for timestamp in index.observed
        if (timestamp - UTC_EPOCH) % step
    }

    result.update(
        {
            "total_ingested_records": len(series.points),
            "unique_observed_timestamps": len(
                index.observed
            ),
            "duplicate_timestamp_count": len(
                index.duplicate_timestamps
            ),
            "off_grid_timestamp_count": len(off_grid),
            "off_grid_record_count": sum(
                index.record_counts[timestamp]
                for timestamp in off_grid
            ),
        }
    )

    return result


def select_series(
    series: tuple[CoverageSeries, ...],
    sensor_ids: tuple[str, ...] | None = None,
) -> tuple[CoverageSeries, ...]:

    if not series:

        raise ValueError(
            "No environmental sensor series supplied"
        )

    keys = [
        item.key
        for item in series
    ]

    if len(set(keys)) != len(keys):

        raise ValueError(
            "Duplicate environmental sensor series"
        )

    if sensor_ids is None:

        selected = series

    else:

        if not sensor_ids:

            raise ValueError("Empty sensor selection")

        if len(set(sensor_ids)) != len(sensor_ids):

            raise ValueError(
                "Duplicate requested sensor IDs"
            )

        selected_items = []

        for sensor_id in sensor_ids:

            matches = [
                item
                for item in series
                if item.sensor_instance_id == sensor_id
            ]

            if not matches:

                raise ValueError(
                    f"Unknown sensor: {sensor_id}"
                )

            if len(matches) != 1:

                raise ValueError(
                    f"Ambiguous sensor ID: {sensor_id}"
                )

            selected_items.append(matches[0])

        selected = tuple(selected_items)

    return tuple(
        sorted(
            selected,
            key=lambda item: item.key,
        )
    )


def audit_environmental_coverage(
    series: tuple[CoverageSeries, ...],
    *,
    common_interval_seconds: int = (
        DEFAULT_COMMON_INTERVAL_SECONDS
    ),
    sensor_ids: tuple[str, ...] | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    maximum_slots: int = DEFAULT_MAXIMUM_SLOTS,
) -> dict:
    """Audit native and simultaneous environmental data coverage."""

    validate_positive_integer(
        common_interval_seconds,
        "Common interval",
    )

    validate_positive_integer(
        maximum_slots,
        "Maximum slots",
    )

    selected = select_series(
        series,
        sensor_ids,
    )

    for item in selected:

        if common_interval_seconds % item.interval_seconds:

            raise ValueError(
                "Common interval must be a multiple of "
                "every selected sensor interval"
            )

    source_overlap_start = max(
        item.first_observation
        for item in selected
    )

    source_overlap_end = min(
        item.last_observation
        for item in selected
    )

    if source_overlap_end < source_overlap_start:

        raise ValueError(
            "No shared timestamp span"
        )

    if start is None:

        start = source_overlap_start

    else:

        start = normalize_timestamp(start)

        if start < source_overlap_start:

            raise ValueError(
                "Requested start is outside shared span"
            )

    if end is None:

        end = source_overlap_end

    else:

        end = normalize_timestamp(end)

        if end > source_overlap_end:

            raise ValueError(
                "Requested end is outside shared span"
            )

    slots = generate_grid(
        start=start,
        end=end,
        interval_seconds=common_interval_seconds,
        maximum_slots=maximum_slots,
    )

    if not slots:

        raise ValueError(
            "Shared window contains no common grid slots"
        )

    slot_set = frozenset(slots)

    indexes = {
        item.key: build_coverage_index(item)
        for item in selected
    }

    jointly_eligible = set(slot_set)

    availability_counts: Counter = Counter()

    common_sensor_reports = []

    for item in selected:

        index = indexes[item.key]

        eligible = slot_set & index.eligible

        jointly_eligible.intersection_update(
            eligible
        )

        availability_counts.update(eligible)

        common_sensor_reports.append(
            audit_sensor_grid(
                series=item,
                index=index,
                start=start,
                end=end,
                interval_seconds=common_interval_seconds,
                maximum_slots=maximum_slots,
            )
        )

    total_slots = len(slots)

    all_sensor_slots = len(jointly_eligible)

    any_sensor_slots = len(availability_counts)

    partial_sensor_slots = (
        any_sensor_slots - all_sensor_slots
    )

    no_sensor_slots = (
        total_slots - any_sensor_slots
    )

    availability_distribution = Counter(
        availability_counts.get(slot, 0)
        for slot in slots
    )

    native_reports = [
        audit_native_sensor(
            item,
            maximum_slots=maximum_slots,
        )
        for item in selected
    ]

    return {
        "coverage_version": COVERAGE_VERSION,
        "assessment_context": "RETROSPECTIVE",
        "data_purpose": "RESEARCH",
        "alignment_policy": "EXACT_UTC_GRID",
        "grid_anchor": UTC_EPOCH.isoformat(),
        "selected_sensor_count": len(selected),
        "selected_family_count": len(
            {
                item.family
                for item in selected
            }
        ),
        "source_overlap_start": (
            source_overlap_start.isoformat()
        ),
        "source_overlap_end": (
            source_overlap_end.isoformat()
        ),
        "analysis_start": start.isoformat(),
        "analysis_end_inclusive": end.isoformat(),
        "common_interval_seconds": common_interval_seconds,
        "expected_common_slots": total_slots,
        "all_sensors_eligible_slots": all_sensor_slots,
        "partial_sensors_eligible_slots": partial_sensor_slots,
        "no_sensors_eligible_slots": no_sensor_slots,
        "joint_eligible_coverage": coverage_fraction(
            all_sensor_slots,
            total_slots,
        ),
        "availability_distribution": [
            {
                "eligible_sensor_count": count,
                "slot_count": availability_distribution.get(
                    count,
                    0,
                ),
            }
            for count in range(
                len(selected) + 1
            )
        ],
        "longest_joint_eligible_run": longest_eligible_run(
            slots,
            frozenset(jointly_eligible),
            common_interval_seconds,
        ),
        "native_sensor_coverage": native_reports,
        "common_sensor_coverage": common_sensor_reports,
        "interpolation_performed": False,
        "missing_values_replaced": False,
        "spatial_mapping_verified": False,
        "source_metadata_verified": False,
        "model_training_authorized": False,
        "production_approval": False,
    }


def build_environment_series(
    environment: HollinHillEnvironmentalData,
) -> tuple[CoverageSeries, ...]:
    """Adapt existing external evidence without altering observations."""

    groups = defaultdict(list)

    for ingestion in environment.ingestions:

        for observation in ingestion.observations:

            key = (
                observation.zone_id,
                observation.sensor_instance_id,
            )

            groups[key].append(observation)

    series = []

    for key, observations in groups.items():

        zone_id, sensor_id = key

        sensor = environment.registry.get_sensor(
            zone_id,
            sensor_id,
        )

        family = environment.registry.get_family(
            sensor.family
        )

        series.append(
            CoverageSeries(
                zone_id=zone_id,
                sensor_instance_id=sensor_id,
                family=sensor.family,
                unit=family.canonical_unit,
                interval_seconds=sensor.interval_seconds,
                points=tuple(
                    CoveragePoint(
                        observed_at=observation.observed_at,
                        eligible=(
                            observation.is_eligible_for_research
                        ),
                    )
                    for observation in observations
                ),
            )
        )

    return select_series(tuple(series))


def load_environment_from_report(
    *,
    report_path: str | Path,
    moisture_path: str | Path,
    rainfall_path: str | Path,
    tilt_path: str | Path,
) -> HollinHillEnvironmentalData:
    """Reconstruct the previously identified research environment."""

    report = json.loads(
        Path(report_path).read_text(
            encoding="utf-8-sig"
        )
    )

    if report.get("environment_version") != ENVIRONMENT_VERSION:

        raise ValueError(
            "Unsupported environmental report version"
        )

    if report.get("data_purpose") != "RESEARCH":

        raise ValueError(
            "Only research environment reports are supported"
        )

    data = report["source_assumptions"]

    assumptions = EnvironmentalSourceAssumptions(
        rainfall_kind=data["rainfall_kind"],
        rainfall_unit=data["rainfall_unit"],
        tilt_unit=data["tilt_unit"],
        rainfall_timezone=data["rainfall_timezone"],
        tilt_timezone=data["tilt_timezone"],
        rainfall_timestamp_is_interval_end=data[
            "rainfall_timestamp_is_interval_end"
        ],
        acknowledge_provisional_metadata=True,
    )

    hashes = report["research_metadata"][
        "source_file_sha256"
    ]

    environment = ingest_hollin_hill_environment(
        moisture_path=moisture_path,
        rainfall_path=rainfall_path,
        tilt_path=tilt_path,
        assumptions=assumptions,
        expected_moisture_sha256=hashes["moisture"],
        expected_rainfall_sha256=hashes["rainfall"],
        expected_tilt_sha256=hashes["tilt"],
    )

    reconstructed = {
        "moisture": environment.moisture,
        "rainfall": environment.rainfall,
        "tilt": environment.tilt,
    }

    for source_name, ingestion in reconstructed.items():

        recorded = report["sources"][source_name][
            "ingestion"
        ]

        if ingestion.mapping_sha256 != recorded["mapping_sha256"]:

            raise ValueError(
                f"Source mapping mismatch: {source_name}"
            )

        if ingestion.registry_sha256 != recorded["registry_sha256"]:

            raise ValueError(
                f"Sensor registry mismatch: {source_name}"
            )

    return environment


def main() -> None:

    parser = argparse.ArgumentParser(
        description="Audit real environmental timeline coverage"
    )

    parser.add_argument(
        "--ingestion-report",
        required=True,
    )

    parser.add_argument(
        "--moisture",
        required=True,
    )

    parser.add_argument(
        "--rainfall",
        required=True,
    )

    parser.add_argument(
        "--tilt",
        required=True,
    )

    parser.add_argument(
        "--common-interval",
        type=int,
        default=DEFAULT_COMMON_INTERVAL_SECONDS,
    )

    parser.add_argument(
        "--sensor",
        action="append",
    )

    parser.add_argument(
        "--start",
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--end",
        type=datetime.fromisoformat,
    )

    parser.add_argument(
        "--maximum-slots",
        type=int,
        default=DEFAULT_MAXIMUM_SLOTS,
    )

    parser.add_argument(
        "--output",
        default=(
            "experiments/c3/research_runs/"
            "hh_environment_coverage.json"
        ),
    )

    args = parser.parse_args()

    environment = load_environment_from_report(
        report_path=args.ingestion_report,
        moisture_path=args.moisture,
        rainfall_path=args.rainfall,
        tilt_path=args.tilt,
    )

    report = audit_environmental_coverage(
        build_environment_series(environment),
        common_interval_seconds=args.common_interval,
        sensor_ids=(
            tuple(args.sensor)
            if args.sensor is not None
            else None
        ),
        start=args.start,
        end=args.end,
        maximum_slots=args.maximum_slots,
    )

    report["source_file_sha256"] = environment.metadata[
        "source_file_sha256"
    ]

    report["source_assumptions"] = (
        environment.assumptions.summary()
    )

    output_path = Path(args.output)

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    output = json.dumps(
        report,
        indent=4,
        allow_nan=False,
    )

    output_path.write_text(
        output + "\n",
        encoding="utf-8",
    )

    print(output)

    print("Environmental coverage report:", output_path)


if __name__ == "__main__":
    main()