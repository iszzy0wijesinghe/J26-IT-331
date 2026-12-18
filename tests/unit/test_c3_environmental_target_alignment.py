"""Tests for environmental future target alignment."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c3_forecasting.environmental_dataset_builder import (
    FEATURE_FILENAME,
    MANIFEST_FILENAME,
    export_environmental_dataset,
)
from components.c3_forecasting.environmental_target_alignment import (
    TargetSensor,
    align_environmental_target,
    iter_verified_feature_rows,
    load_completed_manifest,
    validate_horizons,
)

ORIGIN = datetime(
    2021,
    3,
    1,
    12,
    tzinfo=UTC,
)

TARGET_TIME = ORIGIN + timedelta(minutes=30)

CUTOFF = ORIGIN + timedelta(hours=24)


@pytest.fixture
def sensor():

    return TargetSensor(
        zone_id="HH-LOCATION-01",
        sensor_instance_id="HH-SM-01",
        family="soil_moisture",
        canonical_unit="fraction",
        first_observation=ORIGIN - timedelta(days=7),
        last_observation=CUTOFF,
    )


def make_candidate(
    *,
    timestamp=TARGET_TIME,
    available_at=TARGET_TIME,
    eligible=True,
    value=0.35,
    event_id="EXT:target",
):

    return SimpleNamespace(
        observed_at=timestamp,
        assumed_available_at=available_at,
        is_eligible=eligible,
        value=value,
        observation=SimpleNamespace(
            zone_id="HH-LOCATION-01",
            sensor_instance_id="HH-SM-01",
            family="soil_moisture",
            canonical_unit="fraction",
            observation_id=event_id,
        ),
    )


def make_replay(candidates):

    return SimpleNamespace(target_candidates=lambda *args, **kwargs: candidates)


def align(
    sensor,
    candidates=(),
    *,
    cutoff=CUTOFF,
    horizon=1800,
    input_event_ids=frozenset(),
):

    return align_environmental_target(
        replay=make_replay(candidates),
        sensor=sensor,
        forecast_origin=ORIGIN,
        horizon_seconds=horizon,
        label_cutoff=cutoff,
        input_event_ids=input_event_ids,
    )


def test_horizon_sorting():

    assert validate_horizons((3600, 1800, 86400)) == (
        1800,
        3600,
        86400,
    )


def test_duplicate_horizons():

    with pytest.raises(
        ValueError,
        match="Duplicate target horizons",
    ):
        validate_horizons((1800, 1800))


def test_empty_horizons():

    with pytest.raises(
        ValueError,
        match="At least one",
    ):
        validate_horizons(())


@pytest.mark.parametrize(
    "horizon",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_horizon(horizon):

    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        validate_horizons((horizon,))


def test_exact_target_available(sensor):

    result = align(
        sensor,
        (make_candidate(),),
    )

    assert result["target_status"] == "AVAILABLE"

    assert result["actual_value"] == 0.35

    assert result["actual_observation_id"] == "EXT:target"

    assert result["alignment_error_seconds"] == 0.0


def test_zero_target_value_preserved(sensor):

    result = align(
        sensor,
        (make_candidate(value=0.0),),
    )

    assert result["target_status"] == "AVAILABLE"

    assert result["actual_value"] == 0.0


def test_missing_target(sensor):

    result = align(sensor)

    assert result["target_status"] == "MISSING"

    assert result["actual_value"] is None


def test_pending_target(sensor):

    result = align(
        sensor,
        cutoff=ORIGIN,
    )

    assert result["target_status"] == "PENDING"


def test_target_outside_source_span():

    sensor = TargetSensor(
        zone_id="HH-LOCATION-01",
        sensor_instance_id="HH-SM-01",
        family="soil_moisture",
        canonical_unit="fraction",
        first_observation=ORIGIN - timedelta(days=7),
        last_observation=ORIGIN,
    )

    result = align(sensor)

    assert result["target_status"] == ("OUTSIDE_SOURCE_SPAN")


def test_ambiguous_target(sensor):

    result = align(
        sensor,
        (
            make_candidate(event_id="EXT:one"),
            make_candidate(event_id="EXT:two"),
        ),
    )

    assert result["target_status"] == "AMBIGUOUS"

    assert result["actual_value"] is None


def test_unavailable_target(sensor):

    result = align(
        sensor,
        (
            make_candidate(
                eligible=False,
                value=None,
            ),
        ),
    )

    assert result["target_status"] == "UNAVAILABLE"

    assert result["actual_value"] is None


def test_late_target_availability(sensor):

    result = align(
        sensor,
        (
            make_candidate(
                available_at=CUTOFF + timedelta(hours=1),
            ),
        ),
    )

    assert result["target_status"] == ("NOT_AVAILABLE_AS_OF")


def test_incorrect_target_timestamp(sensor):

    with pytest.raises(
        ValueError,
        match="Non-exact",
    ):
        align(
            sensor,
            (
                make_candidate(
                    timestamp=(TARGET_TIME + timedelta(minutes=5)),
                ),
            ),
        )


def test_target_metadata_mismatch(sensor):

    candidate = make_candidate()

    candidate.observation.sensor_instance_id = "WRONG-SENSOR"

    with pytest.raises(
        ValueError,
        match="metadata mismatch",
    ):
        align(
            sensor,
            (candidate,),
        )


def test_future_target_in_feature_evidence(sensor):

    with pytest.raises(
        ValueError,
        match="Future target appears",
    ):
        align(
            sensor,
            (make_candidate(),),
            input_event_ids=frozenset({"EXT:target"}),
        )


def test_target_identity_and_timestamps(sensor):

    result = align(
        sensor,
        (make_candidate(),),
    )

    assert result["target_at"] == (TARGET_TIME.isoformat())

    assert result["actual_observed_at"] == (TARGET_TIME.isoformat())

    assert result["actual_assumed_available_at"] == (TARGET_TIME.isoformat())


def test_no_fabricated_landslide_label(sensor):

    result = align(
        sensor,
        (make_candidate(),),
    )

    assert result["landslide_event_label"] is None

    assert result["target_kind"] == "FUTURE_SENSOR_VALUE"

    assert result["production_approval"] is False


@pytest.fixture
def parent_dataset(tmp_path):

    directory = tmp_path / "parent"

    group_id = "HH-SITE-RESEARCH"

    def transform(origin, *, group_id):

        return {
            "environmental_feature_version": ("environmental-features-1.0.0"),
            "group_id": group_id,
            "scope": "RESEARCH_SITE",
            "target_zone_id": None,
            "forecast_origin": origin.isoformat(),
            "history_start": (origin - timedelta(days=7)).isoformat(),
            "source_origin": "EXTERNAL",
            "assessment_context": "RETROSPECTIVE",
            "data_purpose": "RESEARCH",
            "registry_version": "research-registry",
            "registry_sha256": "a" * 64,
            "spatial_config_sha256": "b" * 64,
            "feature_config_sha256": "c" * 64,
            "replay_policy_sha256": "d" * 64,
            "maximum_age_intervals": 2.0,
            "sensor_count": 1,
            "usable_sensor_count": 1,
            "stale_sensor_count": 0,
            "missing_sensor_count": 0,
            "degraded_sensor_count": 0,
            "feature_count": 1,
            "feature_schema": ["sensor_value"],
            "features": {
                "sensor_value": 0.25,
            },
            "input_event_ids": [
                "EXT:historical-one",
            ],
            "input_event_count": 1,
            "future_target_used": False,
            "model_training_authorized": False,
            "production_approval": False,
        }

    environment = SimpleNamespace(
        metadata={
            "source_file_sha256": {
                "moisture": "1" * 64,
                "rainfall": "2" * 64,
                "tilt": "3" * 64,
            },
        },
        assumptions=SimpleNamespace(
            summary=lambda: {
                "metadata_status": "PROVISIONAL",
            }
        ),
        replay=SimpleNamespace(
            snapshot=lambda origin, zone_ids: origin,
        ),
    )

    group = SimpleNamespace(
        scope="RESEARCH_SITE",
        target_zone_id=None,
        members=(SimpleNamespace(zone_id="HH-LOCATION-01"),),
    )

    builder = SimpleNamespace(
        get_group=lambda group_id: group,
        transform=transform,
        engineer=SimpleNamespace(
            registry_sha256="a" * 64,
        ),
        resolution={
            "registry_sha256": "a" * 64,
        },
    )

    export_environmental_dataset(
        environment=environment,
        builder=builder,
        group_id=group_id,
        start=ORIGIN,
        end=ORIGIN + timedelta(hours=1),
        stride_seconds=1800,
        output_directory=directory,
    )

    return directory


def test_completed_parent_manifest(parent_dataset):

    manifest = load_completed_manifest(parent_dataset)

    assert manifest["status"] == "COMPLETED"

    assert manifest["row_count"] == 2


def test_parent_file_integrity(parent_dataset):

    path = parent_dataset / FEATURE_FILENAME

    with path.open("ab") as file:
        file.write(b"unexpected-data")

    with pytest.raises(
        ValueError,
        match="file size mismatch",
    ):
        load_completed_manifest(parent_dataset)


def test_verified_parent_rows(parent_dataset):

    manifest = load_completed_manifest(parent_dataset)

    rows = list(
        iter_verified_feature_rows(
            parent_dataset,
            manifest,
        )
    )

    assert len(rows) == 2

    first, evidence = rows[0]

    assert first["feature_values"] == [0.25]

    assert evidence == frozenset({"EXT:historical-one"})


def test_parent_dataset_hash_mismatch(parent_dataset):

    manifest = load_completed_manifest(parent_dataset)

    manifest["dataset_sha256"] = "0" * 64

    with pytest.raises(
        ValueError,
        match="Parent dataset identity mismatch",
    ):
        list(
            iter_verified_feature_rows(
                parent_dataset,
                manifest,
            )
        )


def test_incomplete_parent_rejected(parent_dataset):

    path = parent_dataset / MANIFEST_FILENAME

    manifest = json.loads(path.read_text(encoding="utf-8"))

    manifest["status"] = "FAILED"

    path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="dataset is not complete",
    ):
        load_completed_manifest(parent_dataset)


def test_parent_with_target_leakage_rejected(
    parent_dataset,
):

    path = parent_dataset / MANIFEST_FILENAME

    manifest = json.loads(path.read_text(encoding="utf-8"))

    manifest["future_targets_included"] = True

    path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="Unexpected parent dataset status",
    ):
        load_completed_manifest(parent_dataset)
