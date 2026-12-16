"""Tests for retrospective C3 replay and target alignment."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.external_evidence import (
    ExternalIngestionResult,
    ExternalMeasurementStatus,
    ExternalObservation,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.replay_config import (
    ReplayConfig,
    load_replay_config,
)
from components.c3_forecasting.target_alignment import (
    TargetAlignmentEngine,
    TargetAlignmentStatus,
)
from shared.enums import SourceOrigin

ORIGIN = datetime(
    2025,
    1,
    1,
    8,
    30,
    tzinfo=UTC,
)

IMPORT_TIME = datetime(
    2026,
    12,
    16,
    tzinfo=UTC,
)

CUTOFF = ORIGIN + timedelta(hours=2)

ZONE = "EXT-Z01"

SENSOR = "EXT-SM-001"


def make_config(**overrides):

    data = load_replay_config().model_dump()

    data.update(overrides)

    return ReplayConfig.model_validate(data)


def make_observation(
    number,
    offset_seconds,
    *,
    value=0.50,
    zone=ZONE,
    sensor=SENSOR,
    status=ExternalMeasurementStatus.OBSERVED,
):

    return ExternalObservation(
        observation_id=f"EXT:TEST:{number}",
        dataset_id="EXT-TEST",
        source_reference="ARTIFICIAL_TEST_FIXTURE",
        source_file_sha256="a" * 64,
        source_record_number=number + 2,
        source_column="moisture",
        zone_id=zone,
        sensor_instance_id=sensor,
        device_id="EXT-DEVICE-001",
        family="soil_moisture",
        observed_at=(ORIGIN + timedelta(seconds=offset_seconds)),
        imported_at=IMPORT_TIME,
        raw_value=str(value),
        input_unit="fraction",
        normalized_value=(value if status == ExternalMeasurementStatus.OBSERVED else None),
        canonical_unit="fraction",
        status=status,
        mapping_version="1.0.0",
        registry_version="research-v1",
        calibration_version="test-v1",
    )


def make_result(observations):

    return ExternalIngestionResult(
        dataset_id="EXT-TEST",
        dataset_name="Replay test fixture",
        source_reference="ARTIFICIAL_TEST_FIXTURE",
        source_file_sha256="a" * 64,
        mapping_sha256="b" * 64,
        registry_sha256="c" * 64,
        imported_at=IMPORT_TIME,
        total_source_rows=len(observations),
        observations=tuple(observations),
        issues=(),
    )


def sample_observations():

    return [
        make_observation(1, -1800, value=0.35),
        make_observation(2, -900, value=0.45),
        make_observation(3, -300, value=0.50),
        make_observation(4, 0, value=0.55),
        make_observation(5, 900, value=0.60),
        make_observation(6, 1800, value=0.65),
    ]


def make_engine(
    observations=None,
    config=None,
):

    return HistoricalReplayEngine(
        [make_result(sample_observations() if observations is None else observations)],
        config=config,
    )


def align(
    observations=None,
    *,
    config=None,
    cutoff=CUTOFF,
    horizon=900,
):

    engine = TargetAlignmentEngine(
        make_engine(
            observations,
            config=config,
        )
    )

    return engine.align(
        zone_id=ZONE,
        sensor_instance_id=SENSOR,
        forecast_origin=ORIGIN,
        horizon_seconds=horizon,
        label_cutoff=cutoff,
    )


def test_default_configuration():

    config = load_replay_config()

    assert config.replay_version == "1.0.0"

    assert config.target_alignment_policy == "NEAREST"


def test_invalid_availability_delay():

    with pytest.raises(ValidationError):
        make_config(assumed_availability_delay_seconds=-1)


def test_duplicate_horizons():

    with pytest.raises(ValidationError):
        make_config(candidate_horizons_seconds=[900, 900])


def test_invalid_tolerance():

    with pytest.raises(ValidationError):
        make_config(target_tolerance_seconds=900)


def test_exact_policy_requires_zero_tolerance():

    with pytest.raises(ValidationError):
        make_config(target_alignment_policy="EXACT")


def test_snapshot_created():

    snapshot = make_engine().snapshot(ORIGIN)

    assert len(snapshot.histories) == 1

    assert snapshot.total_points == 4


def test_future_observations_excluded():

    snapshot = make_engine().snapshot(ORIGIN)

    assert all(
        point.observed_at <= ORIGIN for history in snapshot.histories for point in history.points
    )


def test_assumed_availability_delay():

    engine = make_engine(config=make_config(assumed_availability_delay_seconds=60))

    snapshot = engine.snapshot(ORIGIN)

    assert snapshot.total_points == 3


def test_actual_import_time_preserved():

    snapshot = make_engine().snapshot(ORIGIN)

    point = snapshot.histories[0].points[0]

    assert point.observation.imported_at == IMPORT_TIME

    assert point.observation.imported_at > snapshot.forecast_origin


def test_lookback_window():

    engine = make_engine(config=make_config(lookback_seconds=600))

    snapshot = engine.snapshot(ORIGIN)

    assert snapshot.total_points == 2


def test_missing_values_preserved():

    observations = [
        make_observation(
            1,
            -300,
            status=ExternalMeasurementStatus.MISSING,
        )
    ]

    snapshot = make_engine(observations).snapshot(ORIGIN)

    assert snapshot.total_points == 1

    assert snapshot.eligible_points == 0

    assert snapshot.histories[0].points[0].value is None


def test_latest_eligible_measurement():

    snapshot = make_engine().snapshot(ORIGIN)

    history = snapshot.get_history(
        ZONE,
        SENSOR,
    )

    assert history.latest_eligible_point.value == 0.55


def test_zone_separation():

    observations = [
        make_observation(1, -300),
        make_observation(
            2,
            -300,
            zone="EXT-Z02",
        ),
    ]

    snapshot = make_engine(observations).snapshot(
        ORIGIN,
        zone_ids=[ZONE],
    )

    assert snapshot.zones == (ZONE,)

    assert snapshot.total_points == 1


def test_sensor_separation():

    observations = [
        make_observation(1, -300),
        make_observation(
            2,
            -300,
            sensor="EXT-SM-002",
        ),
    ]

    snapshot = make_engine(observations).snapshot(ORIGIN)

    assert len(snapshot.histories) == 2


def test_duplicate_observation_rejected():

    observation = make_observation(1, -300)

    with pytest.raises(ValueError):
        make_engine([observation, observation])


def test_duplicate_timestamp_rejected():

    observations = [
        make_observation(1, -300),
        make_observation(2, -300),
    ]

    with pytest.raises(ValueError):
        make_engine(observations)


def test_quarantined_conflict_rejected():

    observation = make_observation(
        1,
        -300,
        status=ExternalMeasurementStatus.CONFLICT,
    )

    with pytest.raises(ValueError):
        make_engine([observation])


def test_incompatible_calibration_rejected():

    observations = [
        make_observation(1, -300),
        replace(
            make_observation(2, -200),
            calibration_version="other-v2",
        ),
    ]

    with pytest.raises(ValueError):
        make_engine(observations)


def test_mixed_registry_snapshots_rejected():

    first = make_result([make_observation(1, -300)])

    second = replace(
        first,
        registry_sha256="d" * 64,
    )

    with pytest.raises(ValueError):
        HistoricalReplayEngine([first, second])


def test_source_origin_preserved():

    snapshot = make_engine().snapshot(ORIGIN)

    assert snapshot.source_origin == SourceOrigin.EXTERNAL

    assert snapshot.assessment_context == "RETROSPECTIVE"

    assert snapshot.production_approval is False


def test_replay_policy_identity():

    first = make_engine()

    second = make_engine(config=make_config(assumed_availability_delay_seconds=60))

    assert first.policy_sha256 != second.policy_sha256


def test_generate_replay_origins():

    origins = make_engine().generate_origins(
        start_time=ORIGIN,
        end_time=ORIGIN + timedelta(hours=1),
    )

    assert len(origins) == 4

    assert origins[0] == ORIGIN


def test_replay_origin_limit():

    engine = make_engine(config=make_config(maximum_origins=2))

    with pytest.raises(ValueError):
        engine.generate_origins(
            start_time=ORIGIN,
            end_time=ORIGIN + timedelta(hours=1),
        )


def test_exact_target_alignment():

    result = align()

    assert result.is_matched

    assert result.target_value == 0.60

    assert result.alignment_error_seconds == 0.0


def test_nearest_later_target():

    observations = [
        make_observation(
            1,
            945,
            value=0.62,
        )
    ]

    result = align(observations)

    assert result.is_matched

    assert result.alignment_error_seconds == 45.0

    assert result.actual_horizon_seconds == 945.0


def test_nearest_earlier_target():

    observations = [
        make_observation(
            1,
            855,
            value=0.58,
        )
    ]

    result = align(observations)

    assert result.is_matched

    assert result.alignment_error_seconds == -45.0


def test_target_outside_tolerance():

    observations = [
        make_observation(
            1,
            1100,
        )
    ]

    result = align(observations)

    assert result.status == TargetAlignmentStatus.NO_ELIGIBLE_TARGET


def test_forward_alignment():

    config = make_config(target_alignment_policy="FORWARD")

    observations = [
        make_observation(1, 890),
        make_observation(2, 940),
    ]

    result = align(
        observations,
        config=config,
    )

    assert result.alignment_error_seconds == 40.0


def test_exact_policy_rejects_offset():

    config = make_config(
        target_alignment_policy="EXACT",
        target_tolerance_seconds=0,
    )

    result = align(
        [make_observation(1, 901)],
        config=config,
    )

    assert not result.is_matched


def test_ambiguous_target_rejected():

    observations = [
        make_observation(1, 870),
        make_observation(2, 930),
    ]

    result = align(observations)

    assert result.status == TargetAlignmentStatus.AMBIGUOUS


def test_missing_target_excluded():

    observations = [
        make_observation(
            1,
            900,
            status=ExternalMeasurementStatus.MISSING,
        )
    ]

    result = align(observations)

    assert not result.is_matched


def test_invalid_target_excluded():

    observations = [
        make_observation(
            1,
            900,
            status=ExternalMeasurementStatus.INVALID,
        )
    ]

    result = align(observations)

    assert not result.is_matched


def test_unmatured_target_window():

    result = align(cutoff=(ORIGIN + timedelta(seconds=950)))

    assert result.status == TargetAlignmentStatus.NOT_MATURED


def test_availability_delay_affects_maturity():

    result = align(
        config=make_config(assumed_availability_delay_seconds=60),
        cutoff=(ORIGIN + timedelta(seconds=1050)),
    )

    assert result.status == TargetAlignmentStatus.NOT_MATURED


def test_target_evidence_preserved():

    result = align()

    assert result.target_observation_id == "EXT:TEST:5"


def test_unsupported_horizon():

    with pytest.raises(ValueError):
        align(horizon=1234)


def test_zero_target_is_valid():

    observations = [
        make_observation(
            1,
            900,
            value=0.0,
        )
    ]

    result = align(observations)

    assert result.is_matched

    assert result.target_value == 0.0


def test_snapshot_summary():

    summary = make_engine().snapshot(ORIGIN).summary()

    assert summary["total_points"] == 4

    assert summary["eligible_points"] == 4

    assert summary["production_approval"] is False
