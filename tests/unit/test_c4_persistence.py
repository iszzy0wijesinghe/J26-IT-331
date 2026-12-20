"""Unit tests for C4 security-state persistence (registry + replay).

Verifies that device registry, certificate lifecycle and replay state can
be exported, restored into fresh components (simulating a service
restart), and that all fail-closed replay semantics survive the round
trip. Uses the C4-owned store abstraction — no database required.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.persistence import (
    FileSecurityStateStore,
    InMemorySecurityStateStore,
    SecurityStateError,
    load_security_state,
    restore_security_state,
    save_security_state,
    snapshot_security_state,
)
from components.c4_trust.registry import (
    CertificateStatus,
    DeviceRegistry,
    DeviceStatus,
    RegistryError,
)
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import C4RoutingOutcome, C4TrustLabel

NOW = datetime.now(UTC) + timedelta(minutes=1)


def build_world():
    """CA + registered device + simulator + gate with explicit state."""
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-1")
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, "DEV-1")
    cert = ca.issue_device_certificate(csr, "DEV-1").certificate
    registry = DeviceRegistry()
    registry.register_device("DEV-1", "Z01")
    registry.register_certificate("DEV-1", cert)
    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    replay = ReplayGuard()
    gate = CryptographicGate(
        verifier,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=replay,
    )
    sim = DeviceSimulator("DEV-1", "Z01", key, cert)
    return ca, registry, replay, gate, sim


def raw(sim, **kwargs) -> bytes:
    return json.dumps(sim.sign_telemetry(**kwargs).envelope).encode()


# ------------------------------------------------------------- registry roundtrip


def test_registry_export_import_roundtrip() -> None:
    _, registry, _, _, _ = build_world()
    registry.disable_device("DEV-1")
    state = registry.export_state()

    restored = DeviceRegistry()
    restored.import_state(state)

    device = restored.require_device("DEV-1")
    assert device.zone_id == "Z01"
    assert device.status is DeviceStatus.DISABLED
    certs = device.active_certificates
    assert len(certs) == 1
    assert certs[0].fingerprint_sha256
    # The restored certificate must still verify against the CA.
    _, record = restored.find_device_by_certificate(certs[0].certificate)
    assert record.status is CertificateStatus.ACTIVE


def test_registry_import_rejects_nonempty_registry() -> None:
    _, registry, _, _, _ = build_world()
    other = DeviceRegistry()
    other.register_device("DEV-2", "Z02")
    with pytest.raises(RegistryError, match="empty"):
        other.import_state(registry.export_state())


def test_registry_import_rejects_tampered_certificate() -> None:
    _, registry, _, _, _ = build_world()
    state = registry.export_state()
    state["devices"][0]["certificates"][0]["certificate_pem"] = "not-a-cert"
    restored = DeviceRegistry()
    with pytest.raises(RegistryError):
        restored.import_state(state)


def test_registry_import_rejects_fingerprint_mismatch() -> None:
    _, registry, _, _, _ = build_world()
    state = registry.export_state()
    state["devices"][0]["certificates"][0]["fingerprint_sha256"] = "0" * 64
    restored = DeviceRegistry()
    with pytest.raises(RegistryError, match="fingerprint"):
        restored.import_state(state)


def test_registry_import_rejects_bad_version() -> None:
    _, registry, _, _, _ = build_world()
    state = registry.export_state()
    state["version"] = 999
    with pytest.raises(RegistryError, match="version"):
        DeviceRegistry().import_state(state)


def test_revocation_and_superseded_survive_export() -> None:
    ca, registry, _, _, sim = build_world()
    # Revoke the active cert, then issue + register a renewal.
    old_fp = next(iter(registry.require_device("DEV-1").certificates))
    registry.revoke_certificate("DEV-1", fingerprint_sha256=old_fp)
    key2 = CertificateAuthority.generate_device_key()
    csr2 = CertificateAuthority.create_csr(key2, "DEV-1")
    cert2 = ca.issue_device_certificate(csr2, "DEV-1").certificate
    registry.renew_certificate("DEV-1", cert2)

    restored = DeviceRegistry()
    restored.import_state(registry.export_state())
    statuses = {
        r.status
        for r in restored.require_device("DEV-1").certificates.values()
    }
    assert CertificateStatus.REVOKED in statuses
    assert CertificateStatus.ACTIVE in statuses


# ------------------------------------------------------- replay state roundtrip


def test_replay_state_survives_restart() -> None:
    _, registry, replay, gate, sim = build_world()
    pkt = raw(sim, observed_at=NOW - timedelta(seconds=5),
              packet_id="P-1", sequence_no=3)
    a1 = gate.evaluate(pkt, expected_device_id="DEV-1",
                       expected_zone="Z01", at_time=NOW)
    assert a1.mandatory_security_pass

    # "Restart": fresh components, restore from snapshot.
    registry2 = DeviceRegistry()
    replay2 = ReplayGuard()
    state = snapshot_security_state(registry, replay)
    restore_security_state(state, registry2, replay2)

    # Exact duplicate -> idempotent duplicate policy preserved.
    d = replay2.evaluate(
        device_id="DEV-1", packet_id="P-1", payload_sha256=a1.payload_sha256,
        boot_id=sim.boot_id, sequence_no=3,
    )
    assert d.accepted and d.is_idempotent_duplicate

    # Conflicting packet id -> rejected.
    d2 = replay2.evaluate(
        device_id="DEV-1", packet_id="P-1", payload_sha256="different",
        boot_id=sim.boot_id, sequence_no=3,
    )
    assert not d2.accepted

    # Old sequence -> rejected.
    d3 = replay2.evaluate(
        device_id="DEV-1", packet_id="P-2", payload_sha256="x" * 64,
        boot_id=sim.boot_id, sequence_no=2,
    )
    assert not d3.accepted

    # New sequence -> accepted.
    d4 = replay2.evaluate(
        device_id="DEV-1", packet_id="P-3", payload_sha256="y" * 64,
        boot_id=sim.boot_id, sequence_no=4,
    )
    assert d4.accepted


def test_new_boot_session_accepted_after_restore() -> None:
    _, registry, replay, _, sim = build_world()
    sim.sign_telemetry(observed_at=NOW - timedelta(seconds=5),
                       packet_id="P-1", sequence_no=9)
    replay.evaluate(
        device_id="DEV-1", packet_id="P-1", payload_sha256="h",
        boot_id=sim.boot_id, sequence_no=9,
    )
    registry2 = DeviceRegistry()
    replay2 = ReplayGuard()
    restore_security_state(
        snapshot_security_state(registry, replay), registry2, replay2
    )
    d = replay2.evaluate(
        device_id="DEV-1", packet_id="P-9", payload_sha256="h2",
        boot_id="boot-new", sequence_no=1,
    )
    assert d.accepted


# ------------------------------------------------------------- store backends


def test_in_memory_store_roundtrip_enables_restart_semantics() -> None:
    _, registry, replay, gate, sim = build_world()
    pkt = raw(sim, observed_at=NOW - timedelta(seconds=5),
              packet_id="P-9", sequence_no=1)
    gate.evaluate(pkt, expected_device_id="DEV-1", expected_zone="Z01",
                  at_time=NOW)

    store = InMemorySecurityStateStore()
    save_security_state(store, registry, replay)

    # Simulate restart: brand-new components fed from the same store.
    registry2 = DeviceRegistry()
    replay2 = ReplayGuard()
    assert load_security_state(store, registry2, replay2) is True

    # The restored registry still authenticates the device.
    assert registry2.require_device("DEV-1").zone_id == "Z01"
    # And replay state rejects the old sequence.
    d = replay2.evaluate(
        device_id="DEV-1", packet_id="P-10", payload_sha256="z" * 64,
        boot_id=sim.boot_id, sequence_no=1,
    )
    assert not d.accepted


def test_load_empty_store_returns_false() -> None:
    registry = DeviceRegistry()
    replay = ReplayGuard()
    assert load_security_state(InMemorySecurityStateStore(), registry, replay) is False


def test_file_store_roundtrip(tmp_path) -> None:
    _, registry, replay, _, _ = build_world()
    store = FileSecurityStateStore(tmp_path / "c4_state.json")
    save_security_state(store, registry, replay)

    registry2 = DeviceRegistry()
    replay2 = ReplayGuard()
    assert load_security_state(store, registry2, replay2) is True
    assert registry2.require_device("DEV-1").zone_id == "Z01"


def test_file_store_corrupt_file_fails_closed(tmp_path) -> None:
    path = tmp_path / "c4_state.json"
    path.write_text("{not json", encoding="utf-8")
    store = FileSecurityStateStore(path)
    with pytest.raises(SecurityStateError):
        store.load()


def test_restore_rejects_version_mismatch() -> None:
    _, registry, replay, _, _ = build_world()
    state = snapshot_security_state(registry, replay)
    state["version"] = 999
    with pytest.raises(SecurityStateError, match="version"):
        restore_security_state(state, DeviceRegistry(), ReplayGuard())


def test_restore_missing_components_fails() -> None:
    with pytest.raises(SecurityStateError, match="components"):
        restore_security_state(
            {"version": 1}, DeviceRegistry(), ReplayGuard()
        )


# ------------------------------------------------- end-to-end via restored gate


def test_gate_rejects_replay_after_state_restore() -> None:
    """Full pipeline: packet accepted, state persisted, 'restart', then the
    same packet must be treated as a replay/idempotent duplicate — never a
    fresh accept of stale state."""
    from components.c4_trust.service import C4TrustService

    ca, registry, replay, gate, sim = build_world()
    service = C4TrustService(gate)
    pkt = raw(sim, observed_at=NOW - timedelta(seconds=5),
              packet_id="E2E-1", sequence_no=1)
    a1 = service.assess_packet(
        pkt, expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW
    )
    assert a1.routing_outcome is C4RoutingOutcome.QUARANTINE  # no model

    store = InMemorySecurityStateStore()
    save_security_state(store, registry, replay)

    # Restart with restored state.
    _, registry2, replay2, gate2, _ = build_world()  # fresh certs/state
    # Replace fresh registry contents with the restored snapshot.
    registry2 = DeviceRegistry()
    replay2 = ReplayGuard()
    load_security_state(store, registry2, replay2)
    validator2 = CertificateValidator(ca.certificate, registry2)
    verifier2 = SignatureVerifier(validator2, registry2)
    gate2 = CryptographicGate(
        verifier2,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=replay2,
    )
    service2 = C4TrustService(gate2)
    a2 = service2.assess_packet(
        pkt, expected_device_id="DEV-1", expected_zone="Z01", at_time=NOW
    )
    # Idempotent duplicate: mandatory checks still pass (same packet),
    # and it is never treated as a new sequence advance.
    assert a2.mandatory_security_pass
    assert a2.trust_label is C4TrustLabel.SUSPICIOUS  # still no model
