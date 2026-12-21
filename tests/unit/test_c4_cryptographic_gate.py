"""Unit tests for the deterministic C4 cryptographic gate (Part 4)."""

import json
from datetime import UTC, datetime, timedelta

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import (
    CheckName,
    CheckStatus,
    CryptographicGate,
)
from components.c4_trust.freshness import (
    FreshnessChecker,
    FreshnessPolicy,
    RecoveryContext,
)
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import C4RoutingOutcome, C4TrustLabel

NOW = datetime.now(UTC)

def make_gate(device_id="DEV-1", zone="Z01", **freshness_kwargs):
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
    policy = FreshnessPolicy(**freshness_kwargs)
    gate = CryptographicGate(
        verifier, freshness_checker=FreshnessChecker(policy)
    )
    sim = DeviceSimulator(device_id, zone, key, cert)
    return ca, key, cert, registry, gate, sim


def raw(sim, **kwargs) -> bytes:
    return json.dumps(sim.sign_telemetry(**kwargs).envelope).encode()


def check_status(result, name):
    return next(c for c in result.checks if c.name is name).status


def test_all_five_checks_pass() -> None:
    *_, gate, sim = make_gate()
    result = gate.evaluate(
        raw(sim, observed_at=NOW - timedelta(seconds=10)),
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )
    assert result.mandatory_security_pass
    assert result.trust_label is C4TrustLabel.TRUSTED
    assert result.routing_outcome is C4RoutingOutcome.ACCEPT
    for name in CheckName:
        assert check_status(result, name) is CheckStatus.PASS
    assert "SECURITY_CHECKS_PASSED" in result.reason_codes


def test_bad_signature_fails_closed() -> None:
    *_, gate, sim = make_gate()
    data = sim.sign_telemetry(observed_at=NOW).envelope
    data["signed_fields"]["sequence_no"] += 100
    result = gate.evaluate(
        json.dumps(data).encode(), at_time=NOW
    )
    assert not result.mandatory_security_pass
    assert result.trust_label is C4TrustLabel.UNTRUSTED
    assert result.routing_outcome is C4RoutingOutcome.REJECT
    assert check_status(result, CheckName.FRESHNESS) is CheckStatus.SKIPPED
    assert check_status(result, CheckName.REPLAY) is CheckStatus.SKIPPED


def test_device_identity_mismatch_fails_identity() -> None:
    *_, gate, sim = make_gate()
    result = gate.evaluate(
        raw(sim, observed_at=NOW),
        expected_device_id="DEV-OTHER",
        at_time=NOW,
    )
    assert not result.mandatory_security_pass
    assert check_status(result, CheckName.IDENTITY) is CheckStatus.FAIL
    assert "DEVICE_IDENTITY_MISMATCH" in result.reason_codes


def test_stale_packet_fails_freshness_only() -> None:
    *_, gate, sim = make_gate(max_age_seconds=60)
    result = gate.evaluate(
        raw(sim, observed_at=NOW - timedelta(seconds=120)),
        expected_device_id="DEV-1",
        at_time=NOW,
    )
    assert not result.mandatory_security_pass
    assert check_status(result, CheckName.IDENTITY) is CheckStatus.PASS
    assert check_status(result, CheckName.AUTHENTICATION) is CheckStatus.PASS
    assert check_status(result, CheckName.FRESHNESS) is CheckStatus.FAIL
    assert "STALE_PACKET" in result.reason_codes
    assert check_status(result, CheckName.REPLAY) is CheckStatus.SKIPPED


def test_future_timestamp_fails() -> None:
    *_, gate, sim = make_gate()
    result = gate.evaluate(
        raw(sim, observed_at=NOW + timedelta(hours=2)), at_time=NOW
    )
    assert not result.mandatory_security_pass
    assert "FUTURE_TIMESTAMP" in result.reason_codes


