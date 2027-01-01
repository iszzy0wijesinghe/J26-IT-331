"""Refresh GeoNex C3 historical development datasets."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    model_validator,
)

from components.c3_forecasting.autonomous_learning_pipeline import (
    DEFAULT_PROFILE_PATH,
    load_autonomous_learning_config,
    validate_profile,
    write_json,
)
from components.c3_forecasting.config import (
    load_golden_schema,
)
from components.c3_forecasting.cross_sensor_config import (
    load_cross_sensor_config,
)
from components.c3_forecasting.feature_config import (
    load_feature_config,
)
from components.c3_forecasting.golden_reader import (
    GoldenDBReader,
)
from components.c3_forecasting.landslide_dataset_builder import (
    build_landslide_training_dataset,
)
from components.c3_forecasting.landslide_dataset_splitter import (
    build_landslide_split_report,
    load_landslide_split_policy,
)
from components.c3_forecasting.landslide_target_alignment import (
    build_landslide_alignment_report,
)
from components.c3_forecasting.live_data_readiness import (
    LiveReadinessConfig,
)
from components.c3_forecasting.model_lifecycle_manager import (
    load_json,
    verify_checksum,
)
from components.c3_forecasting.operational_dataset_builder import (
    OperationalDatasetConfig,
    read_operational_dataset,
)
from components.c3_forecasting.operational_dataset_splitter import (
    OperationalSplitConfig,
    build_operational_dataset_split,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    load_sensor_registry,
)
from database.session import create_database_engine
from shared.enums.domain import SourceOrigin

REFRESH_VERSION = "autonomous-dataset-refresh-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("autonomous_dataset_refresh_config.json")

DEFAULT_LEARNING_CONFIG_PATH = Path(__file__).with_name("autonomous_learning_config.json")


class AutonomousDatasetRefreshConfig(BaseModel):
    """Configuration for bounded historical reconstruction."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        strict=True,
    )

    policy_version: str

    enable_landslide_dataset_refresh: bool

    historical_window_seconds: int = Field(gt=0)

    forecast_origin_stride_seconds: int = Field(gt=0)

    candidate_horizons_seconds: list[int] = Field(min_length=1)

    maximum_origins: int = Field(gt=0)

    maximum_planned_examples: int = Field(gt=0)

    maximum_input_records: int = Field(gt=0)

    maximum_landslide_windows: int = Field(gt=0)

    operational_split_config_path: str | None = None

    landslide_split_policy_path: str

    @model_validator(mode="after")
    def validate_refresh_configuration(
        self,
    ) -> AutonomousDatasetRefreshConfig:

        horizons = self.candidate_horizons_seconds

        if any(horizon <= 0 for horizon in horizons):
            raise ValueError("Candidate forecast horizons must be positive")

        if len(horizons) != len(set(horizons)):
            raise ValueError("Duplicate candidate forecast horizons")

        if self.historical_window_seconds < self.forecast_origin_stride_seconds:
            raise ValueError("Historical window is shorter than origin stride")

        origins = (
            self.historical_window_seconds + self.forecast_origin_stride_seconds - 1
        ) // self.forecast_origin_stride_seconds

        if origins > self.maximum_origins:
            raise ValueError("Configured window exceeds maximum origin count")

        return self


def load_autonomous_dataset_refresh_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> AutonomousDatasetRefreshConfig:
    """Load the dataset refresh configuration."""

    return AutonomousDatasetRefreshConfig.model_validate(load_json(Path(path)))


def normalize_cutoff(
    value: datetime,
) -> datetime:
    """Normalize and validate an evidence cutoff."""

    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Dataset cutoff must be timezone-aware")

    cutoff = value.astimezone(UTC)

    if cutoff > datetime.now(UTC):
        raise ValueError("Dataset cutoff cannot be future-dated")

    return cutoff


