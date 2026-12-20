"""Tests for operational GeoNex ML inference."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from test_c3_operational_independent_evaluator import (
    candidate_run,  # noqa: F401
    operational_files,  # noqa: F401
)
from test_c3_operational_model_registration import (
    evaluated_candidate,  # noqa: F401
    execute_registration,
)

from components.c3_forecasting import (
    operational_ml_inference as inference,
)
from components.c3_forecasting.operational_independent_evaluator import (
    verify_document_checksum,
)
from components.c3_forecasting.operational_model_registry import (
    discover_manifests,
)


class ConstantModel:
    """Controlled prediction model for inference tests."""

    def __init__(
        self,
        value: float,
    ) -> None:
        self.value = value

    def predict(
        self,
        X: np.ndarray,
    ) -> np.ndarray:
        return np.full(
            X.shape[0],
            self.value,
            dtype=np.float64,
        )


@pytest.fixture
def registered_candidate(
    evaluated_candidate,  # noqa: F811
    tmp_path,
):
    registry = tmp_path / "registry"

    report = execute_registration(
        evaluated_candidate,
        registry,
    )

    assert report["registered_candidate_count"] == 1

    manifests, rejected = discover_manifests(registry)

    assert len(manifests) == 1

    assert rejected == []

    directory, manifest = manifests[0]

    return registry, directory, manifest


@pytest.fixture
def development_snapshot():
    return {
        "source_origin": "SYNTHETIC",
        "forecast_origin": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        "snapshot_sha256": "e" * 64,
    }


def compatibility_inputs(manifest):
    return {
        "metadata_compatible": True,
        "issues": [],
        "ordered_inputs": [
            {
                "scope": reference.scope,
                "sensor_instance_id": (reference.sensor_instance_id),
                "feature_name": reference.feature_name,
                "value": 0.4,
            }
            for reference in manifest.feature_references
        ],
    }


def mock_snapshot_compatibility(
    monkeypatch,
):
    """Isolate inference from previously tested snapshot validation."""

    monkeypatch.setattr(
        inference,
        "validate_snapshot",
        lambda snapshot: None,
    )

    monkeypatch.setattr(
        inference,
        "evaluate_model_compatibility",
        lambda **kwargs: compatibility_inputs(kwargs["manifest"]),
    )


def test_direct_prediction():
    value = inference.predict_single_measurement(
        pipeline=ConstantModel(0.45),
        X=np.array([[0.4]]),
        model_name="ridge",
        persistence_value=0.4,
    )

    assert value == pytest.approx(0.45)


def test_residual_prediction():
    value = inference.predict_single_measurement(
        pipeline=ConstantModel(0.05),
        X=np.array([[0.4]]),
        model_name="residual_ridge",
        persistence_value=0.4,
    )

    assert value == pytest.approx(0.45)


def test_negative_residual_prediction():
    value = inference.predict_single_measurement(
        pipeline=ConstantModel(-0.05),
        X=np.array([[0.4]]),
        model_name="residual_ridge",
        persistence_value=0.4,
    )

    assert value == pytest.approx(0.35)


def test_missing_residual_baseline():
    with pytest.raises(
        ValueError,
        match="persistence",
    ):
        inference.predict_single_measurement(
            pipeline=ConstantModel(0.05),
            X=np.array([[0.4]]),
            model_name="residual_ridge",
            persistence_value=None,
        )


def test_invalid_algorithm():
    with pytest.raises(ValueError):
        inference.predict_single_measurement(
            pipeline=ConstantModel(0.05),
            X=np.array([[0.4]]),
            model_name="unknown_algorithm",
            persistence_value=0.4,
        )


def test_non_finite_prediction():
    with pytest.raises(
        ValueError,
        match="non-finite",
    ):
        inference.predict_single_measurement(
            pipeline=ConstantModel(float("nan")),
            X=np.array([[0.4]]),
            model_name="ridge",
            persistence_value=0.4,
        )


def test_invalid_input_shape():
    with pytest.raises(ValueError):
        inference.predict_single_measurement(
            pipeline=ConstantModel(0.45),
            X=np.array([0.4]),
            model_name="ridge",
            persistence_value=0.4,
        )


def test_verified_registered_model(
    registered_candidate,
):
    root, directory, manifest = registered_candidate

    receipt, model_bytes, verification = inference.verify_registered_candidate(
        directory=directory,
        root=root,
        manifest=manifest,
    )

    assert receipt["model_name"] == "ridge"

    assert len(model_bytes) > 0

    assert verification["evaluation_policy_passed"]


def test_exact_input_order(
    registered_candidate,
):
    _, _, manifest = registered_candidate

    compatibility = compatibility_inputs(manifest)

    X, persistence = inference.prepare_model_inputs(
        manifest=manifest,
        compatibility=compatibility,
    )

    assert X.shape == (1, 1)

    assert persistence == pytest.approx(0.4)


def test_wrong_input_identity(
    registered_candidate,
):
    _, _, manifest = registered_candidate

    compatibility = compatibility_inputs(manifest)

    compatibility["ordered_inputs"][0]["feature_name"] = "unexpected_feature"

    with pytest.raises(
        ValueError,
        match="input order mismatch",
    ):
        inference.prepare_model_inputs(
            manifest=manifest,
            compatibility=compatibility,
        )


def test_modified_registered_model_rejected(
    registered_candidate,
):
    root, directory, manifest = registered_candidate

    with (directory / "model.joblib").open("ab") as handle:
        handle.write(b"modified")

    with pytest.raises(
        ValueError,
        match="model checksum mismatch",
    ):
        inference.verify_registered_candidate(
            directory=directory,
            root=root,
            manifest=manifest,
        )


def test_real_registered_model_prediction(
    registered_candidate,
    development_snapshot,
    monkeypatch,
):
    root, _, _ = registered_candidate

    mock_snapshot_compatibility(monkeypatch)

    report = inference.build_operational_inference_report(
        snapshot=development_snapshot,
        registry_directory=root,
        trust_local_models=True,
    )

    assert report["prediction_count"] == 1

    assert report["loaded_model_count"] == 1

    prediction = report["predictions"][0]

    assert prediction["predicted_value"] == (pytest.approx(0.5, abs=0.001))

    assert prediction["horizon_seconds"] == 1800

    assert prediction["source_origin"] == "SYNTHETIC"

    assert prediction["model_name"] == "ridge"

    assert prediction["actual_reconciled"] is False

    assert prediction["uncertainty_status"] == ("NOT_CALIBRATED")


def test_explicit_model_trust_required(
    registered_candidate,
    development_snapshot,
    monkeypatch,
):
    root, _, _ = registered_candidate

    mock_snapshot_compatibility(monkeypatch)

    report = inference.build_operational_inference_report(
        snapshot=development_snapshot,
        registry_directory=root,
        trust_local_models=False,
    )

    assert report["prediction_count"] == 0

    assert report["loaded_model_count"] == 0

    assert report["status"] == ("AWAITING_LOCAL_MODEL_TRUST")


def test_empty_registry(
    tmp_path,
    development_snapshot,
    monkeypatch,
):
    mock_snapshot_compatibility(monkeypatch)

    report = inference.build_operational_inference_report(
        snapshot=development_snapshot,
        registry_directory=tmp_path,
    )

    assert report["status"] == ("NO_REGISTERED_MODEL_CANDIDATES")

    assert report["prediction_count"] == 0


def test_no_production_approval(
    registered_candidate,
    development_snapshot,
    monkeypatch,
):
    root, _, _ = registered_candidate

    mock_snapshot_compatibility(monkeypatch)

    report = inference.build_operational_inference_report(
        snapshot=development_snapshot,
        registry_directory=root,
        trust_local_models=True,
    )

    assert report["predictions_generated"] is True

    assert report["development_forecasts_only"] is True

    assert report["forecasting_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False

    assert report["landslide_predictions_generated"] is False

    verify_document_checksum(
        report,
        "inference_report_sha256",
    )
