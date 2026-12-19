"""Adaptive environmental reference thresholds for GeoNex C3."""

import argparse
import gzip
import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

THRESHOLD_VERSION = "adaptive-environmental-thresholds-1.0.0"

SECONDS_PER_DAY = 86400


def parse_timestamp(value: str | datetime) -> datetime:
    """Require timezone-aware timestamps."""

    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))

    if not isinstance(value, datetime):
        raise ValueError("Invalid timestamp")

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timezone-aware timestamp required")

    return value.astimezone(UTC)


def positive_integer(value: Any, name: str) -> int:
    """Validate positive integers."""

    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")

    return value


def finite_number(value: Any, name: str) -> float:
    """Validate finite numeric measurements."""

    if isinstance(value, bool) or not isinstance(
        value,
        (int, float),
    ):
        raise ValueError(f"{name} must be numeric")

    result = float(value)

    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite")

    return result


def required_text(value: Any, name: str) -> str:
    """Validate text identifiers."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")

    return value


@dataclass(frozen=True)
class AdaptiveThresholdConfig:
    """Configurable research reference policy."""

    lookback_days: int = 90

    minimum_observations: int = 100

    minimum_observed_days: int = 14

    minimum_distinct_values: int = 3

    maximum_latest_age_days: int = 7

    lower_tail_quantile: float = 0.05

    lower_typical_quantile: float = 0.25

    upper_typical_quantile: float = 0.75

    upper_tail_quantile: float = 0.95

    def __post_init__(self):
        positive_integer(
            self.lookback_days,
            "Lookback days",
        )

        positive_integer(
            self.minimum_observations,
            "Minimum observations",
        )

        positive_integer(
            self.minimum_observed_days,
            "Minimum observed days",
        )

        positive_integer(
            self.minimum_distinct_values,
            "Minimum distinct values",
        )

        positive_integer(
            self.maximum_latest_age_days,
            "Maximum latest age",
        )

        if self.minimum_observed_days > (self.lookback_days + 1):
            raise ValueError("Minimum observed days exceed reference window")

        if self.maximum_latest_age_days > self.lookback_days:
            raise ValueError("Maximum latest age exceeds reference window")

        quantiles = [
            finite_number(
                self.lower_tail_quantile,
                "Lower tail quantile",
            ),
            finite_number(
                self.lower_typical_quantile,
                "Lower typical quantile",
            ),
            finite_number(
                self.upper_typical_quantile,
                "Upper typical quantile",
            ),
            finite_number(
                self.upper_tail_quantile,
                "Upper tail quantile",
            ),
        ]

        if not (0.0 < quantiles[0] < quantiles[1] < quantiles[2] < quantiles[3] < 1.0):
            raise ValueError("Reference quantiles must be strictly ordered")


def calculate_quantile(
    values: list[float],
    probability: float,
) -> float:
    """Calculate a linearly interpolated empirical quantile."""

    if not values:
        raise ValueError("Cannot calculate an empty quantile")

    probability = finite_number(
        probability,
        "Quantile probability",
    )

    if not 0.0 <= probability <= 1.0:
        raise ValueError("Quantile probability must be between zero and one")

    ordered = sorted(finite_number(value, "Observation value") for value in values)

    position = (len(ordered) - 1) * probability

    lower_index = math.floor(position)
    upper_index = math.ceil(position)

    if lower_index == upper_index:
        return ordered[lower_index]

    fraction = position - lower_index

    result = ordered[lower_index] + (ordered[upper_index] - ordered[lower_index]) * fraction

    return finite_number(
        result,
        "Calculated quantile",
    )


def sensor_key(record: dict[str, Any]) -> tuple[str, str, str]:
    """Keep research sources, zones and sensors independent."""

    return (
        required_text(
            record["source_id"],
            "Source ID",
        ),
        required_text(
            record["zone_id"],
            "Zone ID",
        ),
        required_text(
            record["sensor_instance_id"],
            "Sensor ID",
        ),
    )


def validate_physical_value(
    *,
    family: str,
    unit: str,
    value: float,
) -> None:
    """Apply limited structural checks to known canonical units."""

    if family == "soil_moisture" and unit == "fraction":
        if not 0.0 <= value <= 1.0:
            raise ValueError("Soil moisture fraction is outside physical range")

    if family == "rainfall_amount" and unit == "mm" and value < 0.0:
        raise ValueError("Rainfall amount cannot be negative")


def build_threshold_report(
    records,
    *,
    as_of: str | datetime,
    config: AdaptiveThresholdConfig | None = None,
    reference_start_exclusive: str | datetime | None = None,
) -> dict[str, Any]:
    """Build separate rolling empirical reference profiles."""

    if config is None:
        config = AdaptiveThresholdConfig()

    cutoff = parse_timestamp(as_of)

    window_start = cutoff - timedelta(days=config.lookback_days)

    reference_boundary = (
        parse_timestamp(reference_start_exclusive)
        if reference_start_exclusive is not None
        else None
    )

    if reference_boundary is not None and reference_boundary >= cutoff:
        raise ValueError("Reference boundary must precede as-of timestamp")

    identities = {}

    observations = defaultdict(dict)

    seen_observation_ids = {}

    counts = defaultdict(lambda: defaultdict(int))

    total_input_records = 0

    for record in records:
        total_input_records += 1

        if record.get("data_purpose") != "RESEARCH":
            raise ValueError("Only research reference records are accepted")

        partition = record.get("partition")

        if partition not in {"TRAIN", "REFERENCE"}:
            raise ValueError("Only TRAIN or separate REFERENCE evidence allowed")

        key = sensor_key(record)

        family = required_text(
            record["family"],
            "Sensor family",
        )

        unit = required_text(
            record["canonical_unit"],
            "Canonical unit",
        )

        identity = (family, unit)

        if key in identities and identities[key] != identity:
            raise ValueError("Conflicting sensor identity")

        identities[key] = identity

        observed_at = parse_timestamp(record["observed_at"])

        available_at = parse_timestamp(record["available_at"])

        if available_at < observed_at:
            raise ValueError("Observation availability precedes measurement")

        if partition == "REFERENCE":
            if reference_boundary is None:
                raise ValueError("Separate reference boundary is required")

            if observed_at <= reference_boundary:
                raise ValueError("Reference observation overlaps excluded history")

        if observed_at > cutoff or available_at > cutoff:
            counts[key]["future_excluded"] += 1
            continue

        if observed_at < window_start:
            counts[key]["outside_window"] += 1
            continue

        if record.get("eligible_reference") is not True:
            counts[key]["ineligible_excluded"] += 1
            continue

        if record.get("is_estimated") is not False:
            counts[key]["estimated_excluded"] += 1
            continue

        if record.get("value") is None:
            counts[key]["missing_excluded"] += 1
            continue

        value = finite_number(
            record["value"],
            "Environmental observation",
        )

        validate_physical_value(
            family=family,
            unit=unit,
            value=value,
        )

        observation_id = required_text(
            record.get("observation_id"),
            "Observation ID",
        )

        id_key = (key, observation_id)

        observation_identity = (
            observed_at,
            available_at,
            value,
        )

        if id_key in seen_observation_ids:
            if seen_observation_ids[id_key] != (observation_identity):
                raise ValueError("Conflicting observation identifier")

            counts[key]["duplicates_excluded"] += 1
            continue

        seen_observation_ids[id_key] = observation_identity

        existing = observations[key].get(observed_at)

        if existing is not None:
            if existing["value"] != value:
                raise ValueError("Conflicting observations at same timestamp")

            counts[key]["duplicates_excluded"] += 1
            continue

        observations[key][observed_at] = {
            "value": value,
            "available_at": available_at,
        }

    profiles = []

    for key in sorted(identities):
        source_id, zone_id, sensor_id = key

        family, unit = identities[key]

        sensor_observations = observations[key]

        timestamps = sorted(sensor_observations)

        values = [sensor_observations[timestamp]["value"] for timestamp in timestamps]

        observed_days = {timestamp.date() for timestamp in timestamps}

        distinct_values = len(set(values))

        latest = timestamps[-1] if timestamps else None

        age_seconds = (cutoff - latest).total_seconds() if latest is not None else None

        thresholds = None
        tied_thresholds = False

        if not values:
            status = "NO_REFERENCE_DATA"

        elif len(values) < config.minimum_observations:
            status = "INSUFFICIENT_OBSERVATIONS"

        elif len(observed_days) < (config.minimum_observed_days):
            status = "INSUFFICIENT_OBSERVED_DAYS"

        elif distinct_values < config.minimum_distinct_values:
            status = "INSUFFICIENT_VALUE_VARIATION"

        elif age_seconds > (config.maximum_latest_age_days * SECONDS_PER_DAY):
            status = "STALE_REFERENCE"

        else:
            thresholds = {
                "lower_tail": calculate_quantile(
                    values,
                    config.lower_tail_quantile,
                ),
                "lower_typical": calculate_quantile(
                    values,
                    config.lower_typical_quantile,
                ),
                "upper_typical": calculate_quantile(
                    values,
                    config.upper_typical_quantile,
                ),
                "upper_tail": calculate_quantile(
                    values,
                    config.upper_tail_quantile,
                ),
            }

            tied_thresholds = len(set(thresholds.values())) < len(thresholds)

            status = "RESEARCH_REFERENCE_AVAILABLE"

        profiles.append(
            {
                "source_id": source_id,
                "zone_id": zone_id,
                "sensor_instance_id": sensor_id,
                "family": family,
                "canonical_unit": unit,
                "as_of": cutoff.isoformat(),
                "window_start": window_start.isoformat(),
                "threshold_status": status,
                "thresholds": thresholds,
                "tied_thresholds": tied_thresholds,
                "reference_observations": len(values),
                "unique_observed_days": len(observed_days),
                "distinct_values": distinct_values,
                "latest_observed_at": (latest.isoformat() if latest is not None else None),
                "latest_age_seconds": age_seconds,
                "reference_minimum": (min(values) if values else None),
                "reference_maximum": (max(values) if values else None),
                "reference_median": (calculate_quantile(values, 0.50) if values else None),
                "future_excluded": counts[key]["future_excluded"],
                "outside_window": counts[key]["outside_window"],
                "ineligible_excluded": counts[key]["ineligible_excluded"],
                "estimated_excluded": counts[key]["estimated_excluded"],
                "missing_excluded": counts[key]["missing_excluded"],
                "duplicates_excluded": counts[key]["duplicates_excluded"],
                "hazard_threshold_validated": False,
                "landslide_risk_inferred": False,
                "production_approval": False,
            }
        )

    return {
        "threshold_version": THRESHOLD_VERSION,
        "data_purpose": "RESEARCH",
        "method": "ROLLING_EMPIRICAL_QUANTILES",
        "as_of": cutoff.isoformat(),
        "window_start": window_start.isoformat(),
        "reference_start_exclusive": (
            reference_boundary.isoformat() if reference_boundary is not None else None
        ),
        "configuration": asdict(config),
        "total_input_records": total_input_records,
        "total_sensor_profiles": len(profiles),
        "available_profiles": sum(profile["thresholds"] is not None for profile in profiles),
        "unavailable_profiles": sum(profile["thresholds"] is None for profile in profiles),
        "total_reference_observations": sum(
            profile["reference_observations"] for profile in profiles
        ),
        "observation_weighting": "EQUAL_PER_UNIQUE_TIMESTAMP",
        "reference_authenticity_independently_verified": False,
        "hazard_threshold_validated": False,
        "landslide_risk_inferred": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "sensors": profiles,
    }


def classify_reference_value(
    value: float,
    *,
    profile: dict[str, Any],
    canonical_unit: str,
    forecast_origin: str | datetime,
) -> dict[str, Any]:
    """Classify a value against a previously available reference."""

    measurement = finite_number(
        value,
        "Environmental value",
    )

    origin = parse_timestamp(forecast_origin)

    profile_as_of = parse_timestamp(profile["as_of"])

    if profile_as_of > origin:
        raise ValueError("Reference profile was unavailable at forecast origin")

    if canonical_unit != profile["canonical_unit"]:
        raise ValueError("Classification unit mismatch")

    validate_physical_value(
        family=profile["family"],
        unit=canonical_unit,
        value=measurement,
    )

    thresholds = profile.get("thresholds")

    result = {
        "value": measurement,
        "canonical_unit": canonical_unit,
        "reference_as_of": profile_as_of.isoformat(),
        "classification": "REFERENCE_UNAVAILABLE",
        "reference_available": False,
        "hazard_threshold_validated": False,
        "landslide_risk_inferred": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    if thresholds is None:
        return result

    if profile["threshold_status"] != ("RESEARCH_REFERENCE_AVAILABLE"):
        return result

    lower_tail = finite_number(
        thresholds["lower_tail"],
        "Lower tail",
    )

    lower_typical = finite_number(
        thresholds["lower_typical"],
        "Lower typical",
    )

    upper_typical = finite_number(
        thresholds["upper_typical"],
        "Upper typical",
    )

    upper_tail = finite_number(
        thresholds["upper_tail"],
        "Upper tail",
    )

    if not (lower_tail <= lower_typical <= upper_typical <= upper_tail):
        raise ValueError("Invalid reference threshold ordering")

    if measurement < lower_tail:
        category = "LOWER_TAIL"

    elif measurement < lower_typical:
        category = "BELOW_TYPICAL"

    elif measurement <= upper_typical:
        category = "TYPICAL"

    elif measurement <= upper_tail:
        category = "ABOVE_TYPICAL"

    else:
        category = "UPPER_TAIL"

    result["classification"] = category

    result["reference_available"] = True

    return result


def read_reference_records(path: str | Path):
    """Read JSON Lines reference observations."""

    path = Path(path)

    opener = gzip.open if path.suffix == ".gz" else open

    with opener(
        path,
        "rt",
        encoding="utf-8-sig",
    ) as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def main() -> None:
    """Create an adaptive environmental threshold report."""

    parser = argparse.ArgumentParser(
        description=("GeoNex C3 adaptive environmental reference engine")
    )

    parser.add_argument(
        "--records",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--as-of",
        required=True,
    )

    parser.add_argument(
        "--reference-start-exclusive",
    )

    parser.add_argument(
        "--lookback-days",
        type=int,
        default=90,
    )

    parser.add_argument(
        "--minimum-observations",
        type=int,
        default=100,
    )

    parser.add_argument(
        "--minimum-observed-days",
        type=int,
        default=14,
    )

    parser.add_argument(
        "--maximum-latest-age-days",
        type=int,
        default=7,
    )

    parser.add_argument(
        "--minimum-distinct-values",
        type=int,
        default=3,
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
    )

    args = parser.parse_args()

    config = AdaptiveThresholdConfig(
        lookback_days=args.lookback_days,
        minimum_observations=args.minimum_observations,
        minimum_observed_days=args.minimum_observed_days,
        maximum_latest_age_days=args.maximum_latest_age_days,
        minimum_distinct_values=args.minimum_distinct_values,
    )

    report = build_threshold_report(
        read_reference_records(args.records),
        as_of=args.as_of,
        config=config,
        reference_start_exclusive=(args.reference_start_exclusive),
    )

    args.output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    with args.output.open(
        "x",
        encoding="utf-8",
    ) as stream:
        json.dump(
            report,
            stream,
            indent=4,
            allow_nan=False,
        )

        stream.write("\n")

    summary = {key: value for key, value in report.items() if key != "sensors"}

    print(json.dumps(summary, indent=4))

    print(f"Adaptive threshold report: {args.output}")


if __name__ == "__main__":
    main()
