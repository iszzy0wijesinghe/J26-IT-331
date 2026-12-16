"""Configurable external historical datasets for GeoNex C3."""

import codecs
import json
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class ExternalSensorMapping(BaseModel):
    """Map an external CSV column to a registered sensor."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    value_column: str = Field(min_length=1)

    zone_id: str = Field(min_length=1)

    sensor_instance_id: str = Field(min_length=1)

    device_id: str = Field(min_length=1)

    input_unit: str = Field(min_length=1)

    missing_tokens: tuple[str, ...] = (
        "",
        "NA",
        "NaN",
        "NULL",
    )


class ExternalDatasetConfig(BaseModel):
    """Configuration for retrospective CSV data ingestion."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    mapping_version: str = Field(min_length=1)

    dataset_id: str = Field(min_length=1)

    dataset_name: str = Field(min_length=1)

    source_reference: str = Field(min_length=1)

    source_origin: Literal["EXTERNAL"] = "EXTERNAL"

    data_purpose: Literal["RESEARCH"] = "RESEARCH"

    timestamp_column: str = Field(min_length=1)

    timestamp_format: str = Field(min_length=1)

    source_timezone: str = "UTC"

    delimiter: str = ","

    encoding: str = "utf-8-sig"

    maximum_rows: int = Field(
        default=1_000_000,
        gt=0,
    )

    maximum_file_bytes: int = Field(
        default=100_000_000,
        gt=0,
    )

    sensors: tuple[ExternalSensorMapping, ...]

    @field_validator("source_timezone")
    @classmethod
    def validate_timezone(
        cls,
        value: str,
    ) -> str:

        try:
            ZoneInfo(value)

        except ZoneInfoNotFoundError as error:
            raise ValueError(f"Unknown timezone: {value}") from error

        return value

    @field_validator("delimiter")
    @classmethod
    def validate_delimiter(
        cls,
        value: str,
    ) -> str:

        if len(value) != 1 or value in "\r\n":
            raise ValueError("CSV delimiter must be one character")

        return value

    @field_validator("encoding")
    @classmethod
    def validate_encoding(
        cls,
        value: str,
    ) -> str:

        try:
            codecs.lookup(value)

        except LookupError as error:
            raise ValueError(f"Unknown file encoding: {value}") from error

        return value

    @model_validator(mode="after")
    def validate_sensor_mappings(self):

        if not self.sensors:
            raise ValueError("At least one sensor mapping is required")

        columns = set()

        identities = set()

        for sensor in self.sensors:
            if sensor.value_column == self.timestamp_column:
                raise ValueError("Timestamp and measurement columns must be different")

            if sensor.value_column in columns:
                raise ValueError("Duplicate measurement column")

            key = (
                sensor.zone_id,
                sensor.sensor_instance_id,
            )

            if key in identities:
                raise ValueError("Duplicate sensor identity")

            columns.add(sensor.value_column)

            identities.add(key)

        return self


def load_external_dataset_config(
    path: str | Path,
) -> ExternalDatasetConfig:
    """Load an explicitly selected dataset mapping."""

    with Path(path).open(
        "r",
        encoding="utf-8",
    ) as file:
        data = json.load(file)

    return ExternalDatasetConfig.model_validate(data)
