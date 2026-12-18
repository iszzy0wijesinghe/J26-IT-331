"""Configurable environmental sensor relationships for GeoNex C3."""

import argparse
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from components.c3_forecasting.hollin_hill_config import (
    MOISTURE_COLUMNS,
    SOURCE_REFERENCE,
)
from components.c3_forecasting.hollin_hill_environment import (
    ENVIRONMENT_VERSION,
    RAINFALL_SENSOR_ID,
    RAINFALL_ZONE_ID,
    TILT_SENSOR_ID,
    TILT_ZONE_ID,
    EnvironmentalSourceAssumptions,
    build_environment_registry,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

SPATIAL_VERSION = "environmental-spatial-1.0.0"

HH_SITE_GROUP_ID = "HH-SITE-RESEARCH"

DEFAULT_CONFIG_PATH = "experiments/c3/research_runs/hh_environment_spatial_config.json"

DEFAULT_REPORT_PATH = "experiments/c3/research_runs/hh_environment_spatial_report.json"

SpatialScope = Literal[
    "ZONE",
    "RESEARCH_SITE",
]

SpatialRole = Literal[
    "LOCAL",
    "SHARED_CONTEXT",
    "RESEARCH_CONTEXT",
]

RelationshipStatus = Literal[
    "REGISTRY_ASSIGNED",
    "PROVISIONAL",
    "DOCUMENTED",
]


class SpatialMember(BaseModel):
    """Identify a sensor and its intended contextual role."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    zone_id: str = Field(min_length=1)

    sensor_instance_id: str = Field(min_length=1)

    role: SpatialRole

    relationship_status: RelationshipStatus

    evidence_reference: str | None = None

    @property
    def sensor_key(self) -> tuple[str, str]:

        return (
            self.zone_id,
            self.sensor_instance_id,
        )

    @model_validator(mode="after")
    def validate_relationship(self):

        if self.role == "LOCAL":
            if self.relationship_status != "REGISTRY_ASSIGNED":
                raise ValueError("Local sensors require registry assignment")

        else:
            if self.relationship_status == "REGISTRY_ASSIGNED":
                raise ValueError("Context sensors require an explicit relationship status")

            if not self.evidence_reference:
                raise ValueError(
                    "Context relationships require an evidence or assumption reference"
                )

        return self


class SpatialGroup(BaseModel):
    """Define a monitored zone or an exploratory research group."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    group_id: str = Field(min_length=1)

    scope: SpatialScope

    site_id: str = Field(min_length=1)

    target_zone_id: str | None = None

    members: tuple[SpatialMember, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_group(self):

        keys = [member.sensor_key for member in self.members]

        if len(set(keys)) != len(keys):
            raise ValueError("Duplicate sensor membership in spatial group")

        if self.scope == "ZONE":
            if not self.target_zone_id:
                raise ValueError("Zone group requires a target zone")

            local_members = [member for member in self.members if member.role == "LOCAL"]

            if not local_members:
                raise ValueError("Zone group requires at least one local sensor")

            for member in self.members:
                if member.role == "RESEARCH_CONTEXT":
                    raise ValueError(
                        "Research context cannot be assigned directly to a monitored zone"
                    )

                if member.role == "LOCAL":
                    if member.zone_id != self.target_zone_id:
                        raise ValueError("Local sensor zone mismatch")

                if member.role == "SHARED_CONTEXT":
                    if member.zone_id == self.target_zone_id:
                        raise ValueError("Same-zone sensors must use local role")

        else:
            if self.target_zone_id is not None:
                raise ValueError("Research-site group cannot declare an operational target zone")

            for member in self.members:
                if member.role != "RESEARCH_CONTEXT":
                    raise ValueError("Research-site members must use research context role")

        return self


class EnvironmentalSpatialConfig(BaseModel):
    """Versioned configuration of environmental sensor groups."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
    )

    configuration_version: str = Field(min_length=1)

    groups: tuple[SpatialGroup, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_configuration(self):

        group_ids = [group.group_id for group in self.groups]

        if len(set(group_ids)) != len(group_ids):
            raise ValueError("Duplicate spatial group IDs")

        target_zones = [group.target_zone_id for group in self.groups if group.scope == "ZONE"]

        if len(set(target_zones)) != len(target_zones):
            raise ValueError("Duplicate target-zone groups")

        return self


def configuration_sha256(
    value: BaseModel,
) -> str:

    content = json.dumps(
        value.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(content).hexdigest()


def build_hollin_hill_spatial_config() -> EnvironmentalSpatialConfig:
    """Preserve native zones and create a provisional site group."""

    groups = []

    site_members = []

    for location in MOISTURE_COLUMNS:
        zone_id = f"HH-LOCATION-{location}"

        sensor_id = f"HH-SM-{location}"

        groups.append(
            SpatialGroup(
                group_id=f"HH-ZONE-{location}",
                scope="ZONE",
                site_id="HOLLIN-HILL",
                target_zone_id=zone_id,
                members=(
                    SpatialMember(
                        zone_id=zone_id,
                        sensor_instance_id=sensor_id,
                        role="LOCAL",
                        relationship_status="REGISTRY_ASSIGNED",
                    ),
                ),
            )
        )

        site_members.append(
            SpatialMember(
                zone_id=zone_id,
                sensor_instance_id=sensor_id,
                role="RESEARCH_CONTEXT",
                relationship_status="PROVISIONAL",
                evidence_reference=(f"{SOURCE_REFERENCE}; common research-site analysis only"),
            )
        )

    site_members.extend(
        [
            SpatialMember(
                zone_id=RAINFALL_ZONE_ID,
                sensor_instance_id=RAINFALL_SENSOR_ID,
                role="RESEARCH_CONTEXT",
                relationship_status="PROVISIONAL",
                evidence_reference=(
                    f"{SOURCE_REFERENCE}; rain gauge contextual applicability requires verification"
                ),
            ),
            SpatialMember(
                zone_id=TILT_ZONE_ID,
                sensor_instance_id=TILT_SENSOR_ID,
                role="RESEARCH_CONTEXT",
                relationship_status="PROVISIONAL",
                evidence_reference=(
                    f"{SOURCE_REFERENCE}; "
                    "headscarp tilt cannot be assigned "
                    "to every moisture location"
                ),
            ),
        ]
    )

    groups.append(
        SpatialGroup(
            group_id=HH_SITE_GROUP_ID,
            scope="RESEARCH_SITE",
            site_id="HOLLIN-HILL",
            members=tuple(site_members),
        )
    )

    return EnvironmentalSpatialConfig(
        configuration_version=SPATIAL_VERSION,
        groups=tuple(groups),
    )


def load_spatial_config(
    path: str | Path,
) -> EnvironmentalSpatialConfig:

    content = Path(path).read_text(encoding="utf-8-sig")

    return EnvironmentalSpatialConfig.model_validate_json(content)


def resolve_spatial_group(
    group: SpatialGroup,
    registry: SensorRegistry,
) -> dict:
    """Resolve configured members against an existing registry."""

    members = []

    family_counts: dict[str, int] = {}

    local_family_counts: dict[str, int] = {}

    for member in group.members:
        sensor = registry.get_sensor(
            member.zone_id,
            member.sensor_instance_id,
        )

        if not sensor.enabled:
            raise ValueError(f"Disabled sensor in spatial group: {member.sensor_instance_id}")

        if sensor.backup_for_sensor_id is not None:
            raise ValueError(
                "Backup sensors must not be treated as independent environmental members"
            )

        family = registry.get_family(sensor.family)

        family_counts[sensor.family] = family_counts.get(sensor.family, 0) + 1

        if member.role == "LOCAL":
            local_family_counts[sensor.family] = (
                local_family_counts.get(
                    sensor.family,
                    0,
                )
                + 1
            )

        members.append(
            {
                "zone_id": member.zone_id,
                "sensor_instance_id": (member.sensor_instance_id),
                "device_id": sensor.device_id,
                "family": sensor.family,
                "canonical_unit": family.canonical_unit,
                "interval_seconds": sensor.interval_seconds,
                "role": member.role,
                "relationship_status": (member.relationship_status),
                "evidence_reference": (member.evidence_reference),
            }
        )

    provisional_members = sum(
        member.relationship_status == "PROVISIONAL" for member in group.members
    )

    return {
        "group_id": group.group_id,
        "scope": group.scope,
        "site_id": group.site_id,
        "target_zone_id": group.target_zone_id,
        "sensor_count": len(members),
        "family_count": len(family_counts),
        "family_counts": family_counts,
        "local_family_counts": local_family_counts,
        "local_sensor_count": sum(member.role == "LOCAL" for member in group.members),
        "context_sensor_count": sum(member.role != "LOCAL" for member in group.members),
        "provisional_member_count": provisional_members,
        "members": members,
        "spatial_mapping_verified": False,
        "research_feature_preparation_allowed": True,
        "model_training_authorized": False,
        "zone_risk_prediction_authorized": False,
        "production_approval": False,
    }


def resolve_spatial_configuration(
    config: EnvironmentalSpatialConfig,
    registry: SensorRegistry,
) -> dict:

    groups = [
        resolve_spatial_group(
            group,
            registry,
        )
        for group in config.groups
    ]

    return {
        "configuration_version": (config.configuration_version),
        "configuration_sha256": (configuration_sha256(config)),
        "registry_version": registry.version,
        "registry_sha256": (configuration_sha256(registry.config)),
        "assessment_context": "RETROSPECTIVE",
        "data_purpose": "RESEARCH",
        "group_count": len(groups),
        "zone_group_count": sum(group["scope"] == "ZONE" for group in groups),
        "research_site_group_count": sum(group["scope"] == "RESEARCH_SITE" for group in groups),
        "groups": groups,
        "spatial_mapping_verified": False,
        "source_metadata_verified": False,
        "model_training_authorized": False,
        "production_approval": False,
    }


def registry_from_environment_report(
    path: str | Path,
) -> SensorRegistry:

    report = json.loads(Path(path).read_text(encoding="utf-8-sig"))

    if report.get("environment_version") != ENVIRONMENT_VERSION:
        raise ValueError("Unsupported environmental report version")

    if report.get("data_purpose") != "RESEARCH":
        raise ValueError("Only research configurations are supported")

    source = report["source_assumptions"]

    assumptions = EnvironmentalSourceAssumptions(
        rainfall_kind=source["rainfall_kind"],
        rainfall_unit=source["rainfall_unit"],
        tilt_unit=source["tilt_unit"],
        rainfall_timezone=source["rainfall_timezone"],
        tilt_timezone=source["tilt_timezone"],
        rainfall_timestamp_is_interval_end=source["rainfall_timestamp_is_interval_end"],
        acknowledge_provisional_metadata=True,
    )

    registry = SensorRegistry(build_environment_registry(assumptions))

    actual_hash = configuration_sha256(registry.config)

    if registry.version != report["registry_version"]:
        raise ValueError("Environmental registry version mismatch")

    for source_name in (
        "moisture",
        "rainfall",
        "tilt",
    ):
        expected_hash = report["sources"][source_name]["ingestion"]["registry_sha256"]

        if actual_hash != expected_hash:
            raise ValueError(f"Environmental registry checksum mismatch: {source_name}")

    return registry


def write_json(
    path: str | Path,
    content: dict,
) -> None:

    path = Path(path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        json.dumps(
            content,
            indent=4,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> None:

    parser = argparse.ArgumentParser(
        description=("Configure environmental research sensor relationships")
    )

    parser.add_argument(
        "--ingestion-report",
        required=True,
    )

    parser.add_argument(
        "--config",
        help="Load an existing spatial configuration",
    )

    parser.add_argument(
        "--output",
        default=DEFAULT_CONFIG_PATH,
    )

    parser.add_argument(
        "--report",
        default=DEFAULT_REPORT_PATH,
    )

    args = parser.parse_args()

    registry = registry_from_environment_report(args.ingestion_report)

    if args.config:
        config = load_spatial_config(args.config)

    else:
        config = build_hollin_hill_spatial_config()

    result = resolve_spatial_configuration(
        config,
        registry,
    )

    if not args.config:
        write_json(
            args.output,
            config.model_dump(mode="json"),
        )

        print(
            "Spatial configuration:",
            args.output,
        )

    write_json(
        args.report,
        result,
    )

    print(
        json.dumps(
            result,
            indent=4,
            allow_nan=False,
        )
    )

    print(
        "Spatial resolution report:",
        args.report,
    )


if __name__ == "__main__":
    main()
