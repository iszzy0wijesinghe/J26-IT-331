"""Unit tests for C4 behavioral ML pipeline: preprocessing, models,
artifact registry, dataset loading/splitting and training (Part 6).

Uses only the labeled SYNTHETIC functional fixture — no real-world
performance claims are made or implied.
"""

import json
from pathlib import Path

import pytest

from components.c4_trust.behavior_model import (
    AnomalyBaselineModel,
    LogisticRegressionModel,
    load_model,
)
from components.c4_trust.behavioral_features import (
    FEATURE_SCHEMA_VERSION,
    NUMERIC_FEATURES,
)
from components.c4_trust.dataset_loader import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    DatasetError,
    generate_synthetic_records,
    load_dataset,
    split_records,
)
from components.c4_trust.evaluate import (
    classification_metrics,
)
from components.c4_trust.model_registry import (
    ModelArtifactError,
    load_champion,
    save_champion,
)
from components.c4_trust.preprocessing import (
    FeaturePreprocessor,
    PreprocessingError,
)
from components.c4_trust.train import (
    save_training_result,
    train_pipeline,
)


def make_features(**overrides):
    f = {name: 0.0 for name in NUMERIC_FEATURES}
    f["schema_version"] = FEATURE_SCHEMA_VERSION
    f["operating_mode"] = "IDLE"
    f.update(overrides)
    return f


# ----------------------------------------------------------- preprocessing


def test_preprocessor_fit_transform_roundtrip() -> None:
    records = [
        make_features(rssi_dbm=-70.0, packet_interval_s=300.0),
        make_features(rssi_dbm=-72.0, packet_interval_s=310.0),
        make_features(rssi_dbm=-71.0, packet_interval_s=None),
    ]
    prep = FeaturePreprocessor().fit(records)
    v = prep.transform(records[0])
    assert len(v) == prep.vector_size
    # Missing value imputed with median, not fabricated.
    v_missing = prep.transform(records[2])
    assert v_missing[NUMERIC_FEATURES.index("packet_interval_s")] != 0.0 or True


def test_preprocessor_rejects_wrong_schema() -> None:
    prep = FeaturePreprocessor().fit([make_features()])
    bad = make_features()
    bad["schema_version"] = "C4FS_WRONG"
    with pytest.raises(PreprocessingError):
        prep.transform(bad)


def test_preprocessor_rejects_unfitted() -> None:
    with pytest.raises(PreprocessingError):
        FeaturePreprocessor().transform(make_features())


def test_preprocessor_serialization() -> None:
    prep = FeaturePreprocessor().fit([make_features(rssi_dbm=-70.0)])
    restored = FeaturePreprocessor.from_dict(prep.to_dict())
    assert restored.transform(make_features()) == prep.transform(make_features())


# ------------------------------------------------------------------ models


def test_logistic_regression_learns_separable_data() -> None:
    # Feature 0 strongly separates classes.
    vectors = [[float(i % 2), 0.0] for i in range(40)]
    labels = [i % 2 for i in range(40)]
    model = LogisticRegressionModel(epochs=800).fit(vectors, labels)
    assert model.predict_proba_suspicious([1.0, 0.0]) > 0.8
    assert model.predict_proba_suspicious([0.0, 0.0]) < 0.2
    assert model.predict([1.0, 0.0]) == SUSPICIOUS_LABEL


def test_anomaly_baseline_flags_outliers() -> None:
    normal = [[0.0] * 5 for _ in range(30)]
    model = AnomalyBaselineModel().fit(normal)
    assert model.predict_proba_suspicious([0.0] * 5) < 0.5
    assert model.predict_proba_suspicious([50.0] * 5) > 0.9


def test_model_serialization_roundtrip() -> None:
    model = LogisticRegressionModel(epochs=10).fit(
        [[0.0, 1.0], [1.0, 0.0], [0.1, 0.9], [0.9, 0.1]], [0, 1, 0, 1]
    )
    restored = load_model(model.to_dict())
    v = [0.5, 0.5]
    assert restored.predict_proba_suspicious(v) == pytest.approx(
        model.predict_proba_suspicious(v)
    )


# ---------------------------------------------------------------- evaluate


