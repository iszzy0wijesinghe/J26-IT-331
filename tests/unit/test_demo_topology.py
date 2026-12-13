"""Non-hardware fixture tests for dynamic arm topology."""

from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from shared.config.topology_registry import TopologyFixture, load_topology_fixture


FIXTURE = (
    Path(__file__).resolve().parents[2] / "configs" / "demo" / "two_arm_topology.json"
)


def fixture_data() -> dict:
    return load_topology_fixture(FIXTURE).model_dump()


def test_final_two_arm_fixture_is_descriptive_not_live() -> None:
    model = load_topology_fixture(FIXTURE)
    assert model.purpose == "DESIGN_ONLY_NOT_LIVE_DEVICE_REGISTRY"
    assert [zone.zone_id for zone in model.zones] == ["Z01", "Z02"]
    assert model.zones[0].build_status == "BUILT_UNVERIFIED"
    assert model.zones[1].build_status == "PLANNED"
    assert all(len(zone.pipes) == 3 for zone in model.zones)


def test_topology_is_not_hardcoded_to_two_zones() -> None:
    data = fixture_data()
    one_zone = deepcopy(data)
    one_zone["zones"] = one_zone["zones"][:1]
    assert len(TopologyFixture.model_validate(one_zone).zones) == 1
    three_zones = deepcopy(data)
    extra = deepcopy(three_zones["zones"][0])
    extra["zone_id"] = "Z03"
    extra["hub"]["device_id"] = "Z03-HUB-01"
    for pipe in extra["pipes"]:
        pipe["device_id"] = pipe["device_id"].replace("Z01", "Z03")
        if pipe["hub_id"] is not None:
            pipe["hub_id"] = "Z03-HUB-01"
    three_zones["zones"].append(extra)
    assert len(TopologyFixture.model_validate(three_zones).zones) == 3


def test_duplicate_device_id_is_rejected() -> None:
    data = fixture_data()
    data["zones"][1]["pipes"][0]["device_id"] = "Z01-A-01"
    with pytest.raises(ValidationError, match="unique"):
        TopologyFixture.model_validate(data)


def test_primary_pipe_must_use_uart_to_own_hub() -> None:
    data = fixture_data()
    data["zones"][0]["pipes"][0]["transport"] = "LORA_DIRECT"
    with pytest.raises(ValidationError, match="UART"):
        TopologyFixture.model_validate(data)


def test_backup_must_have_independent_power_and_direct_lora() -> None:
    data = fixture_data()
    data["zones"][0]["pipes"][2]["independent_power"] = False
    with pytest.raises(ValidationError, match="independent power"):
        TopologyFixture.model_validate(data)


def test_unknown_fields_rejected_instead_of_silently_ignored() -> None:
    data = fixture_data()
    data["zones"][0]["coverage_radius_km"] = 10
    with pytest.raises(ValidationError):
        TopologyFixture.model_validate(data)