def build_historical_window(
    *,
    cutoff: datetime,
    config: AutonomousDatasetRefreshConfig,
) -> tuple[datetime, datetime]:
    """Build a stable historical forecast-origin grid.

    The end is exclusive, and the longest requested
    target must mature before the evidence cutoff.
    """

    cutoff = normalize_cutoff(cutoff)

    stride = config.forecast_origin_stride_seconds

    maximum_horizon = max(config.candidate_horizons_seconds)

    latest_boundary = cutoff - timedelta(seconds=maximum_horizon)

    end_seconds = (int(latest_boundary.timestamp()) // stride) * stride

    end = datetime.fromtimestamp(
        end_seconds,
        tz=UTC,
    )

    start = end - timedelta(seconds=config.historical_window_seconds)

    if start >= end:
        raise ValueError("Invalid historical reconstruction window")

    return start, end


def assert_feature_configuration_compatible(
    profile: dict,
) -> None:
    """Prevent silent training-serving feature differences.

    The existing operational dataset builder currently
    uses the default feature and cross-sensor policies.
    """

    paths = profile["configuration_paths"]

    feature_path = paths.get("feature_config")

    cross_sensor_path = paths.get("cross_sensor_config")

    if feature_path is not None:
        configured = load_feature_config(Path(feature_path))

        default = load_feature_config()

        if configured.model_dump() != default.model_dump():
            raise ValueError(
                "Operational dataset builder does not yet support a differing feature configuration"
            )

    if cross_sensor_path is not None:
        configured = load_cross_sensor_config(Path(cross_sensor_path))

        default = load_cross_sensor_config()

        if configured.model_dump() != default.model_dump():
            raise ValueError(
                "Operational dataset builder does not yet "
                "support a differing cross-sensor configuration"
            )


def read_fresh_environmental_dataset(
    *,
    profile: dict,
    config: AutonomousDatasetRefreshConfig,
    cutoff: datetime,
) -> dict:
    """Reconstruct historical training examples from Golden DB."""

    assert_feature_configuration_compatible(profile)

    start, end = build_historical_window(
        cutoff=cutoff,
        config=config,
    )

    paths = profile["configuration_paths"]

    registry = SensorRegistry(load_sensor_registry(Path(paths["sensor_registry"])))

    golden_schema = load_golden_schema(Path(paths["golden_schema"]))

    dataset_configuration = OperationalDatasetConfig(
        source_origin=SourceOrigin(profile["source_origin"]),
        start_time=start,
        end_time=end,
        label_cutoff=cutoff,
        origin_stride_seconds=(config.forecast_origin_stride_seconds),
        horizons_seconds=tuple(sorted(config.candidate_horizons_seconds)),
        maximum_origins=(config.maximum_origins),
        maximum_planned_examples=(config.maximum_planned_examples),
        maximum_input_records=(config.maximum_input_records),
    )

    readiness_path = paths.get("readiness_config")

    readiness_config = (
        LiveReadinessConfig()
        if readiness_path is None
        else LiveReadinessConfig.model_validate(load_json(Path(readiness_path)))
    )

    engine = create_database_engine()

    try:
        reader = GoldenDBReader(
            engine=engine,
            config=golden_schema,
        )

        return read_operational_dataset(
            reader=reader,
            registry=registry,
            config=dataset_configuration,
            readiness_config=readiness_config,
        )

    finally:
        engine.dispose()


def verify_dataset_pair(
    *,
    dataset: dict,
    split: dict,
    source_origin: str,
    split_checksum_field: str,
) -> None:
    """Verify a dataset and its matching split."""

    verify_checksum(
        dataset,
        "dataset_sha256",
    )

    verify_checksum(
        split,
        split_checksum_field,
    )

    if dataset["source_origin"] != source_origin:
        raise ValueError("Dataset source mismatch")

    if split["source_origin"] != source_origin:
        raise ValueError("Split source mismatch")

    if split["parent_dataset_sha256"] != dataset["dataset_sha256"]:
        raise ValueError("Dataset split parent mismatch")

    if (
        dataset.get("production_approval") is not False
        or split.get("production_approval") is not False
    ):
        raise ValueError("Unexpected dataset production approval")


def publish_dataset_pair(
    *,
    dataset: dict,
    split: dict,
    dataset_path: Path,
    split_path: Path,
    source_origin: str,
    split_checksum_field: str,
) -> dict:
    """Persist a new dataset and split without overwriting."""

    verify_dataset_pair(
        dataset=dataset,
        split=split,
        source_origin=source_origin,
        split_checksum_field=split_checksum_field,
    )

    if dataset_path.exists() or split_path.exists():
        raise FileExistsError("Dataset output already exists")

    write_json(
        dataset_path,
        dataset,
    )

    write_json(
        split_path,
        split,
    )

    return {
        "dataset_path": str(dataset_path.resolve()),
        "split_path": str(split_path.resolve()),
        "dataset_sha256": dataset["dataset_sha256"],
        "split_sha256": split[split_checksum_field],
        "dataset_status": dataset["status"],
        "split_status": split["status"],
    }


def refresh_environmental_dataset(
    *,
    profile: dict,
    config: AutonomousDatasetRefreshConfig,
    cutoff: datetime,
    dataset_directory: Path,
    run_id: str,
) -> tuple[dict, dict]:
    """Build and split a new environmental training dataset."""

    dataset = read_fresh_environmental_dataset(
        profile=profile,
        config=config,
        cutoff=cutoff,
    )

    split_config = (
        OperationalSplitConfig()
        if config.operational_split_config_path is None
        else OperationalSplitConfig.model_validate(
            load_json(Path(config.operational_split_config_path))
        )
    )

    split = build_operational_dataset_split(
        dataset=dataset,
        config=split_config,
    )

    published = publish_dataset_pair(
        dataset=dataset,
        split=split,
        dataset_path=(dataset_directory / f"physical_dataset_{run_id}.json"),
        split_path=(dataset_directory / f"operational_split_{run_id}.json"),
        source_origin=profile["source_origin"],
        split_checksum_field="split_sha256",
    )

    result = {
        "status": ("ENVIRONMENTAL_DATASET_REFRESHED"),
        **published,
        "planned_example_count": dataset["planned_example_count"],
        "available_example_count": dataset["available_example_count"],
        "historical_snapshot_count": dataset["feature_snapshot_count"],
        "eligible_split_group_count": split["sufficient_split_group_count"],
    }

    return result, dataset


def refresh_landslide_dataset(
    *,
    profile: dict,
    config: AutonomousDatasetRefreshConfig,
    environmental_dataset: dict,
    outcome_report_path: str | None,
    cutoff: datetime,
    dataset_directory: Path,
    report_directory: Path,
    run_id: str,
) -> dict:
    """Generate supervised landslide candidates from outcomes."""

    if not config.enable_landslide_dataset_refresh:
        return {
            "status": "DISABLED",
            "candidate_example_count": 0,
            "eligible_split_group_count": 0,
        }

    if outcome_report_path is None:
        return {
            "status": ("AWAITING_VERIFIED_LANDSLIDE_OUTCOMES"),
            "candidate_example_count": 0,
            "eligible_split_group_count": 0,
        }

    outcome = load_json(Path(outcome_report_path))

    verify_checksum(
        outcome,
        "outcome_report_sha256",
    )

    snapshots = environmental_dataset["feature_snapshots"]

    alignment = build_landslide_alignment_report(
        snapshots=snapshots,
        outcome_report=outcome,
        source_origin=profile["source_origin"],
        horizons_seconds=(config.candidate_horizons_seconds),
        as_of=cutoff,
        maximum_windows=(config.maximum_landslide_windows),
    )

    verify_checksum(
        alignment,
        "alignment_report_sha256",
    )

    alignment_path = report_directory / "landslide_alignment.json"

    write_json(
        alignment_path,
        alignment,
    )

    dataset = build_landslide_training_dataset(
        alignment_report=alignment,
        outcome_report=outcome,
        snapshots=snapshots,
    )

    split_policy = load_landslide_split_policy(Path(config.landslide_split_policy_path))

    split = build_landslide_split_report(
        dataset=dataset,
        policy=split_policy,
    )

    published = publish_dataset_pair(
        dataset=dataset,
        split=split,
        dataset_path=(dataset_directory / f"landslide_candidate_dataset_{run_id}.json"),
        split_path=(dataset_directory / f"landslide_candidate_split_{run_id}.json"),
        source_origin=profile["source_origin"],
        split_checksum_field=("split_report_sha256"),
    )

    return {
        "status": ("LANDSLIDE_DATASET_REFRESHED"),
        **published,
        "alignment_report_path": str(alignment_path.resolve()),
        "candidate_example_count": dataset["candidate_example_count"],
        "candidate_positive_count": dataset["candidate_positive_count"],
        "candidate_negative_count": dataset["candidate_negative_count"],
        "eligible_split_group_count": split["eligible_candidate_group_count"],
    }


def run_autonomous_dataset_refresh(
    *,
    profile: dict,
    config: AutonomousDatasetRefreshConfig,
    outcome_report_path: str | None = None,
    cutoff: datetime | None = None,
    run_root: Path | None = None,
) -> dict:
    """Refresh both C3 development dataset streams."""

    validate_profile(profile)

    started_at = datetime.now(UTC)

    if cutoff is None:
        cutoff = started_at

    cutoff = normalize_cutoff(cutoff)

    source_origin = profile["source_origin"]

    run_id = (
        source_origin.lower()
        + "_"
        + started_at.strftime("%Y%m%d_%H%M%S_%f")
        + "_"
        + uuid4().hex[:8]
    )

    dataset_directory = Path(profile["storage_paths"]["operational_datasets"]).resolve()

    if run_root is None:
        run_root = (
            Path(profile["storage_paths"]["live_snapshots"]) / "autonomous_dataset_refresh_runs"
        )

    report_directory = (run_root / run_id).resolve()

    report_directory.mkdir(
        parents=True,
        exist_ok=False,
    )

    start, end = build_historical_window(
        cutoff=cutoff,
        config=config,
    )

    report = {
        "refresh_version": REFRESH_VERSION,
        "run_id": run_id,
        "source_origin": source_origin,
        "started_at": started_at.isoformat(),
        "dataset_cutoff": cutoff.isoformat(),
        "historical_start": start.isoformat(),
        "historical_end_exclusive": (end.isoformat()),
        "candidate_horizons_seconds": sorted(config.candidate_horizons_seconds),
        "policy": config.model_dump(mode="json"),
        "status": "RUNNING",
        "environmental": None,
        "landslide": None,
        "refreshed_dataset_count": 0,
        "eligible_split_group_count": 0,
        "models_trained": False,
        "golden_observations_modified": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
        "error": None,
    }

    try:
        (
            environmental,
            environmental_dataset,
        ) = refresh_environmental_dataset(
            profile=profile,
            config=config,
            cutoff=cutoff,
            dataset_directory=dataset_directory,
            run_id=run_id,
        )

        report["environmental"] = environmental

        report["refreshed_dataset_count"] += 1

        report["eligible_split_group_count"] += environmental["eligible_split_group_count"]

        landslide = refresh_landslide_dataset(
            profile=profile,
            config=config,
            environmental_dataset=(environmental_dataset),
            outcome_report_path=outcome_report_path,
            cutoff=cutoff,
            dataset_directory=dataset_directory,
            report_directory=report_directory,
            run_id=run_id,
        )

        report["landslide"] = landslide

        if landslide["status"] == "LANDSLIDE_DATASET_REFRESHED":
            report["refreshed_dataset_count"] += 1

        report["eligible_split_group_count"] += landslide["eligible_split_group_count"]

        report["status"] = (
            "COMPLETED_ELIGIBLE_DATASETS_AVAILABLE"
            if report["eligible_split_group_count"] > 0
            else "COMPLETED_NO_ELIGIBLE_TRAINING_GROUPS"
        )

    except Exception as error:
        report["status"] = "FAILED"

        report["error"] = f"{type(error).__name__}: {error}"

    completed_at = datetime.now(UTC)

    report["completed_at"] = completed_at.isoformat()

    report["duration_seconds"] = (completed_at - started_at).total_seconds()

    report["refresh_report_sha256"] = canonical_sha256(report)

    report_path = report_directory / "dataset_refresh_report.json"

    write_json(
        report_path,
        report,
    )

    return report


def main() -> None:
    """Execute one automatic dataset refresh."""

    parser = argparse.ArgumentParser(
        description=("GeoNex C3 autonomous historical dataset refresh")
    )

    parser.add_argument(
        "--profile",
        type=Path,
        default=DEFAULT_PROFILE_PATH,
    )

    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
    )

    parser.add_argument(
        "--learning-config",
        type=Path,
        default=DEFAULT_LEARNING_CONFIG_PATH,
    )

    parser.add_argument(
        "--run-root",
        type=Path,
        default=None,
    )

    args = parser.parse_args()

    profile = load_json(args.profile)

    config = load_autonomous_dataset_refresh_config(args.config)

    learning_config = load_autonomous_learning_config(args.learning_config)

    report = run_autonomous_dataset_refresh(
        profile=profile,
        config=config,
        outcome_report_path=(learning_config.landslide_outcome_report),
        run_root=args.run_root,
    )

    print(
        json.dumps(
            report,
            indent=4,
            ensure_ascii=False,
            allow_nan=False,
        )
    )

    if report["status"] == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