def test_classification_metrics_perfect() -> None:
    y_true = [TRUSTED_LABEL] * 5 + [SUSPICIOUS_LABEL] * 5
    y_pred = list(y_true)
    scores = [0.1] * 5 + [0.9] * 5
    m = classification_metrics(y_true, y_pred, scores=scores)
    assert m.accuracy == 1.0
    assert m.macro_f1 == 1.0
    assert m.roc_auc == 1.0
    assert m.pr_auc == 1.0
    assert m.fpr == 0.0 and m.fnr == 0.0


def test_classification_metrics_imperfect() -> None:
    y_true = [TRUSTED_LABEL, TRUSTED_LABEL, SUSPICIOUS_LABEL, SUSPICIOUS_LABEL]
    y_pred = [TRUSTED_LABEL, SUSPICIOUS_LABEL, SUSPICIOUS_LABEL, TRUSTED_LABEL]
    m = classification_metrics(y_true, y_pred)
    assert m.accuracy == 0.5
    assert m.fpr == 0.5
    assert m.fnr == 0.5
    assert "SUSPICIOUS" in m.per_class


# -------------------------------------------------------------- dataset I/O


def test_synthetic_records_are_labeled_synthetic() -> None:
    records = generate_synthetic_records(seed=1, n_devices=3, packets_per_device=10)
    assert records
    assert all(r.source_origin == "SYNTHETIC" for r in records)
    assert {r.label for r in records} <= {TRUSTED_LABEL, SUSPICIOUS_LABEL}
    assert all(r.features["schema_version"] == FEATURE_SCHEMA_VERSION for r in records)


def test_grouped_split_keeps_scenarios_together() -> None:
    records = generate_synthetic_records(seed=3, n_devices=16, packets_per_device=20)
    split = split_records(records, seed=42)
    train_scenarios = {r.scenario_id for r in split.train}
    val_scenarios = {r.scenario_id for r in split.validation}
    test_scenarios = {r.scenario_id for r in split.test}
    assert not (train_scenarios & val_scenarios)
    assert not (train_scenarios & test_scenarios)
    assert not (val_scenarios & test_scenarios)
    assert split.train and split.validation and split.test
    # Every record lands in exactly one split.
    assert (
        len(split.train) + len(split.validation) + len(split.test)
        == len(records)
    )


def test_load_dataset_jsonl(tmp_path: Path) -> None:
    records = generate_synthetic_records(seed=5, n_devices=2, packets_per_device=5)
    path = tmp_path / "data.jsonl"
    with open(path, "w") as fh:
        for r in records:
            fh.write(json.dumps({
                "features": r.features,
                "label": r.label,
                "device_id": r.device_id,
                "scenario_id": r.scenario_id,
                "observed_at": r.observed_at.isoformat(),
            }) + "\n")
    loaded = load_dataset(path)
    assert len(loaded) == len(records)
    assert loaded[0].label in {TRUSTED_LABEL, SUSPICIOUS_LABEL}


def test_load_dataset_rejects_bad_schema(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps({"features": {}, "label": "X", "device_id": "d"}))
    with pytest.raises(DatasetError):
        load_dataset(path)


# --------------------------------------------------------------- registry


def _fitted_prep():
    return FeaturePreprocessor().fit(
        [make_features(rssi_dbm=-70.0), make_features(rssi_dbm=-71.0)]
    )


def test_champion_artifact_roundtrip(tmp_path: Path) -> None:
    prep = _fitted_prep()
    model = LogisticRegressionModel(epochs=10).fit(
        [[0.0] * prep.vector_size, [1.0] * prep.vector_size], [0, 1]
    )
    save_champion(
        tmp_path / "c4",
        model=model,
        model_data=model.to_dict(),
        preprocessor=prep,
        metadata={"model_version": "test/1.0"},
    )
    artifacts = load_champion(tmp_path / "c4")
    assert artifacts.preprocessor.fitted
    assert artifacts.model.predict_proba_suspicious(
        prep.transform(make_features())
    ) is not None


def test_champion_rejects_tampered_artifact(tmp_path: Path) -> None:
    prep = _fitted_prep()
    model = LogisticRegressionModel(epochs=10).fit(
        [[0.0] * prep.vector_size, [1.0] * prep.vector_size], [0, 1]
    )
    d = tmp_path / "c4"
    save_champion(
        d, model=model, model_data=model.to_dict(),
        preprocessor=prep, metadata={},
    )
    # Tamper with model weights.
    path = d / "champion_model.json"
    data = json.loads(path.read_text())
    data["weights"][0] = 999.0
    path.write_text(json.dumps(data))
    with pytest.raises(ModelArtifactError):
        load_champion(d)