def test_replay_rejected() -> None:
    *_, gate, sim = make_gate()
    pkt = raw(sim, observed_at=NOW, sequence_no=1, packet_id="RP-1")
    assert gate.evaluate(pkt, at_time=NOW).mandatory_security_pass
    # Identical retransmission: idempotent duplicate, still passes.
    dup = gate.evaluate(pkt, at_time=NOW)
    assert dup.mandatory_security_pass
    assert dup.is_idempotent_duplicate
    assert "DUPLICATE_RETRANSMISSION" in dup.reason_codes
    # Same packet_id, different content -> conflict.
    env = json.loads(pkt)
    env["signed_fields"]["sequence_no"] = 2
    # re-sign needed for valid sig; simulate attacker reuse with valid sig
    # by signing a second packet reusing packet_id but different content.
    env2 = sim.sign_telemetry(
        packet_id="RP-1", sequence_no=2, observed_at=NOW
    ).envelope
    conflict = gate.evaluate(json.dumps(env2).encode(), at_time=NOW)
    assert not conflict.mandatory_security_pass
    assert "REPLAY_PACKET_ID_CONFLICT" in conflict.reason_codes
    assert check_status(conflict, CheckName.REPLAY) is CheckStatus.FAIL


def test_sequence_reuse_rejected() -> None:
    *_, gate, sim = make_gate()
    gate.evaluate(raw(sim, observed_at=NOW, sequence_no=5, packet_id="A"), at_time=NOW)
    result = gate.evaluate(
        raw(sim, observed_at=NOW, sequence_no=3, packet_id="B"), at_time=NOW
    )
    assert not result.mandatory_security_pass
    assert "REPLAY_SEQUENCE_REUSE" in result.reason_codes


def test_session_reset_legitimate() -> None:
    *_, gate, sim = make_gate()
    gate.evaluate(raw(sim, observed_at=NOW, sequence_no=50, packet_id="A"), at_time=NOW)
    sim.reboot("boot-2")
    result = gate.evaluate(
        raw(sim, observed_at=NOW, sequence_no=1, packet_id="B"), at_time=NOW
    )
    assert result.mandatory_security_pass
    assert "SESSION_RESET" in result.reason_codes


def test_authorized_recovery_passes_freshness() -> None:
    *_, gate, sim = make_gate(max_age_seconds=60)
    observed = NOW - timedelta(hours=1)
    ctx = RecoveryContext(
        recovery_request_id="REC-1",
        device_id="DEV-1",
        observed_not_before=observed - timedelta(minutes=1),
        observed_not_after=observed + timedelta(minutes=1),
        issued_at=NOW - timedelta(minutes=5),
    )
    result = gate.evaluate(
        raw(sim, observed_at=observed, sequence_no=1, packet_id="REC-1"),
        expected_device_id="DEV-1",
        at_time=NOW,
        recovery_context=ctx,
    )
    assert result.mandatory_security_pass
    assert result.is_recovery
    assert "AUTHORIZED_RECOVERY_REPLAY" in result.reason_codes


def test_unauthorized_recovery_still_rejected() -> None:
    *_, gate, sim = make_gate(max_age_seconds=60)
    # No recovery context: stale fails.
    result = gate.evaluate(
        raw(sim, observed_at=NOW - timedelta(hours=1), sequence_no=1, packet_id="R1"),
        at_time=NOW,
    )
    assert not result.mandatory_security_pass
    assert "STALE_PACKET" in result.reason_codes


def test_failed_packet_does_not_poison_replay_state() -> None:
    *_, gate, sim = make_gate()
    # Tampered packet fails signature -> must not consume sequence.
    env = sim.sign_telemetry(observed_at=NOW, sequence_no=1, packet_id="T1").envelope
    env["signed_fields"]["zone_id"] = "Z99"
    bad = gate.evaluate(json.dumps(env).encode(), at_time=NOW)
    assert not bad.mandatory_security_pass
    # Legit retransmission of seq 1 still accepted (state untouched).
    good = gate.evaluate(
        raw(sim, observed_at=NOW, sequence_no=1, packet_id="T1"), at_time=NOW
    )
    # packet_id T1 was never recorded, seq1 accepted as new.
    assert good.mandatory_security_pass


