
"""Zone-level environmental features for GeoNex C3."""

import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import fmean, pstdev

from components.c3_forecasting.cross_sensor_config import (
    CrossSensorConfig,
    load_cross_sensor_config,
)
from components.c3_forecasting.feature_engineering import (
    FeatureRow,
    FeatureValue,
)
from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    UnknownSensorError,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True, slots=True)
class CrossSensorIssue:
    """Report invalid or incompatible sensor features."""

    zone_id: str

    sensor_instance_id: str

    source_origin: SourceOrigin

    reason: str


@dataclass(frozen=True, slots=True)
class SensorSnapshot:
    """Current eligible value of one sensor."""

    sensor_instance_id: str

    family: str

    value: float

    observed_at: datetime

    age_seconds: float


@dataclass(frozen=True, slots=True)
class FamilySnapshot:
    """Aggregated eligible sensors in one family."""

    family: str

    values: tuple[float, ...]

    observed_times: tuple[datetime, ...]

    ages_seconds: tuple[float, ...]

    expected_sensor_count: int

    @property
    def eligible_sensor_count(self) -> int:

        return len(self.values)

    @property
    def mean_value(self) -> float | None:

        return (
            fmean(self.values)
            if self.values
            else None
        )


@dataclass(frozen=True, slots=True)
class ZoneFeatureRow:
    """Combined environmental features for one zone."""

    zone_id: str

    source_origin: SourceOrigin

    forecast_origin: datetime

    cross_sensor_version: str

    feature_version: str

    registry_version: str

    features: dict[str, FeatureValue]

    sensor_instance_ids: tuple[str, ...]

    input_event_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CrossSensorResult:
    """Cross-sensor features and validation issues."""

    rows: tuple[ZoneFeatureRow, ...]

    issues: tuple[CrossSensorIssue, ...]

    @property
    def total_rows(self) -> int:

        return len(self.rows)

    @property
    def total_issues(self) -> int:

        return len(self.issues)


def finite_number(
    value: FeatureValue,
) -> float | None:
    """Return a finite numerical value or None."""

    if value is None:

        return None

    if isinstance(value, bool):

        return None

    if not isinstance(value, (float, int)):

        return None

    if not math.isfinite(value):

        return None

    return float(value)


