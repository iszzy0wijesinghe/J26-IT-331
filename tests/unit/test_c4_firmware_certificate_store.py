"""Persistent public certificate storage and identity reload on a native host."""

import hashlib
import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from components.c4_trust.certificate_authority import CertificateAuthority

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
DEVICE = "Z01-STORE-01"

OK, INVALID, MISSING, STORAGE, OVERSIZED, KEY, BIND, CONFLICT, UNAUTHORIZED, READBACK = range(10)


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def cert_store_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC required for native certificate store tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"], input="#include <psa/crypto.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS development headers required")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_cert_store") / "cert_store_host.exe"
    sources = (
        "src/c4_persistent_key.c", "src/c4_csr.c", "src/c4_crypto.c",
        "src/c4_p256_der.c", "src/c4_identity.c", "src/c4_certificate_store.c",
        "tests/native_certificate_store_host.c",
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
def enrolled(cert_store_host, tmp_path):
    key_id = 0x10000000 | secrets.randbits(28)
    storage = tmp_path / "stored.der"

    def raw(mode, *args, override=None):
        result = subprocess.run(
            [str(cert_store_host), mode, str(key_id if override is None else override), *args],
            cwd=tmp_path, capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, f"{mode}: {result.stdout}\n{result.stderr}"
        return result.stdout.splitlines()

    result = raw("create")
    assert result[0] == "0", result
    try:
        csr = x509.load_der_x509_csr(bytes.fromhex(result[1]))
        point = result[2]
        ca = CertificateAuthority.generate()
        ca.authorize_device(DEVICE)
        certificate = ca.issue_device_certificate(csr, DEVICE).certificate
        der = certificate.public_bytes(serialization.Encoding.DER)
        source = tmp_path / "issued.der"
        source.write_bytes(der)
        pin = hashlib.sha256(der).hexdigest()

        def run(mode="normal", *, install=False, expected_pin=pin, device=DEVICE,
                override=None, candidate=source):
            result = raw(
                mode, str(storage), expected_pin, str(candidate) if install else "-", device,
                override=override,
            )
            status, reads, writes = map(int, result[0].split())
            return (status, reads, writes), result[1:]

        yield run, storage, der, pin, point, ca, csr
    finally:
        assert raw("cleanup") == ["0"]


def test_c4_certificate_restore_after_process_restart(enrolled):
    run, stored, der, pin, point, *_ = enrolled
    assert run()[0] == (MISSING, 1, 0)
    assert run(install=True) == ((OK, 2, 1), [point, f"sha256:{pin}"])
    assert stored.read_bytes() == der
    assert run() == ((OK, 1, 0), [point, f"sha256:{pin}"])
    assert run() == ((OK, 1, 0), [point, f"sha256:{pin}"])


def test_c4_certificate_install_idempotent(enrolled):
    run, stored, der, pin, point, *_ = enrolled
    assert run(install=True)[0] == (OK, 2, 1)
    assert run(install=True) == ((OK, 1, 0), [point, f"sha256:{pin}"])
    assert stored.read_bytes() == der


def test_c4_certificate_new_valid_certificate_does_not_replace_old(enrolled, tmp_path):
    run, stored, der, _, _, ca, csr = enrolled
    assert run(install=True)[0] == (OK, 2, 1)
    replacement = ca.issue_device_certificate(csr, DEVICE).certificate
    raw = replacement.public_bytes(serialization.Encoding.DER)
    assert raw != der
    candidate = tmp_path / "renewed.der"
    candidate.write_bytes(raw)
    assert run(install=True, candidate=candidate,
               expected_pin=hashlib.sha256(raw).hexdigest())[0] == (CONFLICT, 1, 0)
    assert stored.read_bytes() == der


@pytest.mark.parametrize("mode,expected", [
    ("no_auth", UNAUTHORIZED),
    ("not_ready", STORAGE),
    ("small_scratch", INVALID),
])
def test_c4_certificate_install_prerequisite_refusals(enrolled, mode, expected):
    run, stored, *_ = enrolled
    assert run(mode, install=True)[0] == (expected, 0, 0)
    assert not stored.exists()


@pytest.mark.parametrize("mode,expected", [
    ("read_error", STORAGE),
    ("write_error", STORAGE),
    ("race", CONFLICT),
    ("readback_bad", READBACK),
    ("commit_error", STORAGE),
])
def test_c4_certificate_storage_failures_clear_identity(enrolled, mode, expected):
    run, stored, der, *_ = enrolled
    status, values = run(mode, install=True)
    assert status[0] == expected and values == []
    if mode == "read_error":
        assert status[2] == 0 and not stored.exists()
    elif mode in ("write_error", "race"):
        assert status[2] == 1 and not stored.exists()
    else:
        assert status[2] == 1 and stored.read_bytes() == der
        # Uncertain commit/readback never activates identity in that call;
        # independent later recovery must reverify the committed bytes.
        assert run()[0] == (OK, 1, 0)


@pytest.mark.parametrize("change,expected", [
    ("empty", BIND), ("truncated", BIND), ("tampered", BIND), ("oversized", OVERSIZED),
])
def test_c4_certificate_corruption_rejected_without_rewrite(enrolled, change, expected):
    run, stored, der, *_ = enrolled
    assert run(install=True)[0] == (OK, 2, 1)
    damaged = {
        "empty": b"", "truncated": der[:-1],
        "tampered": der[:-1] + bytes([der[-1] ^ 1]), "oversized": b"x" * 4097,
    }[change]
    stored.write_bytes(damaged)
    assert run()[0] == (expected, 1, 0)
    assert stored.read_bytes() == damaged


@pytest.mark.parametrize("phase", ["install", "restore"])
@pytest.mark.parametrize("mismatch", ["pin", "device", "key"])
def test_c4_certificate_wrong_binding_rejected(enrolled, phase, mismatch):
    run, stored, der, *_ = enrolled
    if phase == "restore":
        assert run(install=True)[0] == (OK, 2, 1)
    kwargs = {
        "pin": {"expected_pin": "00" * 32},
        "device": {"device": "OTHER"},
        "key": {"override": 0x20000000 | secrets.randbits(28)},
    }[mismatch]
    status, vals = run(install=phase == "install", **kwargs)
    assert status[0] == (KEY if mismatch == "key" else BIND)
    assert status[2] == 0 and vals == []
    if phase == "restore":
        assert stored.read_bytes() == der
    else:
        assert not stored.exists()


@pytest.fixture(scope="module")
def nvs_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC required for NVS adapter tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"], input="#include <psa/crypto.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS development headers required")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_nvs") / "nvs_host.exe"
    result = subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
         "-I", str(C4 / "tests/stubs"), "-I", str(C4 / "include"),
         str(C4 / "port/esp_idf/c4_esp_idf_certificate_store.c"),
         str(C4 / "tests/native_nvs_certificate_host.c"), "-o", str(exe)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return exe


@pytest.mark.parametrize("mode", [
    "init_null", "read_ok", "read_missing", "read_length", "read_io", "read_bad_size",
    "read_invalid", "write_existing", "write_query_error", "write_set_error",
    "write_commit_error", "write_large", "write_ok",
])
def test_c4_esp_idf_nvs_certificate_adapter_contract(nvs_host, mode):
    result = subprocess.run([str(nvs_host), mode], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["PASS"]
