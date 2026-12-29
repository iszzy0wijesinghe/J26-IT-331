"""Inference for the pinned C1 V2 candidate. No file discovery, training or DB access.

Load once from a trusted directory. Only the reviewed Git blobs are accepted.
Pass the unmodified RuntimeFeatures from the eligible C1 assembly path. The
caller retains source_origin, packet, cutoff and C4 linkage alongside the result.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from math import fsum, isfinite
from numbers import Real
from pathlib import Path
from types import MappingProxyType
from typing import Final

from components.c1_credibility.feature_schema import (
    CLASS_NAMES,
    FEATURE_NAMES,
    MODEL_VERSION,
    validate_manifest,
)
from components.c1_credibility.runtime_features import RuntimeFeatures
from shared.enums import C1ContextStatus, C1CredibilityLabel, ProcessingStatus

SOURCE_COMMIT: Final = "2a2699f49141903cec0f1ad75c2e8aaeb2b2b48f"
MODEL_SHA256: Final = "4e14f3a30e85534477d64a996d397eb0043e835ec35efa85831644a108a24508"
MANIFEST_SHA256: Final = "b2300975e3c7ec3079207e01a7b8390cc24ee79a82f62701dba746d6e12ea322"
XGB_VERSION: Final = "3.4.1"
BEST_ITERATION: Final = 98
ITERATION_RANGE: Final = (0, BEST_ITERATION + 1)
FEATURE_TYPES: Final = tuple("int" if i in (5, 9, 10, 16) else "float" for i in range(17))
_LABELS = tuple(C1CredibilityLabel(name) for name in CLASS_NAMES)
type _Predictor = Callable[[tuple[float, ...]], object]


class InferenceError(RuntimeError):
    """Processing failure, never a credibility label or a successful receipt."""

    def __init__(self, status: ProcessingStatus, code: str, reasons: tuple[str, ...] = ()) -> None:
        self.status = status
        self.code = code
        self.reasons = reasons
        super().__init__(", ".join((code, *reasons)))


@dataclass(frozen=True, slots=True)
class ModelIdentity:
    model_version: str = MODEL_VERSION
    source_commit: str = SOURCE_COMMIT
    model_sha256: str = MODEL_SHA256
    manifest_sha256: str = MANIFEST_SHA256
    xgboost_version: str = XGB_VERSION
    best_iteration: int = BEST_ITERATION
    iteration_range: tuple[int, int] = ITERATION_RANGE


@dataclass(frozen=True, slots=True)
class Prediction:
    observation_id: str
    correlation_id: str | None
    test_run_id: str | None
    voltage_reference: str
    context_status: C1ContextStatus
    reason_codes: tuple[str, ...]
    credibility_label: C1CredibilityLabel
    confidence: float
    class_probabilities: Mapping[C1CredibilityLabel, float]
    model: ModelIdentity

    def assessment_fields(self) -> dict[str, object]:
        """C1.5 supplies schema_version, assessment_id, generated_at and assessment_context."""
        return dict(
            observation_id=self.observation_id,
            correlation_id=self.correlation_id,
            test_run_id=self.test_run_id,
            context_status=self.context_status,
            reason_codes=list(self.reason_codes),
            credibility_label=self.credibility_label,
            confidence=self.confidence,
            class_probabilities=dict(self.class_probabilities),
            model_version=self.model.model_version,
            processing_status=ProcessingStatus.OK,
        )


def _read(path: Path, size: int, digest: str, kind: str) -> bytes:
    try:
        if not path.is_file():
            raise InferenceError(ProcessingStatus.MODEL_UNAVAILABLE, kind + "_MISSING")
        with path.open("rb") as handle:
            data = handle.read(size + 1)
    except OSError as exc:
        raise InferenceError(ProcessingStatus.MODEL_UNAVAILABLE, kind + "_UNREADABLE") from exc
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise InferenceError(ProcessingStatus.INVALID_SCHEMA, kind + "_DIGEST_MISMATCH")
    return data


def _check_metadata(model: dict, manifest: dict) -> None:
    try:
        validate_manifest(manifest)
        learner = model["learner"]
        params = learner["learner_model_param"]
        trees = learner["gradient_booster"]
        if not (
            model["version"] == [3, 4, 1]
            and learner["feature_names"] == list(FEATURE_NAMES)
            and learner["feature_types"] == list(FEATURE_TYPES)
            and learner["objective"]["name"] == "multi:softprob"
            and params["num_class"] == "3"
            and params["num_feature"] == "17"
            and params["num_target"] == "1"
            and trees["name"] == "gbtree"
            and len(trees["model"]["iteration_indptr"]) == 101
            and type(manifest["best_iteration"]) is int
            and manifest["best_iteration"] == BEST_ITERATION
            and learner["attributes"]["best_iteration"] == str(BEST_ITERATION)
        ):
            raise ValueError("Unexpected model metadata")
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise InferenceError(ProcessingStatus.INVALID_SCHEMA, "ARTIFACT_INCOMPATIBLE") from exc


def _verified_bytes(directory: Path) -> bytes:
    data = _read(directory / f"{MODEL_VERSION}.json", 1821530, MODEL_SHA256, "MODEL")
    meta = _read(directory / f"{MODEL_VERSION}_manifest.json", 1177, MANIFEST_SHA256, "MANIFEST")
    _check_metadata(json.loads(data), json.loads(meta))
    return data


def verify_artifacts(directory: Path) -> ModelIdentity:
    """Pure Python preflight, without importing XGBoost or running prediction."""
    _verified_bytes(Path(directory))
    return ModelIdentity()


def _native(data: bytes) -> _Predictor:
    try:
        import numpy as np
        import xgboost as xgb
    except Exception as exc:
        raise InferenceError(
            ProcessingStatus.DEPENDENCY_UNAVAILABLE, "XGBOOST_IMPORT_FAILED"
        ) from exc
    if xgb.__version__ != XGB_VERSION:
        raise InferenceError(ProcessingStatus.UNSUPPORTED_VERSION, "XGBOOST_VERSION_MISMATCH")
    try:
        booster = xgb.Booster(params={"device": "cpu", "nthread": 1})
        booster.load_model(bytearray(data))
        booster.set_param({"device": "cpu", "nthread": 1})
        config = json.loads(booster.save_config())["learner"]
        if not (
            booster.feature_names == list(FEATURE_NAMES)
            and booster.feature_types == list(FEATURE_TYPES)
            and booster.num_features() == 17
            and booster.num_boosted_rounds() == 100
            and booster.best_iteration == BEST_ITERATION
            and config["objective"]["name"] == "multi:softprob"
            and config["learner_model_param"]["num_class"] == "3"
        ):
            raise InferenceError(ProcessingStatus.INVALID_SCHEMA, "LOADED_MODEL_MISMATCH")
    except InferenceError:
        raise
    except Exception as exc:
        raise InferenceError(ProcessingStatus.MODEL_UNAVAILABLE, "XGBOOST_LOAD_FAILED") from exc

    def predict(values: tuple[float, ...]) -> object:
        # Named DMatrix preserves the model schema even for a homogeneous float array.
        matrix = xgb.DMatrix(
            np.asarray([values], dtype=np.float32),
            feature_names=list(FEATURE_NAMES),
            feature_types=list(FEATURE_TYPES),
            nthread=1,
        )
        scores = booster.predict(
            matrix,
            iteration_range=ITERATION_RANGE,
            strict_shape=True,
            validate_features=True,
            output_margin=False,
        )
        if scores.shape != (1, 3):
            raise InferenceError(ProcessingStatus.PROCESSING_ERROR, "INVALID_OUTPUT_SHAPE")
        return scores[0].tolist()

    return predict


def _probabilities(raw: object) -> tuple[float, ...]:
    try:
        if not isinstance(raw, (list, tuple)) or len(raw) != 3:
            raise ValueError
        if any(isinstance(p, bool) or not isinstance(p, Real) or not 0 <= p <= 1 for p in raw):
            raise ValueError
        scores = tuple(float(p) for p in raw)
        total = fsum(scores)
        if not isfinite(total) or abs(total - 1) > 1e-6:
            raise ValueError
    except (TypeError, ValueError, OverflowError) as exc:
        raise InferenceError(ProcessingStatus.PROCESSING_ERROR, "INVALID_PROBABILITIES") from exc
    # Correct float32 summation drift only after the contract tolerance check.
    return tuple(p / total for p in scores)


class C1InferenceAdapter:
    """Only constructor loads the pinned pair. Missing artifacts never trigger a fallback."""

    def __init__(self, directory: Path) -> None:
        self._predict = _native(_verified_bytes(Path(directory)))
        self._identity = ModelIdentity()

    def predict(self, runtime: RuntimeFeatures) -> Prediction:
        if not isinstance(runtime, RuntimeFeatures):
            raise InferenceError(ProcessingStatus.INVALID_SCHEMA, "RUNTIME_FEATURES_REQUIRED")
        if (
            not runtime.ready
            or not runtime.voltage_reference
            or not runtime.voltage_reference.strip()
        ):
            raise InferenceError(
                ProcessingStatus.INSUFFICIENT_DATA,
                "RUNTIME_NOT_READY",
                runtime.reason_codes + runtime.missing,
            )
        vector = runtime.model_vector()
        if len(vector) != 17 or any(
            not isfinite(v)
            or abs(v) > 3.4028234663852886e38
            or (kind == "int" and (not v.is_integer() or v < 0 or int(v) > 2**24))
            for v, kind in zip(vector, FEATURE_TYPES, strict=True)
        ):
            raise InferenceError(ProcessingStatus.INVALID_SCHEMA, "INVALID_MODEL_INPUT")
        try:
            raw = self._predict(vector)
        except InferenceError:
            raise
        except Exception as exc:
            raise InferenceError(
                ProcessingStatus.PROCESSING_ERROR, "XGBOOST_PREDICT_FAILED"
            ) from exc
        scores = _probabilities(raw)
        best = max(range(len(scores)), key=scores.__getitem__)
        return Prediction(
            observation_id=runtime.observation_id,
            correlation_id=runtime.correlation_id,
            test_run_id=runtime.test_run_id,
            voltage_reference=runtime.voltage_reference,
            context_status=runtime.context_status,
            reason_codes=runtime.reason_codes,
            credibility_label=_LABELS[best],
            confidence=scores[best],
            class_probabilities=MappingProxyType(dict(zip(_LABELS, scores, strict=True))),
            model=self._identity,
        )
