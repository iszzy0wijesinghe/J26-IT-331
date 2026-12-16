"""Research-only numerical model inputs for GeoNex C3."""

import hashlib
import json
from dataclasses import dataclass

from components.c3_forecasting.feature_engineering import (
    FeatureValue,
)
from components.c3_forecasting.ml_forecasting import (
    MLTrainingGroup,
)
from components.c3_forecasting.research_dataset import (
    ResearchTrainingExample,
)


def research_model_identity(
    example: ResearchTrainingExample,
) -> str:
    """Bind model compatibility to retrospective policy."""

    payload = json.dumps(
        {
            "dataset_version": example.dataset_version,
            "replay_policy": (example.replay_policy_sha256),
            "feature_config": (example.feature_config_sha256),
            "registry": example.registry_sha256,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    return example.dataset_version + ":" + hashlib.sha256(payload).hexdigest()


@dataclass(frozen=True, slots=True)
class ResearchMLInput:
    """Numerical adapter, not authenticated runtime evidence."""

    research_example: ResearchTrainingExample

    @property
    def zone_id(self):
        return self.research_example.zone_id

    @property
    def sensor_instance_id(self):
        return self.research_example.sensor_instance_id

    @property
    def family(self):
        return self.research_example.family

    @property
    def canonical_unit(self):
        return self.research_example.canonical_unit

    @property
    def source_origin(self):
        return self.research_example.source_origin

    @property
    def forecast_origin(self):
        return self.research_example.forecast_origin

    @property
    def horizon_seconds(self):
        return self.research_example.requested_horizon_seconds

    @property
    def dataset_version(self):
        return research_model_identity(self.research_example)

    @property
    def feature_version(self):
        return self.research_example.feature_version

    @property
    def registry_version(self):
        return self.research_example.registry_version

    @property
    def calibration_version(self):
        return self.research_example.calibration_version

    @property
    def cross_sensor_version(self):
        return self.research_example.cross_sensor_version

    @property
    def features(self) -> dict[str, FeatureValue]:
        return dict(self.research_example.features)

    @property
    def target_value(self) -> float:
        return self.research_example.target_value

    @property
    def input_event_ids(self) -> tuple[str, ...]:
        return self.research_example.input_observation_ids

    @property
    def target_event_id(self) -> str:
        return self.research_example.target_observation_id

    @property
    def group(self) -> MLTrainingGroup:
        return MLTrainingGroup.from_example(self)
