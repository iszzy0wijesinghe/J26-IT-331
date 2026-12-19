"""Read-only execution service for C3 live feature snapshots."""

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from components.c3_forecasting.config import (
    GoldenSchemaConfig,
    load_golden_schema,
)
from components.c3_forecasting.feature_config import (
    FeatureConfig,
    load_feature_config,
)
from components.c3_forecasting.golden_reader import GoldenDBReader
from components.c3_forecasting.live_data_readiness import (
    LiveReadinessConfig,
    validate_forecast_origin,
    validate_source_origin,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
    read_live_feature_snapshot,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    load_sensor_registry,
)
from database.session import create_database_engine
from shared.enums.domain import SourceOrigin


def verify_snapshot_integrity(
    snapshot: dict[str, Any],
) -> None:
    """Verify the snapshot's deterministic content checksum."""

    expected = snapshot.get("snapshot_sha256")

    if not isinstance(expected, str) or len(expected) != 64:
        raise ValueError("Snapshot checksum is missing or invalid")

    payload = {key: value for key, value in snapshot.items() if key != "snapshot_sha256"}

    calculated = canonical_sha256(payload)

    if calculated != expected:
        raise ValueError("Snapshot integrity verification failed")


def capture_database_snapshot(
    *,
    registry: SensorRegistry,
    forecast_origin: datetime,
    source_origin: SourceOrigin,
    golden_config: GoldenSchemaConfig | None = None,
    readiness_config: LiveReadinessConfig | None = None,
    feature_config: FeatureConfig | None = None,
) -> dict[str, Any]:
    """Generate a feature snapshot using the shared database engine."""

    forecast_origin = validate_forecast_origin(
        forecast_origin,
    )

    source_origin = validate_source_origin(
        source_origin,
    )

    if golden_config is None:
        golden_config = load_golden_schema()

    if readiness_config is None:
        readiness_config = LiveReadinessConfig()

    if feature_config is None:
        feature_config = load_feature_config()

    engine = create_database_engine()

    try:
        reader = GoldenDBReader(
            engine=engine,
            config=golden_config,
        )

        snapshot = read_live_feature_snapshot(
            reader=reader,
            registry=registry,
            forecast_origin=forecast_origin,
            source_origin=source_origin,
            readiness_config=readiness_config,
            feature_config=feature_config,
        )

        verify_snapshot_integrity(snapshot)

        return snapshot

    finally:
        engine.dispose()


def write_snapshot(
    snapshot: dict[str, Any],
    output_path: str | Path,
) -> Path:
    """Write a verified snapshot without overwriting an existing file."""

    verify_snapshot_integrity(snapshot)

    output = Path(output_path)

    encoded = json.dumps(
        snapshot,
        indent=4,
        ensure_ascii=False,
        allow_nan=False,
    )

    output.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    created = False

    try:
        with output.open(
            "x",
            encoding="utf-8",
        ) as stream:
            created = True

            stream.write(encoded)
            stream.write("\n")

    except OSError:
        if created:
            output.unlink(missing_ok=True)

        raise

    return output


def load_verified_snapshot(
    snapshot_path: str | Path,
) -> dict[str, Any]:
    """Load a previously generated and verified feature snapshot."""

    path = Path(snapshot_path)

    snapshot = json.loads(
        path.read_text(
            encoding="utf-8-sig",
        )
    )

    if not isinstance(snapshot, dict):
        raise ValueError("Snapshot must contain a JSON object")

    verify_snapshot_integrity(snapshot)

    return snapshot


