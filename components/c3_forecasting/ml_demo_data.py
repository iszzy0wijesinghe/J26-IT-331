
"""Synthetic-only development data for C3 ML smoke tests."""

import math
from datetime import UTC, datetime, timedelta

import numpy as np

from components.c3_forecasting.dataset_builder import (
    TrainingDataset,
    TrainingExample,
)
from shared.enums import SourceOrigin


def generate_demo_dataset(
    number_of_origins: int = 600,
    random_seed: int = 42,
) -> TrainingDataset:
    """Generate artificial forecasting examples.

    This dataset must never be presented as observed
    landslide or environmental field evidence.
    """

    if number_of_origins < 3:
        raise ValueError(
            "At least three origins are required"
        )

    rng = np.random.default_rng(
        random_seed
    )

    start = datetime(
        2026,
        1,
        1,
        tzinfo=UTC,
    )

    horizon_seconds = 900

    examples = []

    for index in range(number_of_origins):

        origin = start + timedelta(
            hours=index
        )

        phase = (
            2.0 * math.pi
            * (index % 24)
            / 24.0
        )

        moisture = float(
            rng.uniform(0.25, 0.75)
        )

        rainfall = float(
            rng.uniform(0.0, 35.0)
        )

        temperature = (
            27.0
            + 4.0 * math.sin(phase)
        )

        humidity = float(
            rng.uniform(50.0, 95.0)
        )

        previous = max(
            0.0,
            min(
                1.0,
                moisture
                - float(
                    rng.normal(0.01, 0.015)
                ),
            ),
        )

        rolling_mean = (
            moisture + previous
        ) / 2.0

        target_value = (
            moisture
            + 0.003 * rainfall
            - 0.001 * (temperature - 25.0)
            + float(
                rng.normal(0.0, 0.003)
            )
        )

        target_value = max(
            0.0,
            min(1.0, target_value),
        )

        target_at = (
            origin
            + timedelta(
                seconds=horizon_seconds
            )
        )

        available_at = (
            target_at
            + timedelta(seconds=5)
        )

        stored_at = (
            available_at
            + timedelta(seconds=5)
        )

        features = {
            "sensor__latest_value": moisture,

            "sensor__latest_value_age_seconds": 60.0,

            "sensor__latest_evidence_missing": 0,

            "sensor__previous_value": previous,

            "sensor__change_per_hour": (
                (moisture - previous) * 6.0
            ),

            "sensor__eligible_time_gap_seconds": 600.0,

            "sensor__eligible_evidence_count": 3,

            "sensor__w3600s_mean": rolling_mean,

            "sensor__hour_sin": math.sin(phase),

            "sensor__hour_cos": math.cos(phase),

            "context__rainfall_intensity__mean": (
                rainfall
            ),

            "context__temperature__mean": (
                temperature
            ),

            "context__humidity__mean": (
                None
                if index % 7 == 0
                else humidity
            ),

            "sensor__always_missing": None,

            "horizon_seconds": horizon_seconds,
        }

        examples.append(
            TrainingExample(
                zone_id="SYNTHETIC-Z01",

                sensor_instance_id=(
                    "SYNTHETIC-SM-001"
                ),

                family="soil_moisture",

                canonical_unit="fraction",

                source_origin=(
                    SourceOrigin.SYNTHETIC
                ),

                forecast_origin=origin,

                target_at=target_at,

                target_available_at=(
                    available_at
                ),

                target_stored_at=stored_at,

                horizon_seconds=horizon_seconds,

                features=features,

                target_value=target_value,

                input_event_ids=(
                    f"SYNTHETIC:INPUT:{index}",
                ),

                target_event_id=(
                    f"SYNTHETIC:TARGET:{index}"
                ),

                dataset_version="1.0.0",

                feature_version="1.0.0",

                registry_version="1.0.0",

                calibration_version=(
                    "synthetic-test-v1"
                ),

                cross_sensor_version="1.0.0",
            )
        )

    return TrainingDataset(
        dataset_version="1.0.0",

        label_cutoff=(
            examples[-1].target_stored_at
            + timedelta(hours=1)
        ),

        source_origin=SourceOrigin.SYNTHETIC,

        examples=tuple(examples),

        skipped_reasons={},
    )
