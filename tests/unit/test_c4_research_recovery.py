"""Tests for simulation-only C4 recovery authorization."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.research_recovery import (
    ResearchRecoveryGrant,
    recovery_proof_bytes,
    verify_research_recovery,
)
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import SourceOrigin


@pytest.fixture
def recovery_case():
    device_id = "SIM-REC-01"

    ca = CertificateAuthority.generate()
    ca.authorize_device(device_id)

    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id)

    certificate = ca.issue_device_certificate(
        csr, device_id
    ).certificate

    registry = DeviceRegistry()
    registry.register_device(device_id, "Z01")
    registry.register_certificate(device_id, certificate)

    verifier = SignatureVerifier(
        CertificateValidator(ca.certificate, registry),
        registry,
    )

    simulator = DeviceSimulator(
        device_id,
        "Z01",
        key,
        certificate,
    )

    now = datetime.now(UTC)
    observed = now - timedelta(hours=1)

    envelope = simulator.sign_telemetry(
        packet_id="REC-PACKET-03",
        sequence_no=3,
        observed_at=observed,
    ).envelope

    packet = parse_envelope(envelope)

    grant = ResearchRecoveryGrant(
        request_id="REC-001",
        device_id=device_id,
        zone_id="Z01",
        boot_id=packet.boot_id,
        sequence_no=3,
        observed_not_before=observed - timedelta(minutes=1),
        observed_not_after=observed + timedelta(minutes=1),
        issued_at=now - timedelta(minutes=1),
        expires_at=now + timedelta(minutes=5),
    )

    proof = key.sign(
        recovery_proof_bytes(grant, packet),
        ec.ECDSA(hashes.SHA256()),
    )

    return SimpleNamespace(
        ca=ca,
        key=key,
        certificate=certificate,
        verifier=verifier,
        simulator=simulator,
        now=now,
        observed=observed,
        envelope=envelope,
        packet=packet,
        grant=grant,
        proof=proof,
    )


def verify(case, **overrides):
    parameters = {
        "grant": case.grant,
        "raw_envelope": case.envelope,
        "proof_signature": case.proof,
        "verifier": case.verifier,
        "certificate": case.certificate,
        "at_time": case.now,
        "source_origin": SourceOrigin.SIMULATED,
    }

    parameters.update(overrides)

    return verify_research_recovery(**parameters)


def test_valid_recovery_proof(recovery_case):
    assert verify(recovery_case)


def test_expired_grant(recovery_case):
    case = recovery_case

    assert not verify(
        case,
        at_time=case.grant.expires_at,
    )


def test_future_grant(recovery_case):
    case = recovery_case

    assert not verify(
        case,
        at_time=case.grant.issued_at - timedelta(seconds=1),
    )


@pytest.mark.parametrize(
    ("field_name", "value"),
    [
        ("device_id", "OTHER-DEVICE"),
        ("zone_id", "Z99"),
        ("boot_id", "OTHER-BOOT"),
        ("sequence_no", 9),
    ],
)
def test_wrong_recovery_binding(
    recovery_case,
    field_name,
    value,
):
    case = recovery_case

    grant = replace(
        case.grant,
        **{field_name: value},
    )

    proof = case.key.sign(
        recovery_proof_bytes(grant, case.packet),
        ec.ECDSA(hashes.SHA256()),
    )

    assert not verify(
        case,
        grant=grant,
        proof_signature=proof,
    )


def test_wrong_historical_time_range(recovery_case):
    case = recovery_case

    grant = replace(
        case.grant,
        observed_not_before=case.observed - timedelta(minutes=10),
        observed_not_after=case.observed - timedelta(minutes=5),
    )

    proof = case.key.sign(
        recovery_proof_bytes(grant, case.packet),
        ec.ECDSA(hashes.SHA256()),
    )

    assert not verify(
        case,
        grant=grant,
        proof_signature=proof,
    )


def test_changed_request_id(recovery_case):
    case = recovery_case

    grant = replace(
        case.grant,
        request_id="OTHER-REQUEST",
    )

    assert not verify(case, grant=grant)


def test_changed_challenge(recovery_case):
    case = recovery_case

    challenge = (
        "a" * 64
        if case.grant.challenge != "a" * 64
        else "b" * 64
    )

    grant = replace(
        case.grant,
        challenge=challenge,
    )

    assert not verify(case, grant=grant)


def test_wrong_signing_key(recovery_case):
    case = recovery_case

    attacker_key = ec.generate_private_key(
        ec.SECP256R1()
    )

    proof = attacker_key.sign(
        recovery_proof_bytes(case.grant, case.packet),
        ec.ECDSA(hashes.SHA256()),
    )

    assert not verify(
        case,
        proof_signature=proof,
    )


def test_modified_original_packet(recovery_case):
    case = recovery_case

    modified = deepcopy(case.envelope)
    modified["signed_fields"]["sequence_no"] = 8

    assert not verify(
        case,
        raw_envelope=modified,
    )


def test_proof_cannot_be_reused_for_different_packet(recovery_case):
    case = recovery_case

    other = case.simulator.sign_telemetry(
        packet_id="OTHER-PACKET",
        sequence_no=3,
        observed_at=case.observed,
    ).envelope

    assert not verify(
        case,
        raw_envelope=other,
    )


def test_unrelated_certificate(recovery_case):
    case = recovery_case

    assert not verify(
        case,
        certificate=case.ca.certificate,
    )


def test_invalid_proof_signature(recovery_case):
    assert not verify(
        recovery_case,
        proof_signature=b"invalid-signature",
    )


def test_physical_origin_not_enabled(recovery_case):
    assert not verify(
        recovery_case,
        source_origin=SourceOrigin.PHYSICAL_DEMO,
    )


def test_proof_verification_does_not_consume_grant(recovery_case):
    """Authorization consumption belongs to the next processing layer."""

    assert verify(recovery_case)
    assert verify(recovery_case)
