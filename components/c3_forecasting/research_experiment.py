"""Bound retrospective training experiments for GeoNex C3."""

import hashlib
import pickle
from dataclasses import dataclass

from components.c3_forecasting.ml_forecasting import (
    FittedMLModel,
)
from components.c3_forecasting.research_identity import (
    research_split_fingerprint,
)
from components.c3_forecasting.research_ml_training import (
    ResearchMLTrainingManager,
    ResearchMLTrainingResult,
)
from components.c3_forecasting.research_splitter import (
    ResearchDatasetSplit,
)

RESEARCH_EXPERIMENT_VERSION = "1.0.0"


def fitted_model_fingerprint(
    model: FittedMLModel,
) -> str:
    """Fingerprint a trusted, in-memory fitted model."""

    payload = pickle.dumps(
        model,
        protocol=pickle.HIGHEST_PROTOCOL,
    )

    return hashlib.sha256(payload).hexdigest()


def selected_model_fingerprints(
    result: ResearchMLTrainingResult,
) -> tuple[str, ...]:

    return tuple(
        fitted_model_fingerprint(group.selected_candidate.model)
        for group in result.groups
        if group.selected_candidate is not None
    )


@dataclass(frozen=True, slots=True)
class BoundResearchExperiment:
    """Validation-selected models bound to a dataset split."""

    training_result: ResearchMLTrainingResult

    split_sha256: str

    model_sha256: tuple[str, ...]

    experiment_version: str = RESEARCH_EXPERIMENT_VERSION

    production_approval: bool = False

    def summary(self) -> dict:
        return {
            "experiment_version": (self.experiment_version),
            "split_sha256": self.split_sha256,
            "selected_model_sha256": list(self.model_sha256),
            "trained_models": (self.training_result.trained_models),
            "selected_models": (self.training_result.selected_models),
            "assessment_context": "RETROSPECTIVE",
            "production_approval": False,
        }


def train_bound_experiment(
    manager: ResearchMLTrainingManager,
    split: ResearchDatasetSplit,
) -> BoundResearchExperiment:
    """Train candidates and bind the resulting experiment."""

    before = research_split_fingerprint(split)

    result = manager.train(split)

    after = research_split_fingerprint(split)

    if before != after:
        raise ValueError("Research dataset changed during training")

    return BoundResearchExperiment(
        training_result=result,
        split_sha256=after,
        model_sha256=selected_model_fingerprints(result),
    )


def verify_bound_experiment(
    experiment: BoundResearchExperiment,
    split: ResearchDatasetSplit,
) -> None:
    """Reject modified datasets or selected model objects."""

    if experiment.production_approval:
        raise ValueError("Unexpected production approval")

    if experiment.training_result.production_approval:
        raise ValueError("Training result cannot approve production")

    if experiment.training_result.assessment_context != "RETROSPECTIVE":
        raise ValueError("Invalid research assessment context")

    if experiment.experiment_version != RESEARCH_EXPERIMENT_VERSION:
        raise ValueError("Unsupported research experiment version")

    if research_split_fingerprint(split) != experiment.split_sha256:
        raise ValueError("Research dataset fingerprint mismatch")

    if selected_model_fingerprints(experiment.training_result) != experiment.model_sha256:
        raise ValueError("Selected model fingerprint mismatch")
