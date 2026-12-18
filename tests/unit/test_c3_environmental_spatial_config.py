"""Tests for configurable environmental sensor relationships."""

import json

import pytest

from components.c3_forecasting.environmental_spatial_config import (
    HH_SITE_GROUP_ID,
    SPATIAL_VERSION,
    EnvironmentalSpatialConfig,
    SpatialGroup,
    SpatialMember,
    build_hollin_hill_spatial_config,
    configuration_sha256,
    load_spatial_config,
    resolve_spatial_configuration,
    resolve_spatial_group,
)
from components.c3_forecasting.hollin_hill_environment import (
    RAINFALL_SENSOR_ID,
    RAINFALL_ZONE_ID,
    EnvironmentalSourceAssumptions,
    build_environment_registry,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    UnknownSensorError,
)


@pytest.fixture
def registry():

    default_registry = SensorRegistry()

    assumptions = EnvironmentalSourceAssumptions(
        rainfall_kind="interval_amount",
        rainfall_unit=default_registry.get_family("rainfall_amount").canonical_unit,
        tilt_unit=default_registry.get_family("tilt").canonical_unit,
        rainfall_timezone="UTC",
        tilt_timezone="UTC",
        rainfall_timestamp_is_interval_end=True,
        acknowledge_provisional_metadata=True,
    )

    return SensorRegistry(build_environment_registry(assumptions))


@pytest.fixture
def config():

    return build_hollin_hill_spatial_config()


def make_local_member():

    return SpatialMember(
        zone_id="HH-LOCATION-01",
        sensor_instance_id="HH-SM-01",
        role="LOCAL",
        relationship_status="REGISTRY_ASSIGNED",
    )


def make_context_member():

    return SpatialMember(
        zone_id=RAINFALL_ZONE_ID,
        sensor_instance_id=RAINFALL_SENSOR_ID,
        role="SHARED_CONTEXT",
        relationship_status="PROVISIONAL",
        evidence_reference="Research assumption for testing",
    )


def test_default_configuration(config):

    assert config.configuration_version == SPATIAL_VERSION

    assert len(config.groups) == 6


def test_default_zone_groups(config):

    groups = [group for group in config.groups if group.scope == "ZONE"]

    assert len(groups) == 5

    assert all(len(group.members) == 1 for group in groups)


def test_default_research_site_group(config):

    group = next(group for group in config.groups if group.group_id == HH_SITE_GROUP_ID)

    assert group.scope == "RESEARCH_SITE"

    assert len(group.members) == 7

    assert group.target_zone_id is None


def test_no_automatic_rainfall_zone_assignment(config):

    zone_groups = [group for group in config.groups if group.scope == "ZONE"]

    assert all(
        member.sensor_instance_id != RAINFALL_SENSOR_ID
        for group in zone_groups
        for member in group.members
    )


def test_valid_local_member():

    member = make_local_member()

    assert member.role == "LOCAL"

    assert member.relationship_status == "REGISTRY_ASSIGNED"


def test_valid_context_member():

    member = make_context_member()

    assert member.role == "SHARED_CONTEXT"

    assert member.relationship_status == "PROVISIONAL"


def test_context_requires_reference():

    with pytest.raises(
        ValueError,
        match="require an evidence",
    ):
        SpatialMember(
            zone_id=RAINFALL_ZONE_ID,
            sensor_instance_id=RAINFALL_SENSOR_ID,
            role="SHARED_CONTEXT",
            relationship_status="PROVISIONAL",
        )


def test_context_cannot_claim_registry_assignment():

    with pytest.raises(
        ValueError,
        match="explicit relationship status",
    ):
        SpatialMember(
            zone_id=RAINFALL_ZONE_ID,
            sensor_instance_id=RAINFALL_SENSOR_ID,
            role="SHARED_CONTEXT",
            relationship_status="REGISTRY_ASSIGNED",
            evidence_reference="Research reference",
        )


def test_local_requires_registry_assignment():

    with pytest.raises(
        ValueError,
        match="require registry assignment",
    ):
        SpatialMember(
            zone_id="HH-LOCATION-01",
            sensor_instance_id="HH-SM-01",
            role="LOCAL",
            relationship_status="PROVISIONAL",
        )


def test_zone_requires_target():

    with pytest.raises(
        ValueError,
        match="requires a target zone",
    ):
        SpatialGroup(
            group_id="GROUP-01",
            scope="ZONE",
            site_id="HOLLIN-HILL",
            members=(make_local_member(),),
        )


def test_zone_requires_local_sensor():

    with pytest.raises(
        ValueError,
        match="at least one local sensor",
    ):
        SpatialGroup(
            group_id="GROUP-01",
            scope="ZONE",
            site_id="HOLLIN-HILL",
            target_zone_id="HH-LOCATION-01",
            members=(make_context_member(),),
        )


def test_local_zone_mismatch():

    with pytest.raises(
        ValueError,
        match="Local sensor zone mismatch",
    ):
        SpatialGroup(
            group_id="GROUP-01",
            scope="ZONE",
            site_id="HOLLIN-HILL",
            target_zone_id="HH-LOCATION-03",
            members=(make_local_member(),),
        )


def test_duplicate_sensor_membership():

    member = make_local_member()

    with pytest.raises(
        ValueError,
        match="Duplicate sensor membership",
    ):
        SpatialGroup(
            group_id="GROUP-01",
            scope="ZONE",
            site_id="HOLLIN-HILL",
            target_zone_id="HH-LOCATION-01",
            members=(
                member,
                member,
            ),
        )


