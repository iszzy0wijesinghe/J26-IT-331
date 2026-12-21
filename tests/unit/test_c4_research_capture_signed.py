"""Signed telemetry validation for C4 research capture."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.behavioral_features import (
    MODE_INTERVALS_SECONDS,
    BehavioralFeatureExtractor,
)
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.research_capture import ResearchCaptureCollector
from components.c4_trust.research_dataset_v2 import (
    collect_simulated_record,
    register_simulated_device,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import SourceOrigin


def test_signed_capture_without_ml_model():
    device_id = "SIM-CAPTURE-SIGNED-01"
    zone_id = "Z01"

    ca = CertificateAuthority.generate()
    registry = DeviceRegistry()

    simulator = register_simulated_device(
        ca, registry, device_id, zone_id
    )

    def make_gate():
        validator = CertificateValidator(
            ca.certificate,
            registry,
        )

        verifier = SignatureVerifier(
            validator,
            registry,
        )

        return CryptographicGate(verifier)

    gate = make_gate()
    reference_gate = make_gate()

    reference_extractor = BehavioralFeatureExtractor(
        window_size=20
    )

    collector = ResearchCaptureCollector(
        source_origin=SourceOrigin.SIMULATED,
        collection_run_id="SIGNED-CAPTURE-01",
    )

    mode = "EMERGENCY"
    interval = MODE_INTERVALS_SECONDS[mode]

    now = datetime.now(UTC)

    observed = now - timedelta(
        seconds=interval * 8
    )

    records = []

    for index in range(10):
        observed += timedelta(
            seconds=interval if index < 5 else interval * 0.2
        )

        scenario = "NORMAL" if index < 5 else "BURST"

        envelope = simulator.sign_telemetry(
            packet_id=f"CAPTURE-SIGNED-{index}",
            observed_at=observed,
            measurements=[
                {
                    "sensor_instance_id": "rain-1",
                    "sensor_type": "RAINGAUGE",
                    "value": 1.5,
                    "unit": "mm",
                }
            ],
            device_health={
                "battery_voltage": 4.1,
                "restart_count": 0,
                "sensor_read_error": False,
            },
        ).envelope

        envelope["gateway"] = {
            "received_at": now.isoformat(),
            "rssi_dbm": -70,
            "snr_db": 9,
            "retry_count": 0,
            "gateway_id": "SIM-GATEWAY",
        }

        raw = json.dumps(envelope).encode()

        result = gate.evaluate(
            raw,
            expected_device_id=device_id,
            expected_zone=zone_id,
            at_time=now,
        )

        assert result.mandatory_security_pass
        assert not result.is_idempotent_duplicate

        record = collector.collect(
            result,
            received_at=now,
            operating_mode=mode,
            scenario_id=scenario,
            expected_interval_seconds=interval,
        )

        assert record is not None

        reference = collect_simulated_record(
            reference_gate,
            reference_extractor,
            raw,
            device_id=device_id,
            zone_id=zone_id,
            received_at=now,
            operating_mode=mode,
            label="TRUSTED" if index < 5 else "SUSPICIOUS",
            scenario_id=scenario,
        )

        assert reference is not None
        assert record["features"] == reference.features

        assert record["label"] is None
        assert record["source_origin"] == "SIMULATED"
        assert record["physical_hardware_verified"] is False
        assert record["production_approved"] is False

        records.append(record)

    assert len(records) == 10

    assert records[4]["features"][
        "packet_interval_s"
    ] == pytest.approx(interval)

    assert records[9]["features"][
        "packet_interval_s"
    ] == pytest.approx(interval * 0.2)

    duplicate = gate.evaluate(
        raw,
        expected_device_id=device_id,
        expected_zone=zone_id,
        at_time=now,
    )

    assert duplicate.mandatory_security_pass
    assert duplicate.is_idempotent_duplicate

    assert collector.collect(
        duplicate,
        received_at=now,
        operating_mode=mode,
        scenario_id="DUPLICATE",
    ) is None

    modified = json.loads(raw)

    modified["signed_fields"]["sequence_no"] += 1

    invalid = gate.evaluate(
        json.dumps(modified).encode(),
        expected_device_id=device_id,
        expected_zone=zone_id,
        at_time=now,
    )

    assert not invalid.mandatory_security_pass

    assert collector.collect(
        invalid,
        received_at=now,
        operating_mode=mode,
        scenario_id="TAMPERED",
    ) is None

    print(json.dumps({
        "signed_observations_collected": len(records),
        "normal_observations": 5,
        "burst_observations": 5,
        "feature_parity_verified": True,
        "duplicate_excluded": True,
        "tampered_packet_excluded": True,
        "ml_model_used": False,
        "source_origin": "SIMULATED",
        "physical_hardware_verified": False,
    }, indent=2))
