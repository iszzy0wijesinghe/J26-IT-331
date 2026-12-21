"""Unit tests for C3 environmental threshold learning."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting.environmental_threshold_learning import (
    EnvironmentalThresholdPolicy,
    build_environmental_threshold_report,
    nearest_rank_quantile,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums import SourceOrigin

AS_OF = datetime(
    2026,
    12,
    21,
    10,
    0,
    tzinfo=UTC,
)


@dataclass
class TestGoldenRecord:
    """Controlled Golden DB record used by unit tests."""

    __test__ = False

    event_id: str
    source_origin: SourceOrigin
    stored_at: datetime
    observation: SimpleNamespace
    is_eligible: bool = True

    def is_available_as_of(
        self,
        as_of,
    ):
        return (
            self.observation.observed_at <= as_of
            and self.observation.available_at <= as_of
            and self.stored_at <= as_of
        )


def sensor_definition(
    *,
    zone_id="ZONE-01",
    sensor_id="SM-01",
    device_id="DEVICE-01",
    backup_for=None,
):
    return {
        "zone_id": zone_id,
        "sensor_instance_id": sensor_id,
        "device_id": device_id,
        "family": "soil_moisture",
        "input_unit": "fraction",
        "enabled": True,
        "calibration_version": "1.0.0",
        "calibration_scale": 1.0,
        "calibration_offset": 0.0,
        "measurement_state": "calibrated",
        "interval_seconds": 3600,
        "backup_for_sensor_id": backup_for,
    }


def make_registry(
    sensors=None,
):
    data = load_sensor_registry().model_dump()

    data["sensors"] = [sensor_definition()] if sensors is None else sensors

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_policy(
    **overrides,
):
    data = {
        "policy_version": "test-1.0.0",
        "lookback_seconds": 864000,
        "minimum_samples": 3,
        "minimum_history_seconds": 86400,
        "minimum_distinct_days": 2,
        "maximum_latest_age_seconds": 86400,
        "quantile_levels": [
            0.05,
            0.50,
            0.90,
            0.95,
            0.99,
        ],
        "allowed_recovery_provenance": ["TEST_DIRECT"],
    }

    data.update(overrides)

    return EnvironmentalThresholdPolicy.model_validate(data)


def make_record(
    index,
    value,
    *,
    observed_at=None,
    zone_id="ZONE-01",
    sensor_id="SM-01",
    device_id="DEVICE-01",
    source_origin="PHYSICAL_DEMO",
    eligible=True,
    estimated=False,
    recovery_id=None,
    provenance="TEST_DIRECT",
    unit="fraction",
):
    if observed_at is None:
        observed_at = AS_OF - timedelta(days=2 - index)

    observation = SimpleNamespace(
        golden_observation_id=(f"{zone_id}-{sensor_id}-OBS-{index}"),
        zone_id=zone_id,
        sensor_instance_id=sensor_id,
        device_id=device_id,
        observed_at=observed_at,
        available_at=observed_at,
        value=value,
        unit=unit,
        is_estimated=estimated,
        c4_assessment_id=f"C4-{index}",
        c1_assessment_id=f"C1-{index}",
        c2_recovery_event_id=recovery_id,
        recovery_provenance=provenance,
    )

    return TestGoldenRecord(
        event_id=(f"{zone_id}-{sensor_id}-EVENT-{index}"),
        source_origin=SourceOrigin(source_origin),
        stored_at=observed_at,
        observation=observation,
        is_eligible=eligible,
    )


def make_history():
    return [
        make_record(0, 0.10),
        make_record(1, 0.20),
        make_record(2, 0.30),
    ]


def build_report(
    records=None,
    registry=None,
    policy=None,
    rejected_records=0,
):
    return build_environmental_threshold_report(
        records=(make_history() if records is None else records),
        registry=(make_registry() if registry is None else registry),
        source_origin="PHYSICAL_DEMO",
        as_of=AS_OF,
        policy=(make_policy() if policy is None else policy),
        rejected_database_records=rejected_records,
    )


def test_nearest_rank_quantile():
    assert nearest_rank_quantile(
        [0.10, 0.20, 0.30, 0.40],
        0.50,
    ) == pytest.approx(0.20)


def test_unsorted_quantile_values():
    assert nearest_rank_quantile(
        [0.30, 0.10, 0.20],
        0.50,
    ) == pytest.approx(0.20)


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        True,
    ],
)
def test_invalid_quantile_observation(value):
    with pytest.raises(ValueError):
        nearest_rank_quantile(
            [0.10, value],
            0.50,
        )


def test_learn_environmental_thresholds():
    report = build_report()

    assert report["status"] == ("DESCRIPTIVE_THRESHOLDS_AVAILABLE")

    assert report["learned_sensor_count"] == 1

    row = report["sensors"][0]

    assert row["thresholds_learned"] is True

    assert row["eligible_sample_count"] == 3

    thresholds = {entry["quantile"]: entry["value"] for entry in row["thresholds"]}

    assert thresholds[0.05] == pytest.approx(0.10)

    assert thresholds[0.50] == pytest.approx(0.20)

    assert thresholds[0.99] == pytest.approx(0.30)


def test_zero_value_preserved():
    records = make_history()

    records[0].observation.value = 0.0

    report = build_report(records)

    row = report["sensors"][0]

    assert row["minimum_observed_value"] == 0.0

    assert row["eligible_sample_count"] == 3


def test_insufficient_samples():
    report = build_report(make_history()[:2])

    row = report["sensors"][0]

    assert row["thresholds"] == []

    assert "INSUFFICIENT_SAMPLE_COUNT" in (row["unavailability_reasons"])


def test_insufficient_history_duration():
    records = [
        make_record(
            index,
            0.20,
            observed_at=AS_OF - timedelta(hours=3 - index),
        )
        for index in range(3)
    ]

    report = build_report(records)

    row = report["sensors"][0]

    assert "INSUFFICIENT_HISTORY_DURATION" in (row["unavailability_reasons"])


def test_insufficient_distinct_days():
    report = build_report(policy=make_policy(minimum_distinct_days=4))

    assert "INSUFFICIENT_DISTINCT_DAYS" in (report["sensors"][0]["unavailability_reasons"])


def test_stale_history():
    records = [
        make_record(
            index,
            0.20,
            observed_at=AS_OF - timedelta(days=5 - index),
        )
        for index in range(3)
    ]

    report = build_report(records)

    assert "STALE_HISTORICAL_EVIDENCE" in (report["sensors"][0]["unavailability_reasons"])


def test_future_observation_excluded():
    records = make_history()

    records.append(
        make_record(
            99,
            0.90,
            observed_at=AS_OF + timedelta(hours=1),
        )
    )

    report = build_report(records)

    assert report["record_exclusions"]["future_or_unavailable"] == 1

    assert report["sensors"][0]["maximum_observed_value"] == pytest.approx(0.30)


def test_late_availability_excluded():
    records = make_history()

    records[0].observation.available_at = AS_OF + timedelta(hours=1)

    report = build_report(records)

    assert report["record_exclusions"]["future_or_unavailable"] == 1

    assert report["learned_sensor_count"] == 0


def test_estimated_observation_excluded():
    records = make_history()

    records[0].observation.is_estimated = True

    report = build_report(records)

    row = report["sensors"][0]

    assert row["exclusion_reasons"]["estimated_observation"] == 1

    assert row["thresholds"] == []


def test_recovered_observation_excluded():
    records = make_history()

    records[0].observation.c2_recovery_event_id = "RECOVERY-01"

    report = build_report(records)

    assert report["sensors"][0]["exclusion_reasons"]["recovered_observation"] == 1


def test_ineligible_observation_excluded():
    records = make_history()

    records[0].is_eligible = False

    report = build_report(records)

    assert report["sensors"][0]["exclusion_reasons"]["ineligible_observation"] == 1


def test_unapproved_provenance_excluded():
    records = make_history()

    records[0].observation.recovery_provenance = "UNAPPROVED"

    report = build_report(records)

    assert report["sensors"][0]["exclusion_reasons"]["unapproved_provenance"] == 1


def test_missing_provenance_configuration():
    report = build_report(policy=make_policy(allowed_recovery_provenance=[]))

    assert report["status"] == ("DIRECT_PROVENANCE_NOT_CONFIGURED")

    assert report["learned_sensor_count"] == 0


def test_missing_assessment_reference():
    records = make_history()

    records[0].observation.c4_assessment_id = None

    report = build_report(records)

    assert report["sensors"][0]["exclusion_reasons"]["missing_assessment_provenance"] == 1


def test_invalid_unit_excluded():
    records = make_history()

    records[0].observation.unit = "not_a_real_unit"

    report = build_report(records)

    assert report["sensors"][0]["exclusion_reasons"]["normalization_failed"] == 1


def test_duplicate_record_not_counted():
    records = make_history()

    records.append(records[0])

    report = build_report(records)

    assert report["record_exclusions"]["duplicate_records"] == 1

    assert report["sensors"][0]["eligible_sample_count"] == 3


def test_conflicting_event_rejected():
    records = make_history()

    conflicting = make_record(
        0,
        0.90,
    )

    records.append(conflicting)

    report = build_report(records)

    row = report["sensors"][0]

    assert report["conflicting_sensor_count"] == 1

    assert row["thresholds"] == []

    assert "CONFLICTING_EVIDENCE_IDENTITIES" in (row["unavailability_reasons"])


def test_conflicting_timestamp_rejected():
    records = make_history()

    records.append(
        make_record(
            99,
            0.90,
            observed_at=(records[0].observation.observed_at),
        )
    )

    report = build_report(records)

    assert report["conflicting_sensor_count"] == 1

    assert report["learned_sensor_count"] == 0


def test_source_origin_separation():
    records = make_history()

    records.append(
        make_record(
            99,
            0.99,
            source_origin="SIMULATED",
            observed_at=AS_OF,
        )
    )

    report = build_report(records)

    assert report["record_exclusions"]["wrong_source"] == 1

    assert report["sensors"][0]["maximum_observed_value"] == pytest.approx(0.30)


def test_zone_and_sensor_separation():
    registry = make_registry(
        [
            sensor_definition(),
            sensor_definition(
                zone_id="ZONE-02",
                sensor_id="SM-02",
                device_id="DEVICE-02",
            ),
        ]
    )

    records = make_history()

    records.extend(
        [
            make_record(
                index,
                0.80,
                zone_id="ZONE-02",
                sensor_id="SM-02",
                device_id="DEVICE-02",
            )
            for index in range(3)
        ]
    )

    report = build_report(
        records=records,
        registry=registry,
    )

    assert report["learned_sensor_count"] == 2

    assert report["sensors"][0]["maximum_observed_value"] == pytest.approx(0.30)

    assert report["sensors"][1]["maximum_observed_value"] == pytest.approx(0.80)


def test_backup_sensor_excluded():
    registry = make_registry(
        [
            sensor_definition(),
            sensor_definition(
                sensor_id="SM-BACKUP",
                device_id="DEVICE-BACKUP",
                backup_for="SM-01",
            ),
        ]
    )

    records = make_history()

    records.append(
        make_record(
            10,
            0.99,
            sensor_id="SM-BACKUP",
            device_id="DEVICE-BACKUP",
            observed_at=AS_OF,
        )
    )

    report = build_report(
        records=records,
        registry=registry,
    )

    assert report["registered_primary_sensor_count"] == 1

    assert report["record_exclusions"]["unregistered_or_backup_sensor"] == 1


def test_no_registered_sensors():
    report = build_report(
        records=[],
        registry=make_registry([]),
    )

    assert report["status"] == ("NO_REGISTERED_PRIMARY_SENSORS")

    assert report["sensors"] == []


def test_no_observations():
    report = build_report(records=[])

    assert report["status"] == ("NO_ELIGIBLE_THRESHOLD_GROUPS")

    assert report["learned_sensor_count"] == 0


def test_database_rejections_block_thresholds():
    report = build_report(rejected_records=1)

    assert report["learned_sensor_count"] == 0

    assert "DATABASE_RECORD_REJECTIONS_PRESENT" in (report["sensors"][0]["unavailability_reasons"])


def test_constant_measurement_history():
    records = [make_record(index, 0.20) for index in range(3)]

    report = build_report(records)

    assert report["sensors"][0]["constant_history"] is True

    assert all(
        entry["value"] == pytest.approx(0.20) for entry in report["sensors"][0]["thresholds"]
    )


def test_dynamic_threshold_recalculation():
    original = build_report()

    updated = build_report(
        [
            make_record(0, 0.40),
            make_record(1, 0.50),
            make_record(2, 0.60),
        ]
    )

    original_thresholds = original["sensors"][0]["thresholds"]

    updated_thresholds = updated["sensors"][0]["thresholds"]

    assert original_thresholds != (updated_thresholds)

    assert original["threshold_report_sha256"] != (updated["threshold_report_sha256"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"minimum_samples": 0},
        {"minimum_samples": True},
        {"quantile_levels": [0.95, 0.50]},
        {"quantile_levels": [0.0, 0.95]},
        {"quantile_levels": [0.95, 0.95]},
        {"quantile_levels": [True]},
    ],
)
def test_invalid_policy(overrides):
    with pytest.raises(ValueError):
        make_policy(**overrides)


def test_report_checksum():
    report = build_report()

    checksum = report.pop("threshold_report_sha256")

    assert checksum == canonical_sha256(report)


def test_deterministic_report():
    first = build_report(make_history())

    second = build_report(list(reversed(make_history())))

    assert first == second


def test_no_landslide_risk_authorization():
    report = build_report()

    assert report["environmental_thresholds_learned"] is True

    assert report["landslide_risk_thresholds_learned"] is False

    assert report["risk_classification_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
