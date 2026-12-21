"""Tests for the isolated signed research capture runner."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.research_capture_runner import (
    CaptureInput,
    run_signed_capture,
    validate_capture_inputs,
)
from components.c4_trust.research_dataset_v2 import register_simulated_device
from shared.enums import SourceOrigin


@pytest.fixture
def signed_batch():

    ca = CertificateAuthority.generate()
    registry = DeviceRegistry()

    device_id = "SIM-RUNNER-01"

    simulator = register_simulated_device(
        ca,
        registry,
        device_id,
        "Z01",
    )

    now = datetime.now(UTC)

    observed = now - timedelta(seconds=20)

    inputs = []

    for index in range(3):

        observed += timedelta(
            seconds=5 if index < 2 else 1
        )

        envelope = simulator.sign_telemetry(
            packet_id=f"RUNNER-P-{index}",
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

        inputs.append(CaptureInput(
            raw_envelope=json.dumps(envelope).encode(),
            received_at=now,
            expected_device_id=device_id,
            expected_zone="Z01",
            operating_mode="EMERGENCY",
            scenario_id=(
                "NORMAL" if index < 2 else "BURST"
            ),
            expected_interval_seconds=5.0,
        ))

    return ca, registry, inputs


def run_capture(
    ca,
    registry,
    inputs,
    origin=SourceOrigin.SIMULATED,
):

    return run_signed_capture(
        inputs,
        trusted_root=ca.certificate,
        registry=registry,
        source_origin=origin,
        collection_run_id="RUNNER-TEST-01",
    )


def test_signed_runner_collection(signed_batch):

    ca, registry, inputs = signed_batch

    last = inputs[-1]

    modified = json.loads(last.raw_envelope)

    modified["signed_fields"]["sequence_no"] += 1

    batch = [
        *inputs,
        last,
        replace(
            last,
            raw_envelope=json.dumps(modified).encode(),
        ),
        replace(
            last,
            expected_zone="Z02",
        ),
    ]

    result = run_capture(ca, registry, batch)

    assert result.submitted == 6
    assert result.collected == 3
    assert result.duplicates == 1
    assert result.rejected == 2

    assert result.records[1]["features"][
        "packet_interval_s"
    ] == pytest.approx(5.0)

    assert result.records[2]["features"][
        "packet_interval_s"
    ] == pytest.approx(1.0)

    assert all(
        record["label"] is None
        for record in result.records
    )


def test_runner_rejects_unregistered_device(signed_batch):

    ca, _, inputs = signed_batch

    result = run_capture(
        ca,
        DeviceRegistry(),
        inputs[:1],
    )

    assert result.rejected == 1
    assert result.collected == 0


def test_runner_isolates_collection_runs(signed_batch):

    ca, registry, inputs = signed_batch

    first = run_capture(ca, registry, inputs)

    second = run_capture(ca, registry, inputs)

    assert first.collected == second.collected == 3

    assert first.duplicates == second.duplicates == 0

    assert second.records[0]["features"][
        "packet_interval_s"
    ] is None


def test_runner_does_not_claim_hardware_verification(
    signed_batch,
):

    ca, registry, inputs = signed_batch

    result = run_capture(
        ca,
        registry,
        inputs,
        SourceOrigin.PHYSICAL_DEMO,
    )

    assert all(
        record["physical_hardware_verified"] is False
        for record in result.records
    )

    assert all(
        record["production_approved"] is False
        for record in result.records
    )


def test_runner_rejects_empty_batch():

    with pytest.raises(ValueError, match="empty"):

        validate_capture_inputs([])


def test_runner_rejects_nonchronological_inputs(signed_batch):

    _, _, inputs = signed_batch

    earlier = replace(
        inputs[1],
        received_at=(
            inputs[1].received_at - timedelta(seconds=1)
        ),
    )

    with pytest.raises(ValueError, match="chronological"):

        validate_capture_inputs([
            inputs[0],
            earlier,
        ])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"raw_envelope": b""}, "envelope"),
        ({"expected_device_id": ""}, "device ID"),
        ({"expected_zone": ""}, "zone"),
        ({"scenario_id": ""}, "Scenario"),
        ({"operating_mode": "UNKNOWN"}, "operating mode"),
        ({"expected_interval_seconds": 0}, "interval"),
        ({"expected_interval_seconds": -1}, "interval"),
        ({"expected_interval_seconds": True}, "interval"),
        (
            {"expected_interval_seconds": float("nan")},
            "interval",
        ),
    ],
)
def test_runner_rejects_invalid_context(
    signed_batch,
    changes,
    message,
):

    _, _, inputs = signed_batch

    invalid = replace(inputs[0], **changes)

    with pytest.raises(ValueError, match=message):

        validate_capture_inputs([invalid])
