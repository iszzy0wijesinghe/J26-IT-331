"""Unit tests for the independent C4 research capture collector."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from components.c4_trust.behavioral_features import FEATURE_SCHEMA_VERSION
from components.c4_trust.dataset_loader import DatasetError, load_dataset
from components.c4_trust.research_capture import ResearchCaptureCollector
from components.c4_trust.research_capture_store import (
    load_capture_batch,
    save_capture_batch,
)
from components.c4_trust.research_export import (
    export_simulated_capture,
)
from components.c4_trust.research_labeling import (
    label_simulated_capture,
)
from shared.enums import SourceOrigin

START = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)


def make_gate(index=0, *, verified=True, duplicate=False):
    packet = SimpleNamespace(
        device_id="SIM-CAPTURE-01",
        packet_id=f"CAPTURE-P-{index}",
        boot_id="BOOT-01",
        observed_at=START + timedelta(seconds=index * 5),
        canonical_bytes=f"test-packet-{index}".encode(),
        gateway=SimpleNamespace(
            rssi_dbm=-70,
            snr_db=9,
            retry_count=0,
        ),
        fields={
            "device_health": {
                "battery_voltage": 4.1,
                "restart_count": 0,
                "sensor_read_error": False,
            },
        },
    )

    return SimpleNamespace(
        mandatory_security_pass=verified,
        is_idempotent_duplicate=duplicate,
        signed_packet=packet,
    )


def make_collector(origin=SourceOrigin.SIMULATED):
    return ResearchCaptureCollector(
        source_origin=origin,
        collection_run_id="CAPTURE-RUN-01",
    )


def capture(collector, gate):
    return collector.collect(
        gate,
        received_at=gate.signed_packet.observed_at,
        operating_mode="EMERGENCY",
        scenario_id="NORMAL-01",
        expected_interval_seconds=5.0,
    )


def test_collect_verified_packet():
    collector = make_collector()
    gate = make_gate()

    record = capture(collector, gate)

    assert record is not None
    assert record["source_origin"] == "SIMULATED"
    assert record["mandatory_security_pass"] is True
    assert record["physical_hardware_verified"] is False
    assert record["production_approved"] is False
    assert record["label"] is None
    assert record["label_status"] == "UNREVIEWED"

    assert record["features"]["schema_version"] == FEATURE_SCHEMA_VERSION
    assert record["features"]["rssi_dbm"] == -70

    assert record["payload_sha256"] == hashlib.sha256(
        gate.signed_packet.canonical_bytes
    ).hexdigest()


def test_security_invalid_packet_excluded():
    collector = make_collector()

    assert capture(
        collector,
        make_gate(verified=False),
    ) is None


def test_duplicate_packet_excluded():
    collector = make_collector()

    assert capture(
        collector,
        make_gate(duplicate=True),
    ) is None


def test_repeated_capture_excluded():
    collector = make_collector()
    gate = make_gate()

    assert capture(collector, gate) is not None
    assert capture(collector, gate) is None


def test_interval_features_preserved():
    collector = make_collector()

    first = capture(collector, make_gate(0))
    second = capture(collector, make_gate(1))

    assert first is not None
    assert second is not None

    assert first["features"]["packet_interval_s"] is None

    assert second["features"]["packet_interval_s"] == pytest.approx(5.0)

    assert second["features"]["interval_dev_ratio"] == pytest.approx(0.0)


def test_rejected_packet_does_not_update_history():
    collector = make_collector()

    capture(collector, make_gate(0))
    capture(collector, make_gate(1, verified=False))

    record = capture(collector, make_gate(2))

    assert record["features"]["packet_interval_s"] == pytest.approx(10.0)


def test_physical_origin_does_not_claim_hardware_verification():
    collector = make_collector(SourceOrigin.PHYSICAL_DEMO)

    record = capture(collector, make_gate())

    assert record["source_origin"] == "PHYSICAL_DEMO"
    assert record["physical_hardware_verified"] is False

    assert record["external_provenance_review_required"] is True
    assert record["label"] is None


@pytest.mark.parametrize(
    "origin",
    [
        SourceOrigin.EXTERNAL,
        SourceOrigin.SYNTHETIC,
        "SIMULATED",
    ],
)
def test_unsupported_collection_origin(origin):
    with pytest.raises(ValueError):
        make_collector(origin)


def test_unlabelled_capture_cannot_enter_training_loader(tmp_path):
    collector = make_collector()

    record = capture(collector, make_gate())

    path = tmp_path / "unreviewed.jsonl"

    path.write_text(
        json.dumps(record) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(DatasetError, match="invalid label"):
        load_dataset(path)



def make_capture_batch():
    collector = make_collector()

    return [
        capture(collector, make_gate(0)),
        capture(collector, make_gate(1)),
    ]


def test_capture_storage_roundtrip(tmp_path):
    records = make_capture_batch()

    output = tmp_path / "capture"

    manifest = save_capture_batch(records, output)

    assert manifest["record_count"] == 2
    assert manifest["source_origin"] == "SIMULATED"
    assert manifest["training_ready"] is False
    assert manifest["production_approved"] is False

    assert load_capture_batch(output) == records


def test_capture_storage_prevents_overwrite(tmp_path):
    output = tmp_path / "capture"

    records = make_capture_batch()

    save_capture_batch(records, output)

    with pytest.raises(FileExistsError):
        save_capture_batch(records, output)

    assert load_capture_batch(output) == records


def test_capture_storage_detects_modified_data(tmp_path):
    output = tmp_path / "capture"

    save_capture_batch(make_capture_batch(), output)

    path = output / "observations.jsonl"

    with path.open("ab") as file:
        file.write(b"\n")

    with pytest.raises(ValueError, match="integrity"):
        load_capture_batch(output)


def test_capture_storage_detects_manifest_mismatch(tmp_path):
    output = tmp_path / "capture"

    save_capture_batch(make_capture_batch(), output)

    path = output / "manifest.json"

    manifest = json.loads(
        path.read_text(encoding="utf-8")
    )

    manifest["record_count"] = 999

    path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="manifest"):
        load_capture_batch(output)


def test_capture_storage_rejects_mixed_origins(tmp_path):
    records = make_capture_batch()

    records[1]["source_origin"] = "PHYSICAL_DEMO"

    output = tmp_path / "capture"

    with pytest.raises(ValueError, match="Mixed source"):
        save_capture_batch(records, output)

    assert not output.exists()


def test_capture_storage_rejects_mixed_runs(tmp_path):
    records = make_capture_batch()

    records[1]["collection_run_id"] = "OTHER-RUN"

    with pytest.raises(ValueError, match="Mixed collection"):
        save_capture_batch(
            records,
            tmp_path / "capture",
        )


def test_capture_storage_rejects_duplicate(tmp_path):
    records = make_capture_batch()

    records.append(dict(records[0]))

    with pytest.raises(ValueError, match="Duplicate"):
        save_capture_batch(
            records,
            tmp_path / "capture",
        )


def test_capture_storage_rejects_prelabelled_data(tmp_path):
    records = make_capture_batch()

    records[0]["label"] = "TRUSTED"

    with pytest.raises(ValueError, match="unreviewed"):
        save_capture_batch(
            records,
            tmp_path / "capture",
        )


def test_capture_storage_rejects_unverified_data(tmp_path):
    records = make_capture_batch()

    records[0]["mandatory_security_pass"] = False

    with pytest.raises(ValueError, match="Security-verified"):
        save_capture_batch(
            records,
            tmp_path / "capture",
        )


def test_capture_storage_rejects_empty_batch(tmp_path):
    with pytest.raises(ValueError, match="empty"):
        save_capture_batch(
            [],
            tmp_path / "capture",
        )


def test_capture_storage_rejects_incomplete_batch(tmp_path):
    output = tmp_path / "incomplete"

    output.mkdir()

    (output / "observations.jsonl").write_text(
        "{}",
        encoding="utf-8",
    )

    with pytest.raises(FileNotFoundError):
        load_capture_batch(output)


def test_capture_storage_rejects_nonfinite_values(tmp_path):
    records = make_capture_batch()

    records[0]["features"]["rssi_dbm"] = float("nan")

    output = tmp_path / "capture"

    with pytest.raises(ValueError):
        save_capture_batch(records, output)

    assert not output.exists()



def make_labelling_fixture(
    tmp_path,
    origin=SourceOrigin.SIMULATED,
):
    collector = make_collector(origin)

    records = []
    planned = []

    for index in range(3):

        gate = make_gate(index)

        if index == 2:
            gate.signed_packet.observed_at = (
                START + timedelta(seconds=6)
            )

        packet = gate.signed_packet

        normal = index < 2

        scenario = (
            f"{packet.device_id}:NORMAL"
            if normal else f"{packet.device_id}:BURST"
        )

        record = collector.collect(
            gate,
            received_at=packet.observed_at,
            operating_mode="EMERGENCY",
            scenario_id=scenario,
            expected_interval_seconds=5.0,
        )

        records.append(record)

        planned.append({
            "device_id": packet.device_id,
            "packet_id": packet.packet_id,
            "scenario_id": scenario,
            "planned_interval_seconds": 5.0 if normal else 1.0,
            "expected_label": (
                "TRUSTED" if normal else "SUSPICIOUS"
            ),
        })

    directory = tmp_path / "capture"

    manifest = save_capture_batch(records, directory)

    plan = {
        "collection_run_id": "CAPTURE-RUN-01",
        "source_origin": "SIMULATED",
        "operating_mode": "EMERGENCY",
        "label_basis": (
            "Predeclared controlled simulation schedule"
        ),
        "physical_hardware_verified": False,
        "production_approved": False,
        "observations": planned,
    }

    plan_path = tmp_path / "plan.json"

    plan_path.write_text(
        json.dumps(plan),
        encoding="utf-8",
    )

    return directory, plan_path, manifest


def plan_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def apply_labels(directory, plan_path, manifest):

    return label_simulated_capture(
        directory,
        plan_path,
        expected_capture_sha256=(
            manifest["capture_file_sha256"]
        ),
        expected_plan_sha256=plan_digest(plan_path),
    )


def test_simulated_capture_labelling(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    labelled = apply_labels(directory, plan_path, manifest)

    assert [r["label"] for r in labelled] == [
        "TRUSTED",
        "TRUSTED",
        "SUSPICIOUS",
    ]

    assert all(
        r["label_status"] == "SCRIPTED_SIMULATION_REVIEWED"
        for r in labelled
    )

    assert all(
        r["production_approved"] is False
        for r in labelled
    )

    assert all(
        r["label"] is None
        for r in load_capture_batch(directory)
    )


def test_labelling_rejects_wrong_capture_hash(tmp_path):

    directory, plan_path, _ = make_labelling_fixture(
        tmp_path
    )

    with pytest.raises(ValueError, match="capture SHA-256"):

        label_simulated_capture(
            directory,
            plan_path,
            expected_capture_sha256="0" * 64,
            expected_plan_sha256=plan_digest(plan_path),
        )


def test_labelling_rejects_wrong_plan_hash(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    with pytest.raises(ValueError, match="plan SHA-256"):

        label_simulated_capture(
            directory,
            plan_path,
            expected_capture_sha256=(
                manifest["capture_file_sha256"]
            ),
            expected_plan_sha256="0" * 64,
        )


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("missing_packet", "membership"),
        ("duplicate_packet", "Duplicate observation"),
        ("wrong_scenario", "Scenario ID mismatch"),
        ("wrong_label", "Label and scenario mismatch"),
        ("wrong_interval", "Invalid planned interval"),
        ("wrong_run", "Collection run mismatch"),
        ("physical_plan", "Only simulated"),
    ],
)
def test_labelling_rejects_invalid_plan(
    tmp_path,
    change,
    message,
):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    plan = json.loads(
        plan_path.read_text(encoding="utf-8")
    )

    if change == "missing_packet":
        plan["observations"].pop()

    elif change == "duplicate_packet":
        plan["observations"].append(
            plan["observations"][0]
        )

    elif change == "wrong_scenario":
        plan["observations"][0]["scenario_id"] = "WRONG"

    elif change == "wrong_label":
        plan["observations"][0]["expected_label"] = "SUSPICIOUS"

    elif change == "wrong_interval":
        plan["observations"][0]["planned_interval_seconds"] = 99

    elif change == "wrong_run":
        plan["collection_run_id"] = "OTHER-RUN"

    elif change == "physical_plan":
        plan["source_origin"] = "PHYSICAL_DEMO"

    plan_path.write_text(
        json.dumps(plan),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=message):
        apply_labels(directory, plan_path, manifest)


def test_simulated_labelling_rejects_physical_capture(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path,
        SourceOrigin.PHYSICAL_DEMO,
    )

    with pytest.raises(ValueError, match="Physical capture"):
        apply_labels(directory, plan_path, manifest)



def apply_export(directory, plan_path, manifest, output):

    return export_simulated_capture(
        directory,
        plan_path,
        output,
        expected_capture_sha256=(
            manifest["capture_file_sha256"]
        ),
        expected_plan_sha256=plan_digest(plan_path),
    )


def test_research_export_roundtrip(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    output = tmp_path / "export"

    exported = apply_export(
        directory,
        plan_path,
        manifest,
        output,
    )

    assert exported["record_count"] == 3
    assert exported["format_parity_verified"] is True
    assert exported["functional_only"] is True
    assert exported["training_ready"] is False
    assert exported["production_approved"] is False

    for extension in ("jsonl", "csv"):

        path = output / f"behavioral_records.{extension}"

        assert hashlib.sha256(
            path.read_bytes()
        ).hexdigest() == exported[f"{extension}_sha256"]

        records = load_dataset(path)

        assert [r.label for r in records] == [
            "TRUSTED",
            "TRUSTED",
            "SUSPICIOUS",
        ]

        assert all(
            r.source_origin == "SIMULATED"
            for r in records
        )


def test_research_export_preserves_original_capture(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    source = directory / "observations.jsonl"

    original = source.read_bytes()

    plan_original = plan_path.read_bytes()

    apply_export(
        directory,
        plan_path,
        manifest,
        tmp_path / "export",
    )

    assert source.read_bytes() == original

    assert plan_path.read_bytes() == plan_original

    assert all(
        record["label"] is None
        for record in load_capture_batch(directory)
    )


def test_research_export_prevents_overwrite(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    output = tmp_path / "export"

    apply_export(
        directory,
        plan_path,
        manifest,
        output,
    )

    with pytest.raises(FileExistsError):

        apply_export(
            directory,
            plan_path,
            manifest,
            output,
        )


@pytest.mark.parametrize("wrong_pin", ["capture", "plan"])
def test_research_export_rejects_wrong_hash(
    tmp_path,
    wrong_pin,
):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path
    )

    output = tmp_path / "export"

    capture_hash = (
        "0" * 64 if wrong_pin == "capture"
        else manifest["capture_file_sha256"]
    )

    expected_plan_hash = (
        "0" * 64 if wrong_pin == "plan"
        else plan_digest(plan_path)
    )

    with pytest.raises(ValueError, match="SHA-256"):

        export_simulated_capture(
            directory,
            plan_path,
            output,
            expected_capture_sha256=capture_hash,
            expected_plan_sha256=expected_plan_hash,
        )

    assert not output.exists()


def test_research_export_rejects_physical_capture(tmp_path):

    directory, plan_path, manifest = make_labelling_fixture(
        tmp_path,
        SourceOrigin.PHYSICAL_DEMO,
    )

    output = tmp_path / "export"

    with pytest.raises(ValueError, match="Physical capture"):

        apply_export(
            directory,
            plan_path,
            manifest,
            output,
        )

    assert not output.exists()
