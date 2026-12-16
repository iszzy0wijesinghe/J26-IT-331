"""Real Hollin Hill moisture ingestion for GeoNex C3."""

import argparse
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from components.c3_forecasting.external_dataset_adapter import (
    ExternalDatasetAdapter,
)
from components.c3_forecasting.external_evidence import (
    ExternalIngestionResult,
)
from components.c3_forecasting.historical_replay import (
    HistoricalReplayEngine,
)
from components.c3_forecasting.hollin_hill_config import (
    build_hollin_hill_registry,
    build_moisture_mapping,
    build_research_metadata,
)
from components.c3_forecasting.replay_config import (
    ReplayConfig,
    load_replay_config,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
)

EXPECTED_MOISTURE_SHA256 = "45c88dca4ff2c346b723ab3e895474edff2c4b70b8a18cabf90d544b8bef3d58"


@dataclass(frozen=True, slots=True)
class HollinHillResearchData:
    registry: SensorRegistry

    ingestion: ExternalIngestionResult

    replay: HistoricalReplayEngine

    metadata: dict

    production_approval: bool = False

    def summary(self) -> dict:

        sensor_counts = {}

        for observation in self.ingestion.observations:
            sensor = observation.sensor_instance_id

            if sensor not in sensor_counts:
                sensor_counts[sensor] = {
                    "total": 0,
                    "eligible": 0,
                    "unavailable": 0,
                }

            counts = sensor_counts[sensor]

            counts["total"] += 1

            if observation.is_eligible_for_research:
                counts["eligible"] += 1

            else:
                counts["unavailable"] += 1

        for counts in sensor_counts.values():
            counts["eligible_fraction"] = (
                counts["eligible"] / counts["total"] if counts["total"] else None
            )

        return {
            "research_metadata": self.metadata,
            "ingestion": self.ingestion.summary(),
            "sensor_counts": sensor_counts,
            "replay_configuration": (self.replay.config.model_dump(mode="json")),
            "replay_policy_sha256": (self.replay.policy_sha256),
            "production_approval": False,
        }


def build_hollin_hill_replay_config(
    *,
    origin_stride_seconds: int = 3600,
    maximum_origins: int = 10000,
) -> ReplayConfig:
    """Configure initial hourly forecast origins."""

    data = load_replay_config().model_dump()

    data.update(
        {
            "replay_version": ("hollin-hill-replay-1.0.0"),
            "availability_policy": ("ASSUMED_FIXED_DELAY"),
            "assumed_availability_delay_seconds": 0,
            "lookback_seconds": 604800,
            "origin_stride_seconds": (origin_stride_seconds),
            "candidate_horizons_seconds": [
                1800,
                3600,
                10800,
                21600,
                43200,
                86400,
            ],
            "target_alignment_policy": "EXACT",
            "target_tolerance_seconds": 0,
            "minimum_eligible_history_points": 48,
            "maximum_origins": maximum_origins,
        }
    )

    return ReplayConfig.model_validate(data)


def ingest_hollin_hill_moisture(
    path: str | Path,
    *,
    imported_at: datetime | None = None,
    expected_source_sha256: str = (EXPECTED_MOISTURE_SHA256),
    replay_config: ReplayConfig | None = None,
) -> HollinHillResearchData:
    """Load the identified historical moisture source."""

    if len(expected_source_sha256) != 64 or any(
        character not in "0123456789abcdef" for character in expected_source_sha256.lower()
    ):
        raise ValueError("Expected source SHA-256 must be hexadecimal")

    registry = SensorRegistry(build_hollin_hill_registry())

    mapping = build_moisture_mapping()

    adapter = ExternalDatasetAdapter(
        registry=registry,
        config=mapping,
    )

    ingestion = adapter.ingest(
        path,
        imported_at=imported_at,
    )

    if ingestion.source_file_sha256 != expected_source_sha256.lower():
        raise ValueError("Hollin Hill moisture source checksum mismatch")

    if not ingestion.observations:
        raise ValueError("Hollin Hill source contains no observations")

    config = replay_config if replay_config is not None else build_hollin_hill_replay_config()

    replay = HistoricalReplayEngine(
        [ingestion],
        config=config,
    )

    metadata = build_research_metadata()

    metadata["source_file_sha256"] = ingestion.source_file_sha256

    metadata["availability_assumption"] = config.availability_policy

    metadata["assumed_availability_delay_seconds"] = config.assumed_availability_delay_seconds

    return HollinHillResearchData(
        registry=registry,
        ingestion=ingestion,
        replay=replay,
        metadata=metadata,
    )


def main() -> None:

    parser = argparse.ArgumentParser(description="Ingest Hollin Hill moisture observations")

    parser.add_argument(
        "--csv",
        required=True,
    )

    parser.add_argument(
        "--output",
        default=("experiments/c3/research_runs/hollin_hill_ingestion.json"),
    )

    args = parser.parse_args()

    result = ingest_hollin_hill_moisture(args.csv)

    output = json.dumps(
        result.summary(),
        indent=4,
        allow_nan=False,
    )

    path = Path(args.output)

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        output + "\n",
        encoding="utf-8",
    )

    print(output)

    print("Ingestion report saved:", path)


if __name__ == "__main__":
    main()
