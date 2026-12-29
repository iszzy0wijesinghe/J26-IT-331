"""Persistent-key native CSR interoperability with the GeoNex development CA."""

import hashlib
import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.x509.oid import NameOID

from components.c4_trust.certificate_authority import (
    CertificateAuthority,
    CsrVerificationError,
    UnauthorizedDeviceError,
)

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
DEVICE = "Z01-PIPE-A-01"


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def csr_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for firmware tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS development headers required")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_csr") / "csr_host.exe"
    sources = (
        "src/c4_persistent_key.c", "src/c4_csr.c", "src/c4_crypto.c",
        "src/c4_p256_der.c", "src/c4_identity.c", "tests/native_csr_host.c",
    )
    result = subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(C4 / "include"),
         *(str(C4 / src) for src in sources), "-lmbedx509", "-lmbedcrypto",
         "-o", str(exe)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return exe


@pytest.fixture
def host(csr_host, tmp_path):
    key_id = 0x10000000 | secrets.randbits(28)

    def run(mode, *args, override=None):
        result = subprocess.run(
            [str(csr_host), mode, str(key_id if override is None else override), *args],
            cwd=tmp_path, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, f"{mode}: {result.stdout}\n{result.stderr}"
        return result.stdout.splitlines()

    result = run("create")
    assert result[0] == "0", f"Persistent key creation failed: {result}"
    public = bytes.fromhex(result[1])
    try:
        yield run, public
    finally:
        assert run("cleanup") == ["0"]


def _csr(run, device=DEVICE):
    result = run("csr", device)
    assert result[0] == "0", result
    data = bytes.fromhex(result[1])
    assert 0 < len(data) <= 512
    return data, x509.load_der_x509_csr(data)


def _point(key):
    return key.public_bytes(serialization.Encoding.X962,
                            serialization.PublicFormat.UncompressedPoint)


@pytest.mark.parametrize("device", [DEVICE, "D", "A" * 64, "Z01.a_b-1~0"])
def test_c4_native_csr_profile_matches_python_ca(host, device):
    run, public = host
    _, csr = _csr(run, device)
    assert csr.is_signature_valid
    assert _point(csr.public_key()) == public
    assert csr.signature_hash_algorithm.name == "sha256"
    assert csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME)[0].value == device
    san = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName)
    assert not san.critical
    assert list(san.value) == [x509.UniformResourceIdentifier(f"geonex:device:{device}")]
    assert len(csr.extensions) == 1
    info = CertificateAuthority.verify_csr(csr)
    assert info.device_id == info.common_name == device


def test_c4_native_csr_authorized_issuance_and_binding(host, tmp_path):
    run, public = host
    _, csr = _csr(run)
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    issued = ca.issue_device_certificate(csr, DEVICE).certificate
    assert _point(issued.public_key()) == public
    cert_der = issued.public_bytes(serialization.Encoding.DER)
    path = tmp_path / "public_certificate.der"
    path.write_bytes(cert_der)
    pin = hashlib.sha256(cert_der).hexdigest()
    assert run("bind", DEVICE, str(path), pin) == ["0", public.hex(), f"sha256:{pin}"]
    assert int(run("bind", DEVICE, str(path), "00" * 32)[0]) != 0


def test_c4_native_csr_still_requires_ca_authorization(host):
    run, _ = host
    _, csr = _csr(run)
    ca = CertificateAuthority.generate()
    with pytest.raises(UnauthorizedDeviceError):
        ca.issue_device_certificate(csr, DEVICE)


def test_c4_native_csr_refuses_mismatched_issuance_identity(host):
    run, _ = host
    _, csr = _csr(run)
    ca = CertificateAuthority.generate()
    ca.authorize_device("OTHER")
    with pytest.raises(CsrVerificationError):
        ca.issue_device_certificate(csr, "OTHER")


def test_c4_native_csr_tampering_detected(host):
    run, _ = host
    original, _ = _csr(run)
    changed = original.replace(DEVICE.encode(), b"X" + DEVICE.encode()[1:], 1)
    assert changed != original
    with pytest.raises(CsrVerificationError):
        CertificateAuthority.verify_csr(x509.load_der_x509_csr(changed))


@pytest.mark.parametrize("device", ["", "X" * 65, "A B", "A,B", "A/B", "A%20B", "A\nB"])
def test_c4_native_csr_rejects_bad_identifier(host, device):
    run, _ = host
    result = run("csr", device)
    assert len(result) == 1 and int(result[0]) != 0


@pytest.mark.parametrize("mode", [
    "no_auth", "no_storage", "no_entropy", "small", "zero",
    "embedded_nul", "null_device", "null_output", "null_written",
])
def test_c4_native_csr_fails_closed(host, mode):
    run, _ = host
    result = run(mode, DEVICE)
    assert len(result) == 1 and int(result[0]) != 0


def test_c4_native_csr_missing_key_does_not_create_identity(host):
    run, _ = host
    missing_id = 0x20000000 | secrets.randbits(28)
    result = run("csr", DEVICE, override=missing_id)
    assert len(result) == 1 and int(result[0]) != 0
    # Explicit creation still works: the failed CSR did not create a key.
    created = run("create", override=missing_id)
    assert created[0] == "0"
    assert run("cleanup", override=missing_id) == ["0"]