def test_research_group_cannot_target_zone(config):

    data = config.groups[-1].model_dump()

    data["target_zone_id"] = "HH-LOCATION-01"

    with pytest.raises(
        ValueError,
        match="cannot declare",
    ):
        SpatialGroup.model_validate(data)


def test_research_group_rejects_local_role():

    with pytest.raises(
        ValueError,
        match="must use research context role",
    ):
        SpatialGroup(
            group_id="RESEARCH-01",
            scope="RESEARCH_SITE",
            site_id="HOLLIN-HILL",
            members=(make_local_member(),),
        )


def test_duplicate_group_ids(config):

    with pytest.raises(
        ValueError,
        match="Duplicate spatial group IDs",
    ):
        EnvironmentalSpatialConfig(
            configuration_version=SPATIAL_VERSION,
            groups=(
                config.groups[0],
                config.groups[0],
            ),
        )


def test_duplicate_target_zones(config):

    group = config.groups[0]

    duplicate = SpatialGroup.model_validate(
        {
            **group.model_dump(),
            "group_id": "DIFFERENT-GROUP-ID",
        }
    )

    with pytest.raises(
        ValueError,
        match="Duplicate target-zone groups",
    ):
        EnvironmentalSpatialConfig(
            configuration_version=SPATIAL_VERSION,
            groups=(
                group,
                duplicate,
            ),
        )


def test_successful_configuration_resolution(
    config,
    registry,
):

    result = resolve_spatial_configuration(
        config,
        registry,
    )

    assert result["group_count"] == 6

    assert result["zone_group_count"] == 5

    assert result["research_site_group_count"] == 1


def test_research_family_counts(config, registry):

    group = next(group for group in config.groups if group.group_id == HH_SITE_GROUP_ID)

    result = resolve_spatial_group(
        group,
        registry,
    )

    assert result["sensor_count"] == 7

    assert result["family_count"] == 3

    assert result["family_counts"] == {
        "soil_moisture": 5,
        "rainfall_amount": 1,
        "tilt": 1,
    }


def test_configurable_shared_rainfall(registry):

    group = SpatialGroup(
        group_id="EXPLORATORY-01",
        scope="ZONE",
        site_id="HOLLIN-HILL",
        target_zone_id="HH-LOCATION-01",
        members=(
            make_local_member(),
            make_context_member(),
        ),
    )

    result = resolve_spatial_group(
        group,
        registry,
    )

    assert result["sensor_count"] == 2

    assert result["local_sensor_count"] == 1

    assert result["context_sensor_count"] == 1

    assert result["provisional_member_count"] == 1

    assert result["zone_risk_prediction_authorized"] is False


def test_unknown_sensor_rejected(registry):

    group = SpatialGroup(
        group_id="INVALID-01",
        scope="ZONE",
        site_id="HOLLIN-HILL",
        target_zone_id="HH-LOCATION-01",
        members=(
            SpatialMember(
                zone_id="HH-LOCATION-01",
                sensor_instance_id="UNKNOWN-SENSOR",
                role="LOCAL",
                relationship_status="REGISTRY_ASSIGNED",
            ),
        ),
    )

    with pytest.raises(UnknownSensorError):
        resolve_spatial_group(
            group,
            registry,
        )


def test_disabled_sensor_rejected(config, registry):

    data = registry.config.model_dump()

    for sensor in data["sensors"]:
        if sensor["sensor_instance_id"] == "HH-SM-01":
            sensor["enabled"] = False

    disabled_registry = SensorRegistry(SensorRegistryConfig.model_validate(data))

    with pytest.raises(
        ValueError,
        match="Disabled sensor",
    ):
        resolve_spatial_group(
            config.groups[0],
            disabled_registry,
        )


def test_deterministic_configuration_hash(config):

    first = configuration_sha256(config)

    second = configuration_sha256(config)

    assert first == second

    assert len(first) == 64


def test_configuration_round_trip(tmp_path, config):

    path = tmp_path / "spatial_config.json"

    path.write_text(
        config.model_dump_json(indent=4),
        encoding="utf-8",
    )

    loaded = load_spatial_config(path)

    assert loaded == config

    assert configuration_sha256(loaded) == (configuration_sha256(config))


def test_documented_reference_not_automatic_approval(registry):

    member = SpatialMember(
        zone_id=RAINFALL_ZONE_ID,
        sensor_instance_id=RAINFALL_SENSOR_ID,
        role="RESEARCH_CONTEXT",
        relationship_status="DOCUMENTED",
        evidence_reference="Example supplied research reference",
    )

    group = SpatialGroup(
        group_id="DOCUMENTED-RESEARCH",
        scope="RESEARCH_SITE",
        site_id="HOLLIN-HILL",
        members=(member,),
    )

    result = resolve_spatial_group(
        group,
        registry,
    )

    assert result["spatial_mapping_verified"] is False

    assert result["model_training_authorized"] is False

    assert result["production_approval"] is False


def test_report_json_serializable(config, registry):

    result = resolve_spatial_configuration(
        config,
        registry,
    )

    encoded = json.dumps(
        result,
        allow_nan=False,
    )

    assert json.loads(encoded)["group_count"] == 6


def test_no_production_approval(config, registry):

    result = resolve_spatial_configuration(
        config,
        registry,
    )

    assert result["model_training_authorized"] is False

    assert result["spatial_mapping_verified"] is False

    assert result["production_approval"] is False

    assert all(group["production_approval"] is False for group in result["groups"])
