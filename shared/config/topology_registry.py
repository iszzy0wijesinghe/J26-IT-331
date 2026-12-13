"""Read-only validation of a configurable demo topology fixture.

This does NOT connect to devices, survey locations, authenticate packets, or
replace a production device registry. It intentionally allows any positive
number of zones/pipes; the two-arm JSON file is only a fixture.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class HubFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1)
    transport: Literal["LORA_DIRECT"]


class PipeFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    device_id: str = Field(min_length=1)
    kind: Literal["TYPE_A", "TYPE_B", "BACKUP"]
    transport: Literal["UART", "LORA_DIRECT"]
    hub_id: str | None = None
    independent_power: bool = False

    @model_validator(mode="after")
    def check_transport(self) -> "PipeFixture":
        if self.kind == "BACKUP":
            if self.transport != "LORA_DIRECT" or self.hub_id is not None:
                raise ValueError("Backup must use direct LoRa, not Hub transport")
            if not self.independent_power:
                raise ValueError("Backup must have independent power")
        elif self.transport != "UART" or not self.hub_id:
            raise ValueError("Type A/B primary pipes must have UART and hub_id")
        return self


class ZoneFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    zone_id: str = Field(min_length=1)
    build_status: Literal["PLANNED", "BUILT_UNVERIFIED", "VERIFIED"]
    hub: HubFixture
    pipes: list[PipeFixture] = Field(min_length=1)

    @model_validator(mode="after")
    def check_zone(self) -> "ZoneFixture":
        for pipe in self.pipes:
            if pipe.kind != "BACKUP" and pipe.hub_id != self.hub.device_id:
                raise ValueError("Primary pipe hub_id must match its zone Hub")
        return self


class TopologyFixture(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0"]
    purpose: Literal["DESIGN_ONLY_NOT_LIVE_DEVICE_REGISTRY"]
    gateway_device_id: str = Field(min_length=1)
    zones: list[ZoneFixture] = Field(min_length=1)

    @model_validator(mode="after")
    def check_unique_ids(self) -> "TopologyFixture":
        zone_ids = [zone.zone_id for zone in self.zones]
        if len(zone_ids) != len(set(zone_ids)):
            raise ValueError("zone_id values must be globally unique")
        ids = [self.gateway_device_id]
        for zone in self.zones:
            ids.append(zone.hub.device_id)
            ids.extend(pipe.device_id for pipe in zone.pipes)
        if len(ids) != len(set(ids)):
            raise ValueError("all fixture device_id values must be unique")
        return self


def load_topology_fixture(path: Path) -> TopologyFixture:
    """Validate one immutable JSON demo fixture; no external side effects."""
    return TopologyFixture.model_validate(json.loads(path.read_text(encoding="utf-8")))