def test_zone_authorization_enforced() -> None:
    *_, gate, sim = make_gate(zone="Z01")
    result = gate.evaluate(
        raw(sim, observed_at=NOW), expected_zone="Z02", at_time=NOW
    )
    assert not result.mandatory_security_pass
    assert "ZONE_NOT_AUTHORIZED" in result.reason_codes


def test_malformed_packet_fails_closed() -> None:
    *_, gate, _ = make_gate()
    result = gate.evaluate(b"garbage", at_time=NOW)
    assert not result.mandatory_security_pass
    assert result.trust_label is C4TrustLabel.UNTRUSTED
    assert result.routing_outcome is C4RoutingOutcome.REJECT


def test_signed_packet_wrong_authorized_zone_rejected() -> None:
    _, key, cert, _, gate, _ = make_gate()
    wrong_zone_device = DeviceSimulator("DEV-1", "Z99", key, cert)

    result = gate.evaluate(
        raw(wrong_zone_device, observed_at=NOW),
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
    )

    assert not result.mandatory_security_pass
    assert result.routing_outcome is C4RoutingOutcome.REJECT
    assert check_status(result, CheckName.IDENTITY) is CheckStatus.FAIL
    assert "ZONE_BINDING_MISMATCH" in result.reason_codes


def test_signed_packet_wrong_registry_zone_rejected() -> None:
    _, key, cert, _, gate, _ = make_gate()
    wrong_zone_device = DeviceSimulator("DEV-1", "Z99", key, cert)

    result = gate.evaluate(
        raw(wrong_zone_device, observed_at=NOW),
        expected_device_id="DEV-1",
        at_time=NOW,
    )

    assert not result.mandatory_security_pass
    assert result.routing_outcome is C4RoutingOutcome.REJECT
    assert check_status(result, CheckName.IDENTITY) is CheckStatus.FAIL


def test_historical_gap_requires_bound_recovery_protocol() -> None:
    """A time-range context alone must not bypass replay protection."""

    *_, gate, sim = make_gate(max_age_seconds=60)

    observed = NOW - timedelta(hours=1)

    historical = raw(
        sim,
        observed_at=observed,
        sequence_no=3,
        packet_id="REC-GAP-3",
    )

    latest = raw(
        sim,
        observed_at=NOW,
        sequence_no=5,
        packet_id="LIVE-5",
    )

    accepted = gate.evaluate(latest, at_time=NOW)

    assert accepted.mandatory_security_pass

    state_before = gate.replay_guard.export_state()

    without_context = gate.evaluate(
        historical,
        at_time=NOW,
    )

    assert not without_context.mandatory_security_pass
    assert "STALE_PACKET" in without_context.reason_codes

    context = RecoveryContext(
        recovery_request_id="REC-GAP-001",
        device_id="DEV-1",
        observed_not_before=observed - timedelta(minutes=1),
        observed_not_after=observed + timedelta(minutes=1),
        issued_at=NOW - timedelta(minutes=5),
    )

    with_context = gate.evaluate(
        historical,
        expected_device_id="DEV-1",
        expected_zone="Z01",
        at_time=NOW,
        recovery_context=context,
    )

    assert check_status(
        with_context, CheckName.FRESHNESS
    ) is CheckStatus.PASS

    assert check_status(
        with_context, CheckName.REPLAY
    ) is CheckStatus.FAIL

    assert not with_context.mandatory_security_pass
    assert "REPLAY_SEQUENCE_REUSE" in with_context.reason_codes

    assert gate.replay_guard.export_state() == state_before

    next_packet = raw(
        sim,
        observed_at=NOW,
        sequence_no=6,
        packet_id="LIVE-6",
    )

    assert gate.evaluate(
        next_packet, at_time=NOW
    ).mandatory_security_pass

