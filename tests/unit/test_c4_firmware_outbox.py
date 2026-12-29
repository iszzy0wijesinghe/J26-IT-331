"""Native bounded outbox and byte-identical signed retry integration tests."""

import hashlib
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.signature_verifier import SignatureVerifier

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
DEVICE = "Z01-C4-TEST-01"
ZONE = "Z01"


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _compiler():
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    return gcc


def _build(gcc, output, sources, libraries=()):
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
        *(() if libraries else ("-pedantic",)),
        "-I", str(C4 / "include"), *(str(C4 / src) for src in sources),
        *libraries, "-o", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


@pytest.fixture(scope="module")
def outbox_host(tmp_path_factory):
    return _build(
        _compiler(), tmp_path_factory.mktemp("c4_outbox") / "outbox_host.exe",
        ("src/c4_outbox.c", "tests/native_outbox_host.c"),
    )


@pytest.fixture(scope="module")
def signed_outbox_host(tmp_path_factory):
    gcc = _compiler()
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS and X.509 development headers are required")
        pytest.fail(probe.stderr)
    return _build(
        gcc, tmp_path_factory.mktemp("c4_signed_outbox") / "signed_outbox_host.exe",
        ("src/c4_encoder.c", "src/c4_p256_der.c", "src/c4_crypto.c",
         "src/c4_identity.c", "src/c4_signer.c", "src/c4_wire.c",
         "src/c4_signed_wire.c", "src/c4_session.c", "src/c4_session_wire.c",
         "src/c4_outbox.c", "src/c4_outbox_wire.c", "tests/native_outbox_signed_host.c"),
        ("-lmbedx509", "-lmbedcrypto"),
    )


@pytest.mark.parametrize("case", [
    "invalid_init", "reinit", "fifo_copy", "retry_copy", "timeout_backoff",
    "wrong_confirmation", "late_ack", "retry_limit_failure", "retry_limit_timeout",
    "expires_pending", "expires_inflight", "expires_retry", "evicts_oldest", "full_inflight",
    "invalid_no_evict", "short_tx", "ring_wrap", "clock_regression", "clock_max",
    "id_exhaustion", "permanent_failure", "empty_and_invalid", "max_payload", "one_attempt",
    "attempt_max",
])
def test_c4_native_outbox_state_machine(outbox_host, case):
    result = subprocess.run([str(outbox_host), case], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["PASS"]


@pytest.fixture
def issued():
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, DEVICE)
    cert = ca.issue_device_certificate(csr, DEVICE).certificate
    return ca, key, cert


def _run(exe, case, key, cert):
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    ms = int(datetime.now(UTC).timestamp() * 1000)
    # Temporary development key over stdin only, never printed or stored.
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    result = subprocess.run(
        [str(exe), case, der.hex(), pin, DEVICE, ZONE, str(ms)],
        input=scalar + "\n", capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines and lines[-1] == "PASS"
    return [bytes.fromhex(line) for line in lines[:-1]]


def _verifier(ca, cert):
    registry = DeviceRegistry()
    registry.register_device(DEVICE, ZONE)
    registry.register_certificate(DEVICE, cert)
    return SignatureVerifier(CertificateValidator(ca.certificate, registry), registry)


def _verify(verifier, wire):
    result = verifier.verify(wire, expected_device_id=DEVICE, expected_zone=ZONE)
    assert result.verified, result.reason_codes
    packet = parse_envelope(wire)
    assert result.payload_sha256 == hashlib.sha256(packet.canonical_bytes).hexdigest()
    assert packet.packet_id == f"c4-{packet.boot_id}-{packet.sequence_no:016x}"
    return packet, result.payload_sha256


def _replay(guard, verified):
    packet, digest = verified
    return guard.evaluate(
        device_id=packet.device_id, boot_id=packet.boot_id, sequence_no=packet.sequence_no,
        packet_id=packet.packet_id, payload_sha256=digest,
    )


def test_c4_native_signed_outbox_retry_is_byte_identical_and_idempotent(signed_outbox_host, issued):
    ca, key, cert = issued
    wires = _run(signed_outbox_host, "retry", key, cert)
    assert len(wires) == 3
    assert wires[0] == wires[1]  # includes exact JSON, DER signature and all signed fields
    verifier = _verifier(ca, cert)
    packets = [_verify(verifier, wire) for wire in wires]
    assert [packet.sequence_no for packet, _ in packets] == [1, 1, 2]
    assert packets[0][0].fields["measurements"][0]["value"] == 0.25
    assert packets[2][0].fields["measurements"][0]["value"] == 0.5
    guard = ReplayGuard()
    assert _replay(guard, packets[0]).accepted
    assert _replay(guard, packets[1]).is_idempotent_duplicate
    assert _replay(guard, packets[2]).accepted


@pytest.mark.parametrize("case,sequences,values", [
    ("full_inflight", [1, 2, 3], [0.25, 0.5, 0.75]),
    ("evict", [2, 3], [0.5, 0.75]),
    ("bad_sample", [1, 2, 4], [0.25, 0.5, 1.0]),
    ("clock_regression", [1], [0.25]),
    ("bad_clock", [1], [0.25]),
])
def test_c4_native_signed_outbox_preserves_queued_packets_and_sequence(signed_outbox_host, issued,
                                                                     case, sequences, values):
    ca, key, cert = issued
    wires = _run(signed_outbox_host, case, key, cert)
    verifier, guard = _verifier(ca, cert), ReplayGuard()
    packets = [_verify(verifier, wire) for wire in wires]
    assert [packet.sequence_no for packet, _ in packets] == sequences
    assert [packet.fields["measurements"][0]["value"] for packet, _ in packets] == values
    assert len({packet.boot_id for packet, _ in packets}) == 1
    for verified in packets:
        decision = _replay(guard, verified)
        assert decision.accepted and not decision.is_idempotent_duplicate
    if case == "bad_sample":
        assert "SEQUENCE_GAP" in decision.reason_codes


@pytest.mark.parametrize("case", ["small_slot", "expired"])
def test_c4_native_signed_outbox_never_sends_unusable_packet(signed_outbox_host, issued, case):
    _, key, cert = issued
    assert _run(signed_outbox_host, case, key, cert) == []
