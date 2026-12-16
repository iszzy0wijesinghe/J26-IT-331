"""External historical CSV ingestion for GeoNex C3."""

import argparse
import csv
import hashlib
import io
import json
import math
from collections import defaultdict
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from components.c3_forecasting.external_dataset_config import (
    ExternalDatasetConfig,
    load_external_dataset_config,
)
from components.c3_forecasting.external_evidence import (
    ExternalIngestionIssue,
    ExternalIngestionResult,
    ExternalMeasurementStatus,
    ExternalObservation,
)
from components.c3_forecasting.sensor_registry import (
    InvalidMeasurementError,
    SensorRegistry,
    UnknownSensorError,
    UnsupportedUnitError,
    load_sensor_registry,
)


def parse_external_timestamp(
    value: str,
    timestamp_format: str,
    source_timezone: str,
) -> datetime:
    """Parse historical timestamps and normalize to UTC."""

    parsed = datetime.strptime(
        value.strip(),
        timestamp_format,
    )

    # Explicit timezone offsets in the original
    # timestamps take precedence.

    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        return parsed.astimezone(UTC)

    timezone = ZoneInfo(source_timezone)

    # A naive local timestamp can be ambiguous
    # or nonexistent during daylight-saving changes.

    candidates = set()

    for fold in (0, 1):
        candidate = parsed.replace(
            tzinfo=timezone,
            fold=fold,
        )

        utc_candidate = candidate.astimezone(UTC)

        round_trip = utc_candidate.astimezone(timezone).replace(tzinfo=None)

        if round_trip == parsed:
            candidates.add(utc_candidate)

    if not candidates:
        raise ValueError("Nonexistent local timestamp")

    if len(candidates) > 1:
        raise ValueError("Ambiguous local timestamp; an explicit UTC offset is required")

    return next(iter(candidates))