def build_snapshot_summary(
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Create a concise execution summary."""

    verify_snapshot_integrity(snapshot)

    return {
        "snapshot_version": snapshot["snapshot_version"],
        "source_origin": snapshot["source_origin"],
        "forecast_origin": snapshot["forecast_origin"],
        "history_start": snapshot["history_start"],
        "status": snapshot["status"],
        "database_snapshot_completed": True,
        "registered_sensor_count": snapshot["registered_sensor_count"],
        "ready_primary_sensor_count": snapshot["ready_primary_sensor_count"],
        "selected_sensor_count": snapshot["selected_sensor_count"],
        "generated_feature_row_count": snapshot["generated_feature_row_count"],
        "feature_issue_count": snapshot["feature_issue_count"],
        "source_evidence_point_count": snapshot["source_evidence_point_count"],
        "rejected_record_count": snapshot["rejected_record_count"],
        "predictions_generated": snapshot["predictions_generated"],
        "forecasting_authorized": snapshot["forecasting_authorized"],
        "automatic_warning_authorized": snapshot["automatic_warning_authorized"],
        "production_approval": snapshot["production_approval"],
        "snapshot_sha256": snapshot["snapshot_sha256"],
    }


def parse_forecast_origin(
    value: str | None,
) -> datetime:
    """Parse a supplied forecast origin or use the current UTC time."""

    if value is None:
        return datetime.now(UTC)

    parsed = datetime.fromisoformat(value)

    return validate_forecast_origin(parsed)


def build_argument_parser() -> argparse.ArgumentParser:
    """Create the live feature snapshot command."""

    parser = argparse.ArgumentParser(
        description=("Generate a read-only GeoNex Golden DB feature snapshot")
    )

    parser.add_argument(
        "--source-origin",
        choices=[origin.value for origin in SourceOrigin if origin != SourceOrigin.EXTERNAL],
        default=SourceOrigin.PHYSICAL_DEMO.value,
        help="Select one source without mixing evidence types.",
    )

    parser.add_argument(
        "--as-of",
        default=None,
        help="Timezone-aware forecast origin. Defaults to current UTC.",
    )

    parser.add_argument(
        "--registry",
        type=Path,
        default=None,
        help="Optional custom sensor registry JSON file.",
    )

    parser.add_argument(
        "--golden-schema",
        type=Path,
        default=None,
        help="Optional custom Golden DB column mapping.",
    )

    parser.add_argument(
        "--readiness-config",
        type=Path,
        default=None,
        help="Optional live readiness policy JSON file.",
    )

    parser.add_argument(
        "--feature-config",
        type=Path,
        default=None,
        help="Optional feature generation configuration JSON file.",
    )

    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="Output JSON snapshot path. Must not already exist.",
    )

    return parser


def main(
    argv: list[str] | None = None,
) -> int:
    """Execute the live Golden database snapshot command."""

    parser = build_argument_parser()
    arguments = parser.parse_args(argv)

    try:
        if arguments.output.exists():
            raise FileExistsError(f"Output already exists: {arguments.output}")

        forecast_origin = parse_forecast_origin(
            arguments.as_of,
        )

        source_origin = SourceOrigin(
            arguments.source_origin,
        )

        if arguments.registry is None:
            registry = SensorRegistry()

        else:
            registry = SensorRegistry(load_sensor_registry(arguments.registry))

        if arguments.golden_schema is None:
            golden_config = load_golden_schema()

        else:
            golden_config = load_golden_schema(
                arguments.golden_schema,
            )

        if arguments.readiness_config is None:
            readiness_config = LiveReadinessConfig()

        else:
            readiness_config = LiveReadinessConfig.model_validate_json(
                arguments.readiness_config.read_text(
                    encoding="utf-8-sig",
                )
            )

        if arguments.feature_config is None:
            feature_config = load_feature_config()

        else:
            feature_config = FeatureConfig.model_validate_json(
                arguments.feature_config.read_text(
                    encoding="utf-8-sig",
                )
            )

        snapshot = capture_database_snapshot(
            registry=registry,
            forecast_origin=forecast_origin,
            source_origin=source_origin,
            golden_config=golden_config,
            readiness_config=readiness_config,
            feature_config=feature_config,
        )

        output = write_snapshot(
            snapshot,
            arguments.output,
        )

        summary = build_snapshot_summary(snapshot)

        print(
            json.dumps(
                summary,
                indent=4,
                ensure_ascii=False,
            )
        )

        print(f"Live Golden DB snapshot: {output}")

        return 0

    except SQLAlchemyError as error:
        print(
            (
                "[ERROR] Golden DB snapshot failed: "
                f"{type(error).__name__}. "
                "Run the C3 database check and verify configuration."
            ),
            file=sys.stderr,
        )

        return 1

    except (OSError, ValueError) as error:
        print(
            f"[ERROR] {error}",
            file=sys.stderr,
        )

        return 1


if __name__ == "__main__":
    raise SystemExit(main())