class CrossSensorFeatureEngineer:
    """Build source-separated zone environmental features."""

    def __init__(
        self,
        registry: SensorRegistry,
        config: CrossSensorConfig | None = None,
    ) -> None:

        self.registry = registry

        self.config = (
            config
            if config is not None
            else load_cross_sensor_config()
        )

        available_families = set(
            registry.supported_families
        )

        for left, right in self.config.family_pairs:

            if (
                left not in available_families
                or right not in available_families
            ):

                raise ValueError(
                    f"Unknown configured family pair: "
                    f"{left}, {right}"
                )

    def _snapshot(
        self,
        row: FeatureRow,
    ) -> SensorSnapshot | None:

        value = finite_number(
            row.features.get("latest_value")
        )

        age = finite_number(
            row.features.get(
                "latest_value_age_seconds"
            )
        )

        if value is None or age is None:

            return None

        if age < 0:

            raise ValueError(
                "Measurement age cannot be negative"
            )

        if (
            age
            > self.config.maximum_latest_age_seconds
        ):

            return None

        if row.features.get(
            "latest_evidence_missing"
        ) != 0:

            return None

        observed_at = (
            row.forecast_origin
            - timedelta(seconds=age)
        )

        return SensorSnapshot(
            sensor_instance_id=(
                row.sensor_instance_id
            ),
            family=row.family,
            value=value,
            observed_at=observed_at,
            age_seconds=age,
        )

    def _family_features(
        self,
        snapshot: FamilySnapshot,
    ) -> dict[str, FeatureValue]:

        prefix = snapshot.family

        values = snapshot.values

        count = len(values)

        sufficient = (
            count
            >= self.config
            .minimum_eligible_sensors_per_family
        )

        features: dict[str, FeatureValue] = {
            f"{prefix}__registered_count": (
                snapshot.expected_sensor_count
            ),

            f"{prefix}__eligible_count": count,

            f"{prefix}__unavailable_count": (
                snapshot.expected_sensor_count
                - count
            ),

            f"{prefix}__eligible_fraction": (
                count
                / snapshot.expected_sensor_count
                if snapshot.expected_sensor_count
                else None
            ),

            f"{prefix}__available": int(
                sufficient
            ),
        }

        if self.config.include_family_statistics:

            features.update(
                {
                    f"{prefix}__mean": (
                        fmean(values)
                        if sufficient
                        else None
                    ),

                    f"{prefix}__min": (
                        min(values)
                        if sufficient
                        else None
                    ),

                    f"{prefix}__max": (
                        max(values)
                        if sufficient
                        else None
                    ),

                    f"{prefix}__std": (
                        pstdev(values)
                        if sufficient and count >= 2
                        else None
                    ),

                    f"{prefix}__range": (
                        max(values) - min(values)
                        if sufficient and count >= 2
                        else None
                    ),

                    f"{prefix}__oldest_age_seconds": (
                        max(snapshot.ages_seconds)
                        if values
                        else None
                    ),

                    f"{prefix}__newest_age_seconds": (
                        min(snapshot.ages_seconds)
                        if values
                        else None
                    ),
                }
            )

        return features

    def _pair_features(
        self,
        left: FamilySnapshot,
        right: FamilySnapshot,
    ) -> dict[str, FeatureValue]:

        prefix = (
            f"{left.family}__x__{right.family}"
        )

        left_count = left.eligible_sensor_count

        right_count = right.eligible_sensor_count

        minimum_count = (
            self.config
            .minimum_eligible_sensors_per_family
        )

        time_difference = None

        aligned = False

        if (
            left_count >= minimum_count
            and right_count >= minimum_count
        ):

            timestamps = (
                left.observed_times
                + right.observed_times
            )

            time_difference = (
                max(timestamps)
                - min(timestamps)
            ).total_seconds()

            aligned = (
                time_difference
                <= self.config
                .maximum_pair_time_difference_seconds
            )

        left_mean = (
            left.mean_value
            if aligned
            else None
        )

        right_mean = (
            right.mean_value
            if aligned
            else None
        )

        product = None

        if (
            left_mean is not None
            and right_mean is not None
        ):

            product = finite_number(
                left_mean * right_mean
            )

        return {
            f"{prefix}__available": int(
                aligned
            ),

            f"{prefix}__time_difference_seconds": (
                time_difference
            ),

            f"{prefix}__left_mean": (
                left_mean
            ),

            f"{prefix}__right_mean": (
                right_mean
            ),

            f"{prefix}__interaction": product,
        }

    def transform(
        self,
        rows: Iterable[FeatureRow],
    ) -> CrossSensorResult:
        """Generate combined zone-level features."""

        grouped = defaultdict(list)

        issues = []

        for row in rows:

            validate_timestamp(
                row.forecast_origin,
                "forecast_origin",
            )

            key = (
                row.zone_id,
                row.source_origin,
                row.forecast_origin,
            )

            grouped[key].append(row)

        results = []

        for key, group_rows in sorted(
            grouped.items()
        ):

            zone_id, origin, forecast_origin = key

            versions = {
                (
                    row.feature_version,
                    row.registry_version,
                )
                for row in group_rows
            }

            if len(versions) != 1:

                raise ValueError(
                    "Mixed feature or registry versions "
                    "in the same zone snapshot"
                )

            feature_version, registry_version = (
                next(iter(versions))
            )

            if (
                registry_version
                != self.registry.version
            ):

                raise ValueError(
                    "Feature registry version "
                    "does not match active registry"
                )

            registered = [
                sensor
                for sensor in self.registry.list_sensors(
                    zone_id=zone_id
                )
                if (
                    self.config.include_backup_sensors
                    or sensor.backup_for_sensor_id
                    is None
                )
            ]

            expected_counts = defaultdict(int)

            for sensor in registered:

                expected_counts[
                    sensor.family
                ] += 1

            rows_by_sensor = defaultdict(list)

            for row in group_rows:

                rows_by_sensor[
                    row.sensor_instance_id
                ].append(row)

            snapshots = defaultdict(list)

            input_event_ids = set()

            sensor_ids = set()

            for sensor_id, candidates in sorted(
                rows_by_sensor.items()
            ):

                row = candidates[0]

                try:

                    if len(candidates) != 1:

                        raise ValueError(
                            "Duplicate sensor feature rows"
                        )

                    sensor = self.registry.get_sensor(
                        zone_id,
                        sensor_id,
                    )

                    if not sensor.enabled:

                        raise ValueError(
                            "Sensor is disabled"
                        )

                    if (
                        not self.config
                        .include_backup_sensors
                        and sensor.backup_for_sensor_id
                        is not None
                    ):

                        continue

                    if sensor.family != row.family:

                        raise ValueError(
                            "Sensor family mismatch"
                        )

                    if (
                        sensor.calibration_version
                        != row.calibration_version
                    ):

                        raise ValueError(
                            "Calibration version mismatch"
                        )

                    family = self.registry.get_family(
                        sensor.family
                    )

                    if (
                        row.canonical_unit
                        != family.canonical_unit
                    ):

                        raise ValueError(
                            "Canonical unit mismatch"
                        )

                    snapshot = self._snapshot(row)

                    if snapshot is not None:

                        if (
                            family.minimum is not None
                            and snapshot.value
                            < family.minimum
                        ):

                            raise ValueError(
                                "Value below family minimum"
                            )

                        if (
                            family.maximum is not None
                            and snapshot.value
                            > family.maximum
                        ):

                            raise ValueError(
                                "Value above family maximum"
                            )

                    sensor_ids.add(sensor_id)

                    input_event_ids.update(
                        row.input_event_ids
                    )

                    if snapshot is not None:

                        snapshots[
                            sensor.family
                        ].append(snapshot)

                except (
                    UnknownSensorError,
                    ValueError,
                ) as error:

                    issues.append(
                        CrossSensorIssue(
                            zone_id=zone_id,

                            sensor_instance_id=(
                                sensor_id
                            ),

                            source_origin=origin,

                            reason=str(error),
                        )
                    )

            family_snapshots = {}

            combined_features: dict[
                str,
                FeatureValue,
            ] = {}

            for family_name in (
                self.registry.supported_families
            ):

                current = snapshots[
                    family_name
                ]

                family_snapshot = FamilySnapshot(
                    family=family_name,

                    values=tuple(
                        item.value
                        for item in current
                    ),

                    observed_times=tuple(
                        item.observed_at
                        for item in current
                    ),

                    ages_seconds=tuple(
                        item.age_seconds
                        for item in current
                    ),

                    expected_sensor_count=(
                        expected_counts[
                            family_name
                        ]
                    ),
                )

                family_snapshots[
                    family_name
                ] = family_snapshot

                combined_features.update(
                    self._family_features(
                        family_snapshot
                    )
                )

            if self.config.include_pair_features:

                for left, right in (
                    self.config.family_pairs
                ):

                    combined_features.update(
                        self._pair_features(
                            family_snapshots[left],
                            family_snapshots[right],
                        )
                    )

            total_registered = len(registered)

            total_eligible = sum(
                item.eligible_sensor_count
                for item in family_snapshots.values()
            )

            combined_features.update(
                {
                    "zone__registered_sensor_count": (
                        total_registered
                    ),

                    "zone__eligible_sensor_count": (
                        total_eligible
                    ),

                    "zone__unavailable_sensor_count": (
                        total_registered
                        - total_eligible
                    ),

                    "zone__eligible_sensor_fraction": (
                        total_eligible
                        / total_registered
                        if total_registered
                        else None
                    ),
                }
            )

            results.append(
                ZoneFeatureRow(
                    zone_id=zone_id,

                    source_origin=origin,

                    forecast_origin=forecast_origin,

                    cross_sensor_version=(
                        self.config.cross_sensor_version
                    ),

                    feature_version=feature_version,

                    registry_version=registry_version,

                    features=combined_features,

                    sensor_instance_ids=tuple(
                        sorted(sensor_ids)
                    ),

                    input_event_ids=tuple(
                        sorted(input_event_ids)
                    ),
                )
            )

        return CrossSensorResult(
            rows=tuple(results),
            issues=tuple(issues),
        )