def create_observation_id(
    *,
    dataset_id: str,
    source_file_sha256: str,
    mapping_sha256: str,
    registry_sha256: str,
    record_number: int,
    column_name: str,
) -> str:
    """Generate a deterministic external observation ID."""

    payload = json.dumps(
        [
            dataset_id,
            source_file_sha256,
            mapping_sha256,
            registry_sha256,
            record_number,
            column_name,
        ],
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")

    return "EXT:" + hashlib.sha256(payload).hexdigest()


class ExternalDatasetAdapter:
    """Validate external retrospective sensor evidence."""

    def __init__(
        self,
        registry: SensorRegistry,
        config: ExternalDatasetConfig,
    ) -> None:

        self.registry = registry

        self.config = config

        self._validate_mappings()

    def _validate_mappings(self) -> None:

        for mapping in self.config.sensors:
            sensor = self.registry.get_sensor(
                mapping.zone_id,
                mapping.sensor_instance_id,
            )

            if not sensor.enabled:
                raise ValueError(f"External sensor is disabled: {mapping.sensor_instance_id}")

            if sensor.device_id != mapping.device_id:
                raise ValueError("External device identity mismatch")

            if sensor.input_unit != mapping.input_unit:
                raise ValueError("External measurement unit mismatch")

    def ingest(
        self,
        path: str | Path,
        *,
        imported_at: datetime | None = None,
    ) -> ExternalIngestionResult:
        """Import a bounded CSV as retrospective evidence."""

        path = Path(path)

        imported_at = imported_at if imported_at is not None else datetime.now(UTC)

        if imported_at.tzinfo is None or imported_at.utcoffset() is None:
            raise ValueError("Import timestamp must be timezone-aware")

        imported_at = imported_at.astimezone(UTC)

        with path.open("rb") as file:
            raw_content = file.read(self.config.maximum_file_bytes + 1)

        if len(raw_content) > self.config.maximum_file_bytes:
            raise ValueError("External dataset file size limit exceeded")

        # Hash exactly the bytes that will be parsed.

        source_digest = hashlib.sha256(raw_content).hexdigest()

        mapping_bytes = json.dumps(
            self.config.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

        mapping_digest = hashlib.sha256(mapping_bytes).hexdigest()

        registry_bytes = json.dumps(
            self.registry.config.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")

        registry_digest = hashlib.sha256(registry_bytes).hexdigest()

        text = raw_content.decode(self.config.encoding)

        reader = csv.DictReader(
            io.StringIO(
                text,
                newline="",
            ),
            delimiter=self.config.delimiter,
            strict=True,
        )

        headers = reader.fieldnames

        if not headers:
            raise ValueError("External dataset has no CSV header")

        if len(set(headers)) != len(headers):
            raise ValueError("Duplicate CSV column names")

        required_columns = {
            self.config.timestamp_column,
            *(mapping.value_column for mapping in self.config.sensors),
        }

        missing_columns = required_columns - set(headers)

        if missing_columns:
            raise ValueError(f"Missing required CSV columns: {sorted(missing_columns)}")

        observations = []

        issues = []

        total_rows = 0

        for record_number, row in enumerate(
            reader,
            start=2,
        ):
            total_rows += 1

            if total_rows > self.config.maximum_rows:
                raise ValueError("External dataset row limit exceeded")

            if None in row or any(value is None for value in row.values()):
                issues.append(
                    ExternalIngestionIssue(
                        source_record_number=(record_number),
                        source_column=None,
                        reason="Malformed CSV record",
                    )
                )

                continue

            try:
                observed_at = parse_external_timestamp(
                    row[self.config.timestamp_column],
                    self.config.timestamp_format,
                    self.config.source_timezone,
                )

                if observed_at > imported_at:
                    raise ValueError("Observation occurs after import time")

            except ValueError as error:
                issues.append(
                    ExternalIngestionIssue(
                        source_record_number=(record_number),
                        source_column=(self.config.timestamp_column),
                        reason=str(error),
                    )
                )

                continue

            for mapping in self.config.sensors:
                sensor = self.registry.get_sensor(
                    mapping.zone_id,
                    mapping.sensor_instance_id,
                )

                family = self.registry.get_family(sensor.family)

                raw_value = row[mapping.value_column]

                value_text = raw_value.strip()

                missing_tokens = {token.strip().casefold() for token in mapping.missing_tokens}

                normalized = None

                if value_text.casefold() in missing_tokens:
                    status = ExternalMeasurementStatus.MISSING

                else:
                    try:
                        numeric_value = float(value_text)

                        if not math.isfinite(numeric_value):
                            raise ValueError("Non-finite measurement")

                        normalized = self.registry.normalize(
                            zone_id=mapping.zone_id,
                            sensor_instance_id=(mapping.sensor_instance_id),
                            device_id=mapping.device_id,
                            value=numeric_value,
                            unit=mapping.input_unit,
                        )

                        if normalized is None or not math.isfinite(normalized):
                            raise ValueError("Invalid normalized measurement")

                        status = ExternalMeasurementStatus.OBSERVED

                    except (
                        ValueError,
                        InvalidMeasurementError,
                        UnsupportedUnitError,
                        UnknownSensorError,
                    ) as error:
                        normalized = None

                        status = ExternalMeasurementStatus.INVALID

                        issues.append(
                            ExternalIngestionIssue(
                                source_record_number=(record_number),
                                source_column=(mapping.value_column),
                                reason=str(error),
                            )
                        )

                observations.append(
                    ExternalObservation(
                        observation_id=(
                            create_observation_id(
                                dataset_id=(self.config.dataset_id),
                                source_file_sha256=(source_digest),
                                mapping_sha256=(mapping_digest),
                                registry_sha256=(registry_digest),
                                record_number=record_number,
                                column_name=(mapping.value_column),
                            )
                        ),
                        dataset_id=self.config.dataset_id,
                        source_reference=(self.config.source_reference),
                        source_file_sha256=source_digest,
                        source_record_number=record_number,
                        source_column=(mapping.value_column),
                        zone_id=mapping.zone_id,
                        sensor_instance_id=(mapping.sensor_instance_id),
                        device_id=mapping.device_id,
                        family=sensor.family,
                        observed_at=observed_at,
                        imported_at=imported_at,
                        raw_value=raw_value,
                        input_unit=mapping.input_unit,
                        normalized_value=normalized,
                        canonical_unit=family.canonical_unit,
                        status=status,
                        mapping_version=(self.config.mapping_version),
                        registry_version=(self.registry.version),
                        calibration_version=(sensor.calibration_version),
                    )
                )

        # Repeated timestamps for the same sensor
        # are quarantined rather than counted twice.

        groups = defaultdict(list)

        for index, observation in enumerate(observations):
            key = (
                observation.zone_id,
                observation.sensor_instance_id,
                observation.observed_at,
            )

            groups[key].append(index)

        for indexes in groups.values():
            if len(indexes) <= 1:
                continue

            for index in indexes:
                observation = observations[index]

                observations[index] = replace(
                    observation,
                    status=(ExternalMeasurementStatus.CONFLICT),
                    normalized_value=None,
                )

                issues.append(
                    ExternalIngestionIssue(
                        source_record_number=(observation.source_record_number),
                        source_column=(observation.source_column),
                        reason=("Duplicate sensor timestamp; manual resolution required"),
                    )
                )

        observations.sort(
            key=lambda observation: (
                observation.observed_at,
                observation.zone_id,
                observation.sensor_instance_id,
                observation.source_record_number,
            )
        )

        return ExternalIngestionResult(
            dataset_id=self.config.dataset_id,
            dataset_name=self.config.dataset_name,
            source_reference=(self.config.source_reference),
            source_file_sha256=source_digest,
            mapping_sha256=mapping_digest,
            registry_sha256=registry_digest,
            imported_at=imported_at,
            total_source_rows=total_rows,
            observations=tuple(observations),
            issues=tuple(issues),
        )


def main() -> None:
    """Inspect an explicitly configured external dataset."""

    parser = argparse.ArgumentParser(description=("GeoNex C3 external historical dataset adapter"))

    parser.add_argument(
        "--csv",
        required=True,
    )

    parser.add_argument(
        "--mapping",
        required=True,
    )

    parser.add_argument(
        "--registry",
        required=True,
    )

    arguments = parser.parse_args()

    registry = SensorRegistry(load_sensor_registry(arguments.registry))

    config = load_external_dataset_config(arguments.mapping)

    adapter = ExternalDatasetAdapter(
        registry=registry,
        config=config,
    )

    result = adapter.ingest(arguments.csv)

    print(
        json.dumps(
            result.summary(),
            indent=4,
            allow_nan=False,
        )
    )

    print("\nFIRST 10 INGESTION ISSUES")

    for issue in result.issues[:10]:
        print(
            issue.source_record_number,
            issue.source_column,
            issue.reason,
        )


if __name__ == "__main__":
    main()
