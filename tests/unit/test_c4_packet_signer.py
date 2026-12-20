"""Unit tests for C4 packet signing and the Python device simulator (Part 3)."""

import json
from datetime import datetime

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.packet_signer import (
    DeviceSimulator,
    PacketSigner,
    SigningError,
)
from components.c4_trust.registry import certificate_fingerprint


def make_device(device_id="DEV-1", zone="Z01"):
    ca = CertificateAuthority.generate()
    ca.authorize_device(device_id)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id)
    cert = ca.issue_device_certificate(csr, device_id).certificate
    sim = DeviceSimulator(device_id, zone, key, cert)
    return ca, key, cert, sim


def test_signer_rejects_mismatched_key() -> None:
    _, key, cert, _ = make_device()
    other_key = CertificateAuthority.generate_device_key()
    with pytest.raises(SigningError):
        PacketSigner(other_key, cert)
    # Correct key works.
    PacketSigner(key, cert)


def test_signer_rejects_non_ec_key() -> None:
    _, key, cert, _ = make_device()
    with pytest.raises(SigningError):
        PacketSigner(object(), cert)  # type: ignore[arg-type]


def test_certificate_id_is_sha256_fingerprint() -> None:
    _, _, cert, sim = make_device()
    assert sim.certificate_id == f"sha256:{certificate_fingerprint(cert)}"


def test_signed_envelope_parses_and_verifies_signature() -> None:
    import base64

    from cryptography.hazmat.primitives import hashes

    _, key, cert, sim = make_device()
    env = sim.sign_telemetry(
        measurements=[
            {"sensor_instance_id": "S1", "sensor_type": "t", "value": 1.0}
        ]
    )
    packet = parse_envelope(json.dumps(env.envelope).encode())
    assert packet.canonical_bytes == env.canonical_bytes
    # Signature verifies against the certificate public key.
    signature = base64.b64decode(packet.signature_b64)
    cert.public_key().verify(
        signature, packet.canonical_bytes, ec.ECDSA(hashes.SHA256())
    )


def test_signature_changes_with_fields() -> None:
    _, _, _, sim = make_device()
    e1 = sim.sign_telemetry(packet_id="P1", sequence_no=1)
    e2 = sim.sign_telemetry(packet_id="P2", sequence_no=2)
    assert e1.envelope["signature"] != e2.envelope["signature"]
    assert e1.payload_sha256 != e2.payload_sha256


def test_private_key_not_in_envelope() -> None:
    _, key, _, sim = make_device()
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    env = sim.sign_telemetry()
    blob = json.dumps(env.envelope)
    assert "PRIVATE KEY" not in blob
    assert pem.decode() not in blob


def test_simulator_sequence_and_reboot() -> None:
    _, _, _, sim = make_device()
    e1 = sim.sign_telemetry()
    e2 = sim.sign_telemetry()
    assert e1.envelope["signed_fields"]["sequence_no"] == 1
    assert e2.envelope["signed_fields"]["sequence_no"] == 2
    sim.reboot("boot-new")
    e3 = sim.sign_telemetry()
    assert e3.envelope["signed_fields"]["sequence_no"] == 1
    assert e3.envelope["signed_fields"]["boot_id"] == "boot-new"


def test_observed_at_must_be_aware() -> None:
    _, _, cert, sim = make_device()
    with pytest.raises(SigningError):
        sim.sign_telemetry(observed_at=datetime(2026, 12, 15))


def test_envelope_is_json_serializable() -> None:
    _, _, _, sim = make_device()
    env = sim.sign_telemetry()
    roundtrip = json.loads(json.dumps(env.envelope))
    assert parse_envelope(roundtrip).packet_id == env.envelope["signed_fields"]["packet_id"]