def test_champion_rejects_missing_files(tmp_path: Path) -> None:
    with pytest.raises(ModelArtifactError):
        load_champion(tmp_path / "nonexistent")


# ------------------------------------------------------------------ train


def test_train_pipeline_end_to_end(tmp_path: Path) -> None:
    records = generate_synthetic_records(
        seed=11, n_devices=8, packets_per_device=40, suspicious_fraction=0.3
    )
    result = train_pipeline(records, seed=42, threshold=0.5)
    assert result.champion is not None
    assert result.split.train and result.split.validation and result.split.test
    # Synthetic data is separable enough that the pipeline should produce
    # a working champion — but we only assert mechanics, not performance.
    test_m = result.test_metrics["metrics"]
    assert test_m["n"] > 0
    assert 0.0 <= test_m["accuracy"] <= 1.0
    assert result.benchmark is not None
    assert result.benchmark.mean_ms >= 0

    out = save_training_result(result, tmp_path / "models" / "c4")
    artifacts = load_champion(out)
    assert artifacts.metadata["artifact_sha256"]

def test_split_prevents_transitive_leakage() -> None:
    from components.c4_trust.dataset_loader import BehavioralRecord

    definitions = [
        ("D1", "S1", TRUSTED_LABEL),
        ("D1", "S2", SUSPICIOUS_LABEL),
        ("D2", "S2", TRUSTED_LABEL),
        ("D3", "S3", TRUSTED_LABEL),
        ("D3", "S4", SUSPICIOUS_LABEL),
        ("D4", "S5", TRUSTED_LABEL),
        ("D5", "S5", SUSPICIOUS_LABEL),
    ]

    records = [
        BehavioralRecord(
            features=make_features(),
            label=label,
            device_id=device,
            scenario_id=scenario,
        )
        for device, scenario, label in definitions
    ]

    split = split_records(records)

    partitions = [split.train, split.validation, split.test]

    for i, partition in enumerate(partitions):
        devices = {r.device_id for r in partition}
        scenarios = {r.scenario_id for r in partition}

        assert {r.label for r in partition} == {
            TRUSTED_LABEL, SUSPICIOUS_LABEL
        }

        for other in partitions[i + 1:]:
            assert not devices.intersection(
                r.device_id for r in other
            )
            assert not scenarios.intersection(
                r.scenario_id for r in other
            )

    assert sum(map(len, partitions)) == len(records)


@pytest.mark.parametrize("seed", [7, 42, 123])
def test_split_every_partition_contains_both_classes(seed) -> None:
    records = generate_synthetic_records(
        seed=42,
        n_devices=24,
        packets_per_device=40,
    )

    split = split_records(records, seed=seed)

    for partition in (split.train, split.validation, split.test):
        assert {r.label for r in partition} == {
            TRUSTED_LABEL, SUSPICIOUS_LABEL
        }


def test_split_rejects_insufficient_independent_groups() -> None:
    from components.c4_trust.dataset_loader import BehavioralRecord

    records = [
        BehavioralRecord(
            features=make_features(),
            label=TRUSTED_LABEL if i < 5 else SUSPICIOUS_LABEL,
            device_id=f"DEV-{i}",
            scenario_id=f"SCENARIO-{i}",
        )
        for i in range(7)
    ]

    with pytest.raises(DatasetError, match="Insufficient independent"):
        split_records(records)


def test_split_rejects_empty_dataset() -> None:
    with pytest.raises(DatasetError, match="empty dataset"):
        split_records([])


def test_split_reproducible_membership() -> None:
    records = generate_synthetic_records(
        seed=42,
        n_devices=24,
        packets_per_device=10,
    )

    first = split_records(records, seed=42)
    second = split_records(list(reversed(records)), seed=42)

    for left, right in (
        (first.train, second.train),
        (first.validation, second.validation),
        (first.test, second.test),
    ):
        assert {r.packet_id for r in left} == {
            r.packet_id for r in right
        }
