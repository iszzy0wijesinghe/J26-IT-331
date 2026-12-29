"""PSA persistent key lifecycle on a native host, not ESP32 storage evidence."""

import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def persistent_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for the native firmware tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS development headers are required")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_persistent") / "persistent_host.exe"
    result = subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(C4 / "include"),
         str(C4 / "src/c4_persistent_key.c"),
         str(C4 / "tests/native_persistent_key_host.c"),
         "-lmbedcrypto", "-o", str(exe)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return exe


def _run(exe, directory, mode, key_id):
    result = subprocess.run(
        [str(exe), mode, str(key_id)], cwd=directory,
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, f"{mode}: {result.stdout}\n{result.stderr}"
    return result.stdout.splitlines()


@pytest.fixture
def store(persistent_host, tmp_path):
    # Never use an operational key ID. Each test runs in its own temp directory.
    # The native Mbed TLS file-backed ITS stores files relative to cwd by default.
    # A random ID also avoids accidental collisions with another host test.
    key_id = 0x10000000 | secrets.randbits(28)

    def run(mode, override=None):
        return _run(persistent_host, tmp_path, mode,
                    key_id if override is None else override)

    # Prove nothing was loaded before starting. No recovery by deletion.
    assert int(run("open")[0]) != 0
    yield run


def _create(run, mode="create"):
    output = run(mode)
    assert output[0] == "0", f"Persistent PSA creation failed: {output}"
    if mode != "create":
        return None
    point = bytes.fromhex(output[1])
    assert len(point) == 65 and point[0] == 4
    return point


def test_c4_persistent_key_survives_independent_processes(store):
    point = _create(store)
    assert store("open") == ["0", point.hex()]
    assert store("open") == ["0", point.hex()]
    assert store("cleanup") == ["0"]
    assert int(store("open")[0]) != 0


def test_c4_persistent_key_duplicate_refused_without_replacement(store):
    point = _create(store)
    try:
        assert store("duplicate") == ["DUPLICATE_REFUSED"]
        assert store("open") == ["0", point.hex()]
    finally:
        assert store("cleanup") == ["0"]


@pytest.mark.parametrize("mode", ["no_auth", "no_entropy", "no_storage_create",
                                  "no_storage_open", "null"])
def test_c4_persistent_key_requires_explicit_provisioning(store, mode):
    output = store(mode)
    if mode == "null":
        assert output == ["NULL_REFUSED"]
    else:
        assert len(output) == 1 and int(output[0]) != 0
    assert int(store("open")[0]) != 0


@pytest.mark.parametrize("id_value", [0, 0x40000000, 0xFFFFFFFF])
@pytest.mark.parametrize("mode", ["create", "open"])
def test_c4_persistent_key_rejects_invalid_id(store, mode, id_value):
    result = store(mode, id_value)
    assert len(result) == 1 and int(result[0]) != 0


@pytest.mark.parametrize("mode", ["seed_exportable", "seed_no_sign"])
def test_c4_persistent_key_rejects_wrong_policy(store, mode):
    _create(store, mode)
    try:
        assert int(store("open")[0]) != 0
        assert store("duplicate") == ["DUPLICATE_REFUSED"]
    finally:
        assert store("cleanup") == ["0"]


def test_c4_persistent_key_rejects_private_export(store):
    point = _create(store)
    try:
        assert store("policy") == ["0", point.hex(), "PRIVATE_EXPORT_REFUSED"]
    finally:
        assert store("cleanup") == ["0"]


def test_c4_persistent_key_reopened_signature_verifies_in_python(store):
    point = _create(store)
    try:
        status, public, signature = store("sign")
        assert status == "0" and bytes.fromhex(public) == point
        raw = bytes.fromhex(signature)
        assert len(raw) == 64
        der = utils.encode_dss_signature(
            int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"),
        )
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), point).verify(
            der, b"GeoNex C4 persistent identity host test", ec.ECDSA(hashes.SHA256()),
        )
    finally:
        assert store("cleanup") == ["0"]
