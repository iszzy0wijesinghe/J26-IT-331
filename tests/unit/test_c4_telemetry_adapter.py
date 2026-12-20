"""Unit tests for the C4 telemetry adapter (signed packet -> TelemetryPacket).

Covers field mapping, trusted-context requirements, server-authorized
identity/zone enforcement, and rejection of malformed values. The adapter
must never invent telemetry values or trust device-supplied identity.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.packet_envelope import (
    SignedPacket,
    parse_envelope,
)
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.telemetry_adapter import (
    TelemetryAdapterError,
    signed_packet_to_telemetry,
)
from shared.enums import SourceOrigin

NOW = datetime.now(UTC) + timedelta(minutes=1)
RECEIVED = NOW + timedelta(seconds=2)


def make_sim() -> tuple[DeviceSimulator, dict]:
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-1")
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, "DEV-1")
    cert = ca.issue_device_certificate(csr, "DEV-1").certificate
    sim = DeviceSimulator("DEV-1", "Z01", key, cert)
    return sim, {}


def signed_packet(sim: DeviceSimulator, **kwargs) -> SignedPacket:
    env = sim.sign_telemetry(**kwargs).envelope
    return parse_envelope(json.dumps(env).encode())


def fake_packet(**field_overrides) -> SignedPacket:
    """Build a SignedPacket directly, bypassing envelope validation, to
    exercise adapter-level rejection of malformed field values."""
    fields = {
        "protocol_version": "c4pkt/1",
        "packet_id": "pkt-1",
        "device_id": "DEV-1",
        "zone_id": "Z01",
        "observed_at_ms": int(NOW.timestamp() * 1000),
        "boot_id": "boot-1",
        "sequence_no": 7,
        "certificate_id": "sha256:" + "0" * 64,
        "signature_algorithm": "ECDSA-P256-SHA256",
        "message_type": "TELEMETRY",
        "measurements": [
            {
                "sensor_instance_id": "rain-1",
                "sensor_type": "RAINGAUGE",
                "channel": None,
                "raw_value": None,
                "value": 12.5,
                "unit": "mm",
                "calibration_version": None,
            }
        ],
        "device_health": {},
    }
    fields.update(field_overrides)
    return SignedPacket(
        fields=fields,
        signature_b64="c2ln",
        certificate_id=fields["certificate_id"],
    )


# ------------------------------------------------------------------ mapping


def test_valid_packet_maps_all_contract_fields() -> None:
    sim, _ = make_sim()
    packet = signed_packet(
        sim,
        observed_at=NOW,
        measurements=[
            {
                "sensor_instance_id": "rain-1",
                "sensor_type": "RAINGAUGE",
                "value": 12.5,
                "unit": "mm",
            }
        ],
        device_health={"battery_voltage": 3.7, "restart_count": 2},
    )
    tp = signed_packet_to_telemetry(
        packet,
        received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        correlation_id="corr-9",
        test_run_id="run-3",
    )
    assert tp.packet_id == packet.packet_id
    assert tp.device_id == "DEV-1"
    assert tp.zone_id == "Z01"
    assert tp.boot_id == packet.boot_id
    assert tp.sequence_no == packet.sequence_no
    assert tp.observed_at == packet.observed_at
    assert tp.observed_at.tzinfo is not None
    assert tp.received_at == RECEIVED
    assert tp.message_type == "TELEMETRY"
    assert len(tp.measurements) == 1
    m = tp.measurements[0]
    assert m.sensor_instance_id == "rain-1"
    assert m.sensor_type == "RAINGAUGE"
    assert m.value == pytest.approx(12.5)
    assert m.unit == "mm"
    assert tp.device_health.battery_voltage == pytest.approx(3.7)
    assert tp.device_health.restart_count == 2
    assert tp.source_origin is SourceOrigin.SIMULATED
    assert tp.correlation_id == "corr-9"
    assert tp.test_run_id == "run-3"
    assert tp.schema_version


def test_security_metadata_preserves_signed_meaning() -> None:
    sim, _ = make_sim()
    packet = signed_packet(sim, observed_at=NOW)
    tp = signed_packet_to_telemetry(
        packet, received_at=RECEIVED, source_origin=SourceOrigin.SIMULATED
    )
    assert tp.security.session_id == packet.boot_id
    assert tp.security.credential_id == packet.certificate_id
    assert tp.security.integrity_present is True
    assert tp.security.freshness_counter == packet.sequence_no


def test_gateway_transport_metadata_is_mapped_not_signed() -> None:
    sim, _ = make_sim()
    env = sim.sign_telemetry(observed_at=NOW).envelope
    env["gateway"] = {
        "received_at": RECEIVED.isoformat(),
        "rssi_dbm": -87.5,
        "snr_db": 9.0,
        "retry_count": 1,
        "gateway_id": "gw-1",
    }
    packet = parse_envelope(env)
    tp = signed_packet_to_telemetry(
        packet, received_at=RECEIVED, source_origin=SourceOrigin.PHYSICAL_DEMO
    )
    assert tp.transport.rssi_dbm == pytest.approx(-87.5)
    assert tp.transport.snr_db == pytest.approx(9.0)
    assert tp.transport.retry_count == 1
    assert tp.transport.gateway_id == "gw-1"
    # Transport metadata must NOT override the caller-supplied receipt time.
    assert tp.received_at == RECEIVED


def test_empty_measurements_and_health_are_not_invented() -> None:
    sim, _ = make_sim()
    packet = signed_packet(sim, observed_at=NOW)
    tp = signed_packet_to_telemetry(
        packet, received_at=RECEIVED, source_origin=SourceOrigin.SIMULATED
    )
    assert tp.measurements == []
    assert tp.device_health.battery_voltage is None
    assert tp.device_health.restart_count is None


# ------------------------------------------------------- trusted context


def test_received_at_must_be_timezone_aware() -> None:
    packet = fake_packet()
    with pytest.raises(TelemetryAdapterError, match="received_at"):
        signed_packet_to_telemetry(
            packet,
            received_at=datetime(2026, 1, 1),  # naive
            source_origin=SourceOrigin.SIMULATED,
        )


def test_expected_device_id_match_and_mismatch() -> None:
    packet = fake_packet()
    ok = signed_packet_to_telemetry(
        packet,
        received_at=RECEIVED,
        source_origin=SourceOrigin.SIMULATED,
        expected_device_id="DEV-1",
        expected_zone="Z01",
    )
    assert ok.device_id == "DEV-1"
    with pytest.raises(TelemetryAdapterError, match="device_id mismatch"):
        signed_packet_to_telemetry(
            packet,
            received_at=RECEIVED,
            source_origin=SourceOrigin.SIMULATED,
            expected_device_id="DEV-OTHER",
        )


def test_expected_zone_mismatch_rejected() -> None:
    packet = fake_packet()
    with pytest.raises(TelemetryAdapterError, match="zone_id mismatch"):
        signed_packet_to_telemetry(
            packet,
            received_at=RECEIVED,
            source_origin=SourceOrigin.SIMULATED,
            expected_zone="Z99",
        )


def test_rejects_non_signed_packet() -> None:
    with pytest.raises(TelemetryAdapterError, match="SignedPacket"):
        signed_packet_to_telemetry(
            {"packet_id": "x"},  # type: ignore[arg-type]
            received_at=RECEIVED,
            source_origin=SourceOrigin.SIMULATED,
        )


# ------------------------------------------------------------- rejection


def test_measurement_without_value_rejected() -> None:
    packet = fake_packet(
        measurements=[
            {
                "sensor_instance_id": "rain-1",
                "sensor_type": "RAINGAUGE",
                "channel": None,
                "raw_value": None,
                "value": None,
                "unit": None,
                "calibration_version": None,
            }
        ]
    )
    with pytest.raises(TelemetryAdapterError, match="measurement"):
        signed_packet_to_telemetry(
            packet, received_at=RECEIVED, source_origin=SourceOrigin.SIMULATED
        )


def test_invalid_sequence_no_rejected() -> None:
    packet = fake_packet(sequence_no="not-an-int")
    with pytest.raises(TelemetryAdapterError, match="sequence_no"):
        signed_packet_to_telemetry(
            packet, received_at=RECEIVED, source_origin=SourceOrigin.SIMULATED
        )


def test_missing_boot_id_rejected() -> None:
    packet = fake_packet(boot_id="")
    with pytest.raises(TelemetryAdapterError, match="boot_id"):
        signed_packet_to_telemetry(
            packet, received_at=RECEIVED, source_origin=SourceOrigin.SIMULATED
        )


def test_negative_restart_count_rejected() -> None:
    packet = fake_packet(device_health={"restart_count": -1})
    with pytest.raises(TelemetryAdapterError, match="device_health"):
        signed_packet_to_telemetry(
            packet, received_at=RECEIVED, source_origin=SourceOrigin.SIMULATED
        )


def test_source_origin_is_required_explicit_config() -> None:
    packet = fake_packet()
    for origin in (
        SourceOrigin.PHYSICAL_DEMO,
        SourceOrigin.SYNTHETIC,
        SourceOrigin.SIMULATED,
        SourceOrigin.EXTERNAL,
    ):
        tp = signed_packet_to_telemetry(
            packet, received_at=RECEIVED, source_origin=origin
        )
        assert tp.source_origin is origin
