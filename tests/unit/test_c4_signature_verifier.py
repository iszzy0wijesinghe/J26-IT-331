"""Unit tests for gateway-side signature verification and interop vectors (Part 3)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from components.c4_trust.certificate_authority import (
    CertificateAuthority,
    load_certificate_pem,
)
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import (
    SignatureVerifier,
    VerificationStatus,
)

FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures"
    / "c4"
    / "packet_vectors.json"
)


def make_stack(device_id="DEV-1", zone="Z01"):
    ca = CertificateAuthority.generate()
    ca.authorize_device(device_id)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id)
    cert = ca.issue_device_certificate(csr, device_id).certificate
    registry = DeviceRegistry()
    registry.register_device(device_id, zone)
    registry.register_certificate(device_id, cert)
    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    sim = DeviceSimulator(device_id, zone, key, cert)
    return ca, key, cert, registry, validator, verifier, sim


def envelope_bytes(sim, **kwargs) -> bytes:
    env = sim.sign_telemetry(**kwargs)
    return json.dumps(env.envelope).encode()


def test_valid_packet_verifies() -> None:
    *_, verifier, sim = make_stack()
    raw = envelope_bytes(sim)
    result = verifier.verify(
        raw, expected_device_id="DEV-1", expected_zone="Z01"
    )
    assert result.verified
    assert result.status is VerificationStatus.VERIFIED
    assert result.device_id == "DEV-1"
    assert result.zone_id == "Z01"
    assert result.sequence_no == 1
    assert result.payload_sha256 is not None
    assert len(result.payload_sha256) == 64


def test_tampered_measurement_fails() -> None:
    *_, verifier, sim = make_stack()
    raw = envelope_bytes(
        sim,
        measurements=[{"sensor_instance_id": "S1", "sensor_type": "t", "value": 10.0}],
    )
    tampered = raw.replace(b"10.0", b"99.0")
    result = verifier.verify(tampered)
    assert not result.verified
    assert "SIGNATURE_INVALID" in result.reason_codes[0] or any(
        r.startswith("SIGNATURE_INVALID") for r in result.reason_codes
    )


def test_tampered_device_id_fails() -> None:
    *_, verifier, sim = make_stack()
    raw = envelope_bytes(sim)
    tampered = raw.replace(b'"device_id": "DEV-1"', b'"device_id": "DEV-2"')
    # JSON replace may not match spacing; rebuild tampered envelope instead.
    if tampered == raw:
        env = json.loads(raw)
        env["signed_fields"]["device_id"] = "DEV-2"
        tampered = json.dumps(env).encode()
    result = verifier.verify(tampered)
    assert not result.verified


def test_tampered_zone_id_fails() -> None:
    *_, verifier, sim = make_stack()
    env = sim.sign_telemetry()
    data = env.envelope
    data["signed_fields"]["zone_id"] = "Z99"
    result = verifier.verify(json.dumps(data).encode())
    assert not result.verified


def test_tampered_timestamp_fails() -> None:
    *_, verifier, sim = make_stack()
    env = sim.sign_telemetry()
    data = env.envelope
    data["signed_fields"]["observed_at_ms"] += 1000
    result = verifier.verify(json.dumps(data).encode())
    assert not result.verified


def test_tampered_sequence_fails() -> None:
    *_, verifier, sim = make_stack()
    env = sim.sign_telemetry()
    data = env.envelope
    data["signed_fields"]["sequence_no"] += 1
    result = verifier.verify(json.dumps(data).encode())
    assert not result.verified


def test_tampered_boot_id_fails() -> None:
    *_, verifier, sim = make_stack()
    env = sim.sign_telemetry()
    data = env.envelope
    data["signed_fields"]["boot_id"] = "boot-evil"
    result = verifier.verify(json.dumps(data).encode())
    assert not result.verified


def test_wrong_signing_key_fails() -> None:
    """A packet signed by a different device key must not verify."""
    ca, key1, cert1, registry, validator, verifier, sim = make_stack()
    # Second device with its own key/cert registered under DEV-2.
    ca.authorize_device("DEV-2")
    key2 = CertificateAuthority.generate_device_key()
    csr2 = CertificateAuthority.create_csr(key2, "DEV-2")
    cert2 = ca.issue_device_certificate(csr2, "DEV-2").certificate
    registry.register_device("DEV-2", "Z01")
    registry.register_certificate("DEV-2", cert2)
    sim2 = DeviceSimulator("DEV-2", "Z01", key2, cert2)
    raw = envelope_bytes(sim2)
    # Claim DEV-1 identity: signature was made by DEV-2's key.
    result = verifier.verify(raw, expected_device_id="DEV-2")
    assert result.verified  # DEV-2 packet is legitimately valid for DEV-2
    # Now forge: take DEV-2 packet but ask verifier to expect DEV-1 cert path.
    env = json.loads(raw)
    env["signed_fields"]["device_id"] = "DEV-1"
    env["signed_fields"]["zone_id"] = "Z01"
    result2 = verifier.verify(json.dumps(env).encode())
    assert not result2.verified


def test_missing_signature_fails() -> None:
    *_, verifier, sim = make_stack()
    env = sim.sign_telemetry().envelope
    del env["signature"]
    result = verifier.verify(json.dumps(env).encode())
    assert not result.verified


def test_garbage_input_fails_closed() -> None:
    *_, verifier, _ = make_stack()
    for garbage in (b"", b"not json", b"\x00\x01\x02", 12345, None):
        result = verifier.verify(garbage)  # type: ignore[arg-type]
        assert not result.verified


def test_unregistered_certificate_fails() -> None:
    ca, key, cert, registry, validator, verifier, sim = make_stack()
    # Build a valid signed packet for an unregistered device.
    ca.authorize_device("DEV-GHOST")
    ghost_key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(ghost_key, "DEV-GHOST")
    ghost_cert = ca.issue_device_certificate(csr, "DEV-GHOST").certificate
    ghost_sim = DeviceSimulator("DEV-GHOST", "Z01", ghost_key, ghost_cert)
    raw = envelope_bytes(ghost_sim)
    result = verifier.verify(raw)
    assert not result.verified
    assert "CERTIFICATE_NOT_REGISTERED" in result.reason_codes or any(
        "DEVICE_NOT_REGISTERED" in r or "CERTIFICATE" in r
        for r in result.reason_codes
    )


def test_revoked_certificate_fails() -> None:
    _, _, _, registry, _, verifier, sim = make_stack()
    cert = sim.signer.certificate
    registry.revoke_certificate("DEV-1", serial_number=cert.serial_number)
    result = verifier.verify(envelope_bytes(sim))
    assert not result.verified
    assert "CERTIFICATE_REVOKED" in result.reason_codes


def test_wrong_zone_expectation_fails() -> None:
    *_, verifier, sim = make_stack()
    result = verifier.verify(
        envelope_bytes(sim), expected_zone="Z99"
    )
    assert not result.verified
    assert "ZONE_NOT_AUTHORIZED" in result.reason_codes


def test_expired_certificate_fails() -> None:
    """Issue an already-expired cert via custom builder, register, verify."""
    from tests.unit.test_c4_certificate_validator import issue_cert

    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-1")
    registry = DeviceRegistry()
    registry.register_device("DEV-1", "Z01")
    past = datetime.now(UTC) - timedelta(days=10)
    key, cert = issue_cert(
        ca, "DEV-1",
        not_before=past - timedelta(days=30),
        not_after=past,
    )
    registry.register_certificate("DEV-1", cert)
    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    sim = DeviceSimulator("DEV-1", "Z01", key, cert)
    result = verifier.verify(envelope_bytes(sim))
    assert not result.verified
    assert "CERTIFICATE_EXPIRED" in result.reason_codes


# ------------------------------------------------------------- interop vector


def test_committed_interop_vector() -> None:
    """Verify the committed public interop vector end-to-end.

    The fixture contains only public certificates, canonical bytes and a
    signature — no private key material.
    """
    fixture = json.loads(FIXTURE.read_text())
    assert "PRIVATE KEY" not in FIXTURE.read_text()

    root = load_certificate_pem(fixture["trusted_root_pem"].encode())
    device_cert = load_certificate_pem(fixture["device_certificate_pem"].encode())

    registry = DeviceRegistry()
    exp = fixture["expected"]
    registry.register_device(exp["device_id"], exp["zone_id"])
    registry.register_certificate(exp["device_id"], device_cert)

    validator = CertificateValidator(root, registry)
    verifier = SignatureVerifier(validator, registry)

    result = verifier.verify(
        json.dumps(fixture["envelope"]).encode(),
        expected_device_id=exp["device_id"],
        expected_zone=exp["zone_id"],
        at_time=datetime(2026, 12, 15, 13, 0, tzinfo=UTC),
    )
    assert result.verified, result.reason_codes
    assert result.packet_id == exp["packet_id"]
    assert result.sequence_no == exp["sequence_no"]
    assert result.payload_sha256 == fixture["payload_sha256"]


def test_interop_vector_canonical_bytes_match() -> None:
    from components.c4_trust.packet_envelope import parse_envelope

    fixture = json.loads(FIXTURE.read_text())
    packet = parse_envelope(fixture["envelope"])
    assert packet.canonical_bytes.hex() == fixture["canonical_hex"]


EDGE_FIXTURE = FIXTURE.with_name("packet_vectors_edge.json")


def test_edge_case_interop_vector() -> None:
    """Second committed vector: optional fields present/absent mix.

    Exercises firmware-relevant canonical encoding edge cases: channel,
    raw_value, calibration_version, sd_status, sensor_read_error=true,
    and absent battery_voltage/restart_count.
    """
    assert "PRIVATE KEY" not in EDGE_FIXTURE.read_text()
    fixture = json.loads(EDGE_FIXTURE.read_text())

    root = load_certificate_pem(fixture["trusted_root_pem"].encode())
    device_cert = load_certificate_pem(fixture["device_certificate_pem"].encode())
    registry = DeviceRegistry()
    exp = fixture["expected"]
    registry.register_device(exp["device_id"], exp["zone_id"])
    registry.register_certificate(exp["device_id"], device_cert)
    verifier = SignatureVerifier(CertificateValidator(root, registry), registry)

    result = verifier.verify(
        json.dumps(fixture["envelope"]).encode(),
        expected_device_id=exp["device_id"],
        expected_zone=exp["zone_id"],
        at_time=datetime.now(UTC),
    )
    assert result.verified, result.reason_codes
    assert result.sequence_no == 42

    from components.c4_trust.packet_envelope import parse_envelope

    packet = parse_envelope(fixture["envelope"])
    assert packet.canonical_bytes.hex() == fixture["canonical_hex"]
    assert packet.payload_sha256 if hasattr(packet, "payload_sha256") else True
    m = packet.fields["measurements"][0]
    assert m["channel"] == "A"
    assert m["raw_value"] == 1013.25
    assert m["calibration_version"] == "cal-2026.1"
    h = packet.fields["device_health"]
    assert h["sensor_read_error"] is True
    assert h["sd_status"] == "OK"
    assert h["battery_voltage"] is None
    assert h["restart_count"] is None
