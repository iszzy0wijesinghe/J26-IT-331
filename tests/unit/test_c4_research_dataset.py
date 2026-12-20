"""C4 runtime-compatible research dataset validation."""

from datetime import UTC, datetime, timedelta

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.dataset_audit import audit_records
from components.c4_trust.dataset_loader import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    load_dataset,
    split_records,
)
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.research_dataset import (
    collect_simulated_record,
    generate_runtime_records,
    register_simulated_device,
    save_runtime_dataset,
)
from components.c4_trust.signature_verifier import SignatureVerifier


def test_runtime_dataset_passes_audit():
    records = generate_runtime_records(
        n_devices=6,
        packets_per_device=20,
    )

    report = audit_records(records)

    assert report["training_input_valid"]
    assert report["record_count"] == 120
    assert report["source_origin_counts"] == {"SIMULATED": 120}
    assert not report["production_approved"]

    for device in {record.device_id for record in records}:
        assert {
            record.label for record in records
            if record.device_id == device
        } == {TRUSTED_LABEL, SUSPICIOUS_LABEL}


def test_runtime_dataset_split_is_valid():
    records = generate_runtime_records(
        n_devices=6,
        packets_per_device=20,
    )

    split = split_records(records)

    for partition in (split.train, split.validation, split.test):
        assert {r.label for r in partition} == {
            TRUSTED_LABEL, SUSPICIOUS_LABEL
        }


def test_runtime_collector_excludes_invalid_and_duplicate_packets():
    ca = CertificateAuthority.generate()
    registry = DeviceRegistry()

    sim = register_simulated_device(
        ca, registry, "DEV-1", "Z01"
    )

    gate = CryptographicGate(
        SignatureVerifier(
            CertificateValidator(ca.certificate, registry),
            registry,
        )
    )

    extractor = BehavioralFeatureExtractor()
    now = datetime.now(UTC)

    raw = sim.sign_telemetry(
        observed_at=now,
        sequence_no=1,
        packet_id="P1",
    ).envelope

    def collect(envelope, received_at):
        return collect_simulated_record(
            gate,
            extractor,
            envelope,
            device_id="DEV-1",
            zone_id="Z01",
            received_at=received_at,
            operating_mode="IDLE",
            label=TRUSTED_LABEL,
            scenario_id="TEST-SCENARIO",
        )

    first = collect(raw, now)
    assert first is not None

    assert collect(raw, now) is None

    later = now + timedelta(seconds=300)

    second = sim.sign_telemetry(
        observed_at=later,
        sequence_no=2,
        packet_id="P2",
    ).envelope

    modified = {
        **second,
        "signed_fields": {
            **second["signed_fields"],
            "sequence_no": 999,
        },
    }

    assert collect(modified, later) is None

    valid = collect(second, later)
    assert valid is not None
    assert valid.features["packet_interval_s"] == 300.0


def test_runtime_dataset_export_roundtrip(tmp_path):
    records = generate_runtime_records(
        n_devices=6,
        packets_per_device=12,
    )

    output = tmp_path / "runtime-dataset"

    report = save_runtime_dataset(records, output, seed=42)

    loaded = load_dataset(output / "behavioral_records.jsonl")
    restored = audit_records(loaded)

    assert restored["training_input_valid"]
    assert restored["dataset_sha256"] == report["dataset_sha256"]
    assert (output / "manifest.json").exists()



def test_runtime_device_namespace_is_disjoint():
    first = generate_runtime_records(
        n_devices=3,
        packets_per_device=12,
        device_offset=0,
    )

    second = generate_runtime_records(
        seed=2027,
        n_devices=3,
        packets_per_device=12,
        device_offset=100,
    )

    first_devices = {r.device_id for r in first}
    second_devices = {r.device_id for r in second}

    assert first_devices.isdisjoint(second_devices)
    assert audit_records(second)["training_input_valid"]
