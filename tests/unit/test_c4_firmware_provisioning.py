"""Native enrollment, certificate completion and boot recovery workflow."""
import hashlib
import json
import os
import secrets
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import SignatureVerifier

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
DEVICE = "Z01-PROVISION-01"
ZONE = "Z01"
OK, INVALID, UNAUTHORIZED, NOT_READY, PRESENT, STORE, KEY = range(7)
NOT_PROVISIONED, CERT = 8, 9


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def provisioning_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC required for native provisioning tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("PSA and X.509 development headers required")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_provisioning") / "provisioning_host.exe"
    sources = sorted((C4 / "src").glob("*.c"))
    result = subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(C4 / "include"),
         *(str(src) for src in sources), str(C4 / "tests/native_provisioning_host.c"),
         "-lmbedx509", "-lmbedcrypto", "-o", str(exe)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return exe


@pytest.fixture
def bench(provisioning_host, tmp_path):
    key_id = 0x10000000 | secrets.randbits(28)
    stored = tmp_path / "stored.der"
    key_created = False

    def raw(mode, *args):
        result = subprocess.run(
            [str(provisioning_host), mode, str(key_id), *args],
            cwd=tmp_path, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, f"{mode}: {result.stdout}\n{result.stderr}"
        return result.stdout.splitlines()

    def run(mode="normal", *, item="csr", pin="00" * 32, device=DEVICE, zone=ZONE):
        nonlocal key_created
        lines = raw(mode, str(stored), pin, str(item), device, zone,
                    str(int(datetime.now(UTC).timestamp() * 1000)))
        status = tuple(map(int, lines[0].split()))
        if item == "csr" and status[0] == OK:
            key_created = True
        return status, lines[1:]

    try:
        yield run, stored
    finally:
        cleanup = raw("cleanup")
        if key_created:
            assert cleanup == ["0"]


def _enroll(run, path):
    status, lines = run()
    assert status == (OK, 1, 0)
    csr = x509.load_der_x509_csr(bytes.fromhex(lines[0]))
    assert csr.is_signature_valid
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    certificate = ca.issue_device_certificate(csr, DEVICE).certificate
    der = certificate.public_bytes(serialization.Encoding.DER)
    issued = path / "issued.der"
    issued.write_bytes(der)
    return ca, certificate, issued, hashlib.sha256(der).hexdigest()


def test_c4_provision_full_enrollment_and_boot_restore(bench, tmp_path):
    run, stored = bench
    assert run(item="-")[0] == (NOT_PROVISIONED, 1, 0)
    ca, certificate, issued, pin = _enroll(run, tmp_path)
    assert run()[0] == (KEY, 1, 0)  # no duplicate key creation
    status, lines = run("resume")
    assert status == (OK, 1, 0)
    resumed = x509.load_der_x509_csr(bytes.fromhex(lines[0]))
    assert resumed.is_signature_valid
    assert resumed.public_key().public_numbers() == certificate.public_key().public_numbers()

    status, first = run(item=issued, pin=pin)
    assert status == (OK, 2, 1)
    assert stored.read_bytes() == issued.read_bytes()
    assert run()[0] == (PRESENT, 1, 0)
    assert run("resume")[0] == (PRESENT, 1, 0)
    status, second = run(item="-", pin=pin)
    assert status == (OK, 1, 0)
    assert first[0] != second[0]  # separate CSPRNG boot session
    registry = DeviceRegistry()
    registry.register_device(DEVICE, ZONE)
    registry.register_certificate(DEVICE, certificate)
    verifier = SignatureVerifier(CertificateValidator(ca.certificate, registry), registry)
    for boot, fingerprint, *packets in (first, second):
        assert fingerprint == "sha256:" + pin
        assert len(packets) == 2
        for seq, packet in enumerate(packets, start=1):
            encoded = packet.encode("utf-8")
            fields = json.loads(encoded)["signed_fields"]
            assert fields["boot_id"] == boot
            assert fields["sequence_no"] == seq
            result = verifier.verify(encoded, expected_device_id=DEVICE, expected_zone=ZONE)
            assert result.verified, result.reason_codes
            tampered = encoded.replace(b'"value":0.25', b'"value":9.25')
            assert tampered != encoded
            assert not verifier.verify(
                tampered, expected_device_id=DEVICE, expected_zone=ZONE,
            ).verified


@pytest.mark.parametrize("mode,device,zone,expected", [
    ("no_auth", DEVICE, ZONE, UNAUTHORIZED),
    ("no_entropy", DEVICE, ZONE, NOT_READY),
    ("not_ready", DEVICE, ZONE, NOT_READY),
    ("small_csr", DEVICE, ZONE, INVALID),
    ("normal", "bad device", ZONE, INVALID),
    ("normal", DEVICE, "bad zone", INVALID),
    ("normal", "", ZONE, INVALID),
    ("normal", DEVICE, "", INVALID),
])
def test_c4_provision_request_preflight_no_side_effects(bench, mode, device, zone, expected):
    run, stored = bench
    assert run(mode, device=device, zone=zone) == ((expected, 0, 0), [])
    assert run("resume")[0] == (KEY, 1, 0)
    assert not stored.exists()


def test_c4_provision_resume_does_not_create_a_missing_key(bench):
    run, stored = bench
    assert run("resume") == ((KEY, 1, 0), [])
    assert run("resume") == ((KEY, 1, 0), [])
    assert not stored.exists()


def test_c4_provision_request_refuses_storage_error(bench):
    run, stored = bench
    assert run("read_error") == ((STORE, 1, 0), [])
    assert run("resume")[0] == (KEY, 1, 0)
    assert not stored.exists()


@pytest.mark.parametrize("record,expected", [
    (b"", PRESENT), (b"corrupt", PRESENT), (bytes(4097), STORE),
])
def test_c4_provision_request_refuses_existing_record(bench, record, expected):
    run, stored = bench
    stored.write_bytes(record)
    assert run() == ((expected, 1, 0), [])
    assert run("resume") == ((expected, 1, 0), [])
    assert stored.read_bytes() == record


@pytest.mark.parametrize("mode,expected", [
    ("no_auth", UNAUTHORIZED), ("no_entropy", NOT_READY), ("not_ready", NOT_READY),
    ("read_error", STORE), ("write_error", STORE), ("race", CERT),
    ("readback_bad", STORE), ("commit_error", STORE),
])
def test_c4_provision_completion_failures_do_not_activate(bench, tmp_path, mode, expected):
    run, stored = bench
    _, _, issued, pin = _enroll(run, tmp_path)
    status, lines = run(mode, item=issued, pin=pin)
    assert status[0] == expected and lines == []
    if mode in {"no_auth", "no_entropy", "not_ready"}:
        assert status[1:] == (0, 0)
        assert not stored.exists()
    if mode in {"readback_bad", "commit_error"}:
        # The backend may have committed before reporting failure.
        assert stored.read_bytes() == issued.read_bytes()
        assert run(item="-", pin=pin)[0] == (OK, 1, 0)
    else:
        assert not stored.exists()


def test_c4_provision_wrong_pin_no_write(bench, tmp_path):
    run, stored = bench
    _, _, issued, _ = _enroll(run, tmp_path)
    assert run(item=issued)[0] == (CERT, 0, 0)
    assert not stored.exists()


def test_c4_provision_restore_never_repairs_invalid_certificate(bench, tmp_path):
    run, stored = bench
    _, _, issued, pin = _enroll(run, tmp_path)
    assert run(item=issued, pin=pin)[0] == (OK, 2, 1)
    stored.write_bytes(b"corrupt")
    assert run(item="-", pin=pin) == ((CERT, 1, 0), [])
    assert stored.read_bytes() == b"corrupt"


def test_c4_provision_restore_requires_existing_key(bench, tmp_path):
    run, stored = bench
    # No device key in this test's reserved PSA slot. Public bytes are not identity.
    stored.write_bytes(b"not a certificate")
    assert run(item="-")[0] == (KEY, 1, 0)
    assert stored.read_bytes() == b"not a certificate"
