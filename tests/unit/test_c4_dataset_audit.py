"""Tests for C4 behavioral dataset auditing."""

import json
from dataclasses import replace

import pytest

from components.c4_trust.dataset_audit import audit_records
from components.c4_trust.dataset_loader import (
    DatasetError,
    generate_synthetic_records,
    load_dataset,
)
from components.c4_trust.train import train_pipeline


def sample_records():
    return generate_synthetic_records(
        seed=42,
        n_devices=24,
        packets_per_device=40,
    )


def test_audit_reports_counts_and_missing_values():
    report = audit_records(sample_records())

    assert report["training_input_valid"]
    assert report["record_count"] == 960
    assert report["device_count"] == 24
    assert report["unique_packet_count"] == 960
    assert report["label_counts"] == {
        "TRUSTED": 680,
        "SUSPICIOUS": 280,
    }
    assert report["source_origin_counts"] == {"SYNTHETIC": 960}
    assert report["functional_only"]
    assert not report["production_approved"]

    interval = report["feature_statistics"]["packet_interval_s"]
    assert interval["missing"] == 24


def test_audit_fingerprint_is_reproducible():
    records = sample_records()
    first = audit_records(records)

    reversed_report = audit_records(list(reversed(records)))

    assert first["dataset_sha256"] == reversed_report["dataset_sha256"]

    changed = list(records)

    changed[0] = replace(
        changed[0],
        features={**changed[0].features, "rssi_dbm": -123.0},
    )

    assert (
        first["dataset_sha256"]
        != audit_records(changed)["dataset_sha256"]
    )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "bad", True])
def test_audit_blocks_invalid_numeric_values(value):
    records = sample_records()

    records[0] = replace(
        records[0],
        features={**records[0].features, "rssi_dbm": value},
    )

    report = audit_records(records)

    assert not report["training_input_valid"]
    assert report["issues"]["INVALID_NUMERIC:rssi_dbm"] == 1


def test_audit_detects_duplicate_packets():
    records = sample_records()
    records.append(records[0])

    report = audit_records(records)

    assert not report["training_input_valid"]
    assert report["issues"]["DUPLICATE_PACKET_ID"] == 1


def test_audit_rejects_missing_provenance_metadata():
    records = sample_records()

    records[0] = replace(
        records[0],
        source_origin="UNSPECIFIED",
        observed_at=None,
        packet_id=None,
    )

    report = audit_records(records)

    assert not report["training_input_valid"]
    assert report["issues"]["INVALID_SOURCE_ORIGIN"] == 1
    assert report["issues"]["INVALID_OBSERVED_AT"] == 1
    assert report["issues"]["MISSING_PACKET_ID"] == 1


def test_loader_does_not_invent_source_origin(tmp_path):
    record = sample_records()[0]

    path = tmp_path / "unknown_origin.jsonl"

    path.write_text(
        json.dumps({
            "features": record.features,
            "label": record.label,
            "device_id": record.device_id,
            "scenario_id": record.scenario_id,
            "packet_id": record.packet_id,
            "boot_id": record.boot_id,
            "observed_at": record.observed_at.isoformat(),
        }) + "\n",
        encoding="utf-8",
    )

    loaded = load_dataset(path)

    assert loaded[0].source_origin == "UNSPECIFIED"


def test_loader_rejects_missing_csv_feature_columns(tmp_path):
    path = tmp_path / "incomplete.csv"
    path.write_text("device_id,label\nDEV-1,TRUSTED\n")

    with pytest.raises(DatasetError, match="missing CSV columns"):
        load_dataset(path)


def test_training_gate_blocks_invalid_dataset():
    records = sample_records()
    records.append(records[0])

    with pytest.raises(DatasetError, match="Dataset audit failed"):
        train_pipeline(records)
