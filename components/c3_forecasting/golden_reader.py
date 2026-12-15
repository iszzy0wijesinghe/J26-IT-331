"""Read-only Golden Timeline data access for GeoNex C3."""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import MetaData, Table, select
from sqlalchemy.engine import Engine

from components.c3_forecasting.config import (
    GoldenSchemaConfig,
    load_golden_schema,
)
from shared.contracts.golden_timeline import GoldenObservation
from shared.enums import (
    C1CredibilityLabel,
    C4TrustLabel,
    SourceOrigin,
)


def validate_timestamp(
    value: datetime,
    field_name: str,
) -> datetime:
    """Require a timezone-aware timestamp."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be timezone-aware")

    return value


@dataclass(frozen=True, slots=True)
class GoldenRecord:
    """Golden observation with persistence metadata."""

    event_id: str
    source_origin: SourceOrigin
    stored_at: datetime
    observation: GoldenObservation

    def is_available_as_of(
        self,
        as_of: datetime,
    ) -> bool:
        """Check whether the record was known at forecast time."""

        validate_timestamp(as_of, "as_of")

        return (
            self.observation.observed_at <= as_of
            and self.observation.available_at <= as_of
            and self.stored_at <= as_of
        )

    @property
    def is_eligible(self) -> bool:
        """Check eligibility for environmental model inputs."""

        observation = self.observation

        return (
            observation.trust_label == C4TrustLabel.TRUSTED
            and observation.credibility_label
            in {
                C1CredibilityLabel.CLEAN,
                C1CredibilityLabel.VALID_EVENT,
            }
            and math.isfinite(observation.value)
            and not observation.is_estimated
        )


@dataclass(frozen=True, slots=True)
class RejectedGoldenRecord:
    """Preserve information about invalid database records."""

    event_id: str
    reason: str


@dataclass(slots=True)
class GoldenReadResult:
    """Separate valid, degraded and rejected evidence."""

    records: list[GoldenRecord]
    rejected_records: list[RejectedGoldenRecord]

    @property
    def eligible_records(self) -> list[GoldenRecord]:
        return [record for record in self.records if record.is_eligible]

    @property
    def degraded_records(self) -> list[GoldenRecord]:
        return [record for record in self.records if not record.is_eligible]

    @property
    def total_records(self) -> int:
        return len(self.records) + len(self.rejected_records)


class GoldenRowParser:
    """Convert database rows into shared Golden contracts."""

    def __init__(
        self,
        config: GoldenSchemaConfig | None = None,
    ) -> None:

        self.config = config or load_golden_schema()

    def parse(
        self,
        row: Mapping[str, Any],
    ) -> GoldenRecord:
        """Parse a database row using configurable mappings."""

        columns = self.config.columns
        fields = self.config.payload_fields

        def column(name: str) -> Any:
            return row[columns[name]]

        payload = column("payload")

        if not isinstance(payload, Mapping):
            raise ValueError("Golden payload must be a mapping")

        def required_field(name: str) -> Any:
            return payload[fields[name]]

        def optional_field(name: str) -> Any:
            return payload.get(fields[name])

        schema_version = column("schema_version")

        if schema_version not in self.config.supported_schema_versions:
            raise ValueError(f"Unsupported schema version: {schema_version}")

        if column("component") != self.config.filters.component:
            raise ValueError("Unexpected component")

        if column("event_type") != self.config.filters.event_type:
            raise ValueError("Unexpected event type")

        observation = GoldenObservation.model_validate(
            {
                "schema_version": schema_version,
                "golden_observation_id": required_field("golden_observation_id"),
                "source_observation_id": column("source_observation_id"),
                "zone_id": column("zone_id"),
                "device_id": column("device_id"),
                "sensor_instance_id": required_field("sensor_instance_id"),
                "observed_at": required_field("observed_at"),
                "available_at": required_field("available_at"),
                "value": required_field("value"),
                "unit": optional_field("unit"),
                "recovery_provenance": required_field("recovery_provenance"),
                "trust_label": required_field("trust_label"),
                "credibility_label": required_field("credibility_label"),
                "quality_score": optional_field("quality_score"),
                "is_estimated": required_field("is_estimated"),
                "c4_assessment_id": required_field("c4_assessment_id"),
                "c1_assessment_id": required_field("c1_assessment_id"),
                "c2_recovery_event_id": optional_field("c2_recovery_event_id"),
                "correlation_id": column("correlation_id"),
            }
        )

        if not math.isfinite(observation.value):
            raise ValueError("Golden observation value must be finite")

        validate_timestamp(
            observation.observed_at,
            "observed_at",
        )

        validate_timestamp(
            observation.available_at,
            "available_at",
        )

        if observation.available_at < observation.observed_at:
            raise ValueError("available_at cannot precede observed_at")

        stored_at = column("stored_at")

        if not isinstance(stored_at, datetime):
            raise ValueError("stored_at must be a datetime")

        validate_timestamp(
            stored_at,
            "stored_at",
        )

        if stored_at < observation.available_at:
            raise ValueError("stored_at cannot precede available_at")

        event_id = column("event_id")

        if not isinstance(event_id, str) or not event_id:
            raise ValueError("Invalid event_id")

        return GoldenRecord(
            event_id=event_id,
            source_origin=SourceOrigin(column("source_origin")),
            stored_at=stored_at,
            observation=observation,
        )

    def parse_many(
        self,
        rows: Sequence[Mapping[str, Any]],
        *,
        as_of: datetime,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
        sensor_instance_ids: Sequence[str] | None = None,
    ) -> GoldenReadResult:
        """Parse and causally filter multiple Golden records."""

        validate_timestamp(as_of, "as_of")

        if start_time is not None:
            validate_timestamp(start_time, "start_time")

        if end_time is not None:
            validate_timestamp(end_time, "end_time")

        if start_time is not None and end_time is not None and start_time >= end_time:
            raise ValueError("start_time must be earlier than end_time")

        records: list[GoldenRecord] = []
        rejected: list[RejectedGoldenRecord] = []

        sensor_filter = set(sensor_instance_ids) if sensor_instance_ids is not None else None

        seen_ids: set[str] = set()

        for row in rows:
            try:
                record = self.parse(row)

            except (ValueError, TypeError, KeyError) as error:
                event_id = row.get(
                    self.config.columns["event_id"],
                    "UNKNOWN",
                )

                rejected.append(
                    RejectedGoldenRecord(
                        event_id=str(event_id),
                        reason=str(error),
                    )
                )

                continue

            if not record.is_available_as_of(as_of):
                continue

            observation = record.observation

            if start_time is not None and observation.observed_at < start_time:
                continue

            if end_time is not None and observation.observed_at >= end_time:
                continue

            if sensor_filter is not None and observation.sensor_instance_id not in sensor_filter:
                continue

            if record.event_id in seen_ids:
                continue

            seen_ids.add(record.event_id)
            records.append(record)

        records.sort(
            key=lambda record: (
                record.observation.observed_at,
                record.observation.zone_id,
                record.observation.sensor_instance_id,
                record.observation.available_at,
                record.stored_at,
                record.event_id,
            )
        )

        return GoldenReadResult(
            records=records,
            rejected_records=rejected,
        )


class GoldenDBReader:
    """Read existing Golden evidence without writing data."""

    def __init__(
        self,
        engine: Engine,
        config: GoldenSchemaConfig | None = None,
    ) -> None:

        self.engine = engine
        self.config = config or load_golden_schema()

        self.parser = GoldenRowParser(self.config)

        self.table = Table(
            self.config.table_name,
            MetaData(),
            schema=self.config.database_schema,
            autoload_with=self.engine,
        )

        missing_columns = set(self.config.columns.values()) - set(self.table.columns.keys())

        if missing_columns:
            raise ValueError(f"Database is missing configured columns: {sorted(missing_columns)}")

    def read(
        self,
        *,
        as_of: datetime,
        source_origins: Sequence[SourceOrigin],
        zone_ids: Sequence[str] | None = None,
        sensor_instance_ids: Sequence[str] | None = None,
        start_time: datetime | None = None,
        end_time: datetime | None = None,
    ) -> GoldenReadResult:
        """Retrieve historical evidence available as of a time."""

        validate_timestamp(as_of, "as_of")

        if not source_origins:
            raise ValueError("At least one source origin must be selected")

        origins = [SourceOrigin(origin).value for origin in source_origins]

        if start_time is not None:
            validate_timestamp(start_time, "start_time")

        if end_time is not None:
            validate_timestamp(end_time, "end_time")

        if start_time is not None and end_time is not None and start_time >= end_time:
            raise ValueError("start_time must be earlier than end_time")

        columns = self.config.columns

        def col(name: str):
            return self.table.c[columns[name]]

        statement = select(self.table).where(
            col("component") == self.config.filters.component,
            col("event_type") == self.config.filters.event_type,
            col("stored_at") <= as_of,
            col("occurred_at") <= as_of,
            col("source_origin").in_(origins),
        )

        if zone_ids is not None:
            statement = statement.where(col("zone_id").in_(zone_ids))

        statement = statement.order_by(
            col("occurred_at"),
            col("stored_at"),
            col("event_id"),
        )

        with self.engine.connect() as connection:
            rows = connection.execute(statement).mappings().all()

        return self.parser.parse_many(
            rows,
            as_of=as_of,
            start_time=start_time,
            end_time=end_time,
            sensor_instance_ids=sensor_instance_ids,
        )
