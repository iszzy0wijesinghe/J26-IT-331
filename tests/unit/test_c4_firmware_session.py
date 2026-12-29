"""Firmware boot identity, sequence allocation and signed replay integration."""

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
BOOT = bytes(range(1, 17)).hex()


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
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror",
        *(() if libraries else ("-pedantic",)),
        "-I", str(C4 / "include"), *(str(C4 / src) for src in sources),
        *libraries, "-o", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


@pytest.fixture(scope="module")
def session_host(tmp_path_factory):
    return _build(
        _compiler(), tmp_path_factory.mktemp("c4_session") / "session_host.exe",
        ("src/c4_session.c", "tests/native_session_host.c"),
    )


@pytest.fixture(scope="module")
def signed_session_host(tmp_path_factory):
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
        gcc, tmp_path_factory.mktemp("c4_signed_session") / "signed_session_host.exe",
        ("src/c4_encoder.c", "src/c4_p256_der.c", "src/c4_crypto.c",
         "src/c4_identity.c", "src/c4_signer.c", "src/c4_wire.c",
         "src/c4_signed_wire.c", "src/c4_session.c", "src/c4_session_wire.c",
         "tests/native_session_signed_host.c"),
        ("-lmbedx509", "-lmbedcrypto"),
    )


def _run(exe, mode):
    result = subprocess.run([str(exe), mode], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _ticket(seq, boot=BOOT):
    return ["0", f"{boot} c4-{boot}-{seq:016x} {seq}"]


@pytest.mark.parametrize("mode", ["normal", "max_device", "null_ticket"])
def test_c4_native_session_allocates_monotonic_unique_tickets(session_host, mode):
    expected = ["0 1"]
    if mode == "null_ticket":
        expected.append("1")
    for seq in (1, 2, 3):
        expected.extend(_ticket(seq))
    assert _run(session_host, mode) == expected


@pytest.mark.parametrize("mode", [
    "empty_device", "empty_zone", "bad_device", "oversize_device", "null_rng",
])
def test_c4_native_session_invalid_start_does_not_consume_entropy(session_host, mode):
    assert _run(session_host, mode) == ["1 0", "0 0", "4"]


@pytest.mark.parametrize("mode", ["rng_failed", "rng_zero"])
def test_c4_native_session_rng_failure_fails_closed(session_host, mode):
    assert _run(session_host, mode) == ["3 1", "0 0", "4", "0", *_ticket(1)]


@pytest.mark.parametrize("mode,expected", [
    ("unstarted", ["4"]), ("invalid_counter", ["0 1", "1"]),
    ("invalid_boot", ["0 1", "1"]),
])
def test_c4_native_session_rejects_invalid_state(session_host, mode, expected):
    assert _run(session_host, mode) == expected


def test_c4_native_session_cannot_restart_live_session(session_host):
    assert _run(session_host, "reinit") == ["0 1", *_ticket(1), "2 1", *_ticket(2)]


def test_c4_native_session_stops_without_uint64_wraparound(session_host):
    assert _run(session_host, "exhaustion") == [
        "0 1", *_ticket(2**64 - 2), *_ticket(2**64 - 1), "5", "2", "5",
    ]


def test_c4_native_session_independent_boots_have_distinct_ids(session_host):
    reboot = bytes(range(99, 115)).hex()
    assert _run(session_host, "new_boot") == ["0 1", *_ticket(1), "0 2", *_ticket(1, reboot)]


def test_c4_native_session_checks_device_and_zone(session_host):
    assert _run(session_host, "match") == ["0 1", "1 0 0 0"]


@pytest.fixture
def issued():
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, DEVICE)
    cert = ca.issue_device_certificate(csr, DEVICE).certificate
    return ca, key, cert


def _signed_run(exe, mode, key, cert):
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    ms = int(datetime.now(UTC).timestamp() * 1000)
    # Disposable test-only key goes over stdin; never log or commit the scalar.
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    result = subprocess.run(
        [str(exe), mode, der.hex(), pin, DEVICE, ZONE, str(ms)],
        input=scalar + "\n", capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:2] == ["0", "sha256:" + pin]
    return lines[2:]


def _verifier(ca, cert):
    registry = DeviceRegistry()
    registry.register_device(DEVICE, ZONE)
    registry.register_certificate(DEVICE, cert)
    return SignatureVerifier(CertificateValidator(ca.certificate, registry), registry)


def _verified_packet(verifier, hex_wire):
    wire = bytes.fromhex(hex_wire)
    result = verifier.verify(wire, expected_device_id=DEVICE, expected_zone=ZONE)
    assert result.verified, result.reason_codes
    packet = parse_envelope(wire)
    assert len(packet.boot_id) == 32 and int(packet.boot_id, 16) != 0
    assert packet.packet_id == f"c4-{packet.boot_id}-{packet.sequence_no:016x}"
    return packet, result.payload_sha256


def _replay(guard, verified):
    packet, digest = verified
    return guard.evaluate(device_id=packet.device_id, boot_id=packet.boot_id,
                          sequence_no=packet.sequence_no, packet_id=packet.packet_id,
                          payload_sha256=digest)


def test_c4_native_signed_sessions_verify_and_replay(signed_session_host, issued):
    ca, key, cert = issued
    lines = _signed_run(signed_session_host, "pair", key, cert)
    assert len(lines) == 8
    assert lines[0:2] == ["0", "0 2"]
    assert lines[3] == "0 3"
    assert lines[5:7] == ["0", "0 2"]
    verifier = _verifier(ca, cert)
    first, second, reboot = [_verified_packet(verifier, lines[i]) for i in (2, 4, 7)]
    assert [first[0].sequence_no, second[0].sequence_no, reboot[0].sequence_no] == [1, 2, 1]
    assert first[0].boot_id == second[0].boot_id != reboot[0].boot_id
    assert len({first[0].packet_id, second[0].packet_id, reboot[0].packet_id}) == 3
    guard = ReplayGuard()
    assert _replay(guard, first).accepted
    assert _replay(guard, first).is_idempotent_duplicate
    assert _replay(guard, second).accepted
    reset = _replay(guard, reboot)
    assert reset.accepted and "SESSION_RESET" in reset.reason_codes


@pytest.mark.parametrize("mode,start,expected", [
    ("wrong_device", "0", "6 1"), ("wrong_zone", "0", "6 1"),
    ("clock", "0", "8 1"), ("invalid_time", "0", "8 1"),
    ("small_scratch", "0", "7 2"), ("destroyed", "0", "7 2"),
    ("not_started", "SKIP", "4 0"),
])
def test_c4_native_signed_session_rejects_invalid_send(signed_session_host, issued,
                                                       mode, start, expected):
    _, key, cert = issued
    assert _signed_run(signed_session_host, mode, key, cert) == [start, expected]


@pytest.mark.parametrize("mode", ["unbound_start", "destroyed_start"])
def test_c4_native_secure_session_requires_live_bound_identity(signed_session_host, issued, mode):
    _, key, cert = issued
    assert _signed_run(signed_session_host, mode, key, cert) == ["6"]


@pytest.mark.parametrize("mode", ["small_output", "bad_sample"])
def test_c4_native_failed_send_never_reuses_allocated_sequence(signed_session_host, issued, mode):
    ca, key, cert = issued
    lines = _signed_run(signed_session_host, mode, key, cert)
    assert len(lines) == 4
    assert lines[:3] == ["0", "7 2", "0 3"]
    packet, _ = _verified_packet(_verifier(ca, cert), lines[3])
    assert packet.sequence_no == 2
