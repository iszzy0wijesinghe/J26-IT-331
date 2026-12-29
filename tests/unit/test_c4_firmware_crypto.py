"""C4 host cryptography interop; software evidence, not ESP32 validation."""

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
VECTORS = ROOT / "tests/fixtures/c4"
NAMES = ("packet_vectors.json", "packet_vectors_edge.json")


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _build(tmp_path_factory, *, der_only):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    out = tmp_path_factory.mktemp("c4_crypto") / "crypto_host.exe"
    if not der_only:
        # A missing development package is optional in general CI. Actual
        # compile/link errors are not skips. Required mode fails on either.
        probe = subprocess.run(
            [gcc, "-E", "-x", "c", "-"],
            input="#include <psa/crypto.h>\n",
            capture_output=True, text=True, check=False,
        )
        if probe.returncode:
            if "psa/crypto.h" in probe.stderr and "No such file" in probe.stderr:
                _unavailable("Mbed TLS development headers are required")
            pytest.fail(probe.stderr)
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror",
        "-I", str(C4 / "include"),
        str(C4 / "src/c4_p256_der.c"),
        str(C4 / "tests/native_crypto_host.c"),
    ]
    if der_only:
        cmd.append("-DC4_DER_ONLY=1")
    else:
        cmd += [str(C4 / "src/c4_crypto.c"), "-lmbedcrypto"]
    result = subprocess.run(
        [*cmd, "-o", str(out)], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return out


@pytest.fixture(scope="module")
def der_host(tmp_path_factory):
    return _build(tmp_path_factory, der_only=True)


@pytest.fixture(scope="module")
def crypto_host(tmp_path_factory):
    return _build(tmp_path_factory, der_only=False)


def _run(exe, mode, data):
    result = subprocess.run(
        [str(exe), mode, data.hex()], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    status, *values = result.stdout.splitlines()
    return int(status), [bytes.fromhex(value) for value in values]


def _vector(name):
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "r,s",
    [
        (1, 1),
        (127, 128),
        (128, 127),
        (256, 65535),
        (2**255, 2**255 + 1),
        (2**255 - 1, 2**248),
        (2**248, 2**255 - 1),
    ],
)
def test_c4_native_der_matches_python(der_host, r, s):
    raw = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    result, values = _run(der_host, "der", raw)
    assert result == 0
    assert values == [utils.encode_dss_signature(r, s)]


@pytest.mark.parametrize(
    "mode,raw",
    [
        ("der", bytes(64)),
        ("der", bytes(32) + b"\x01" * 32),
        ("der", b"\x01" * 32 + bytes(32)),
        ("der", b"\x01" * 63),
        ("der", b"\x01" * 65),
        ("der_small", b"\x80" * 64),
    ],
)
def test_c4_native_der_rejects_invalid_input(der_host, mode, raw):
    assert _run(der_host, mode, raw) == (1, [])


@pytest.mark.parametrize("data", [b"", b"abc", b"\x00\xff" * 32])
def test_c4_native_sha256_matches_python(crypto_host, data):
    assert _run(crypto_host, "hash", data) == (0, [hashlib.sha256(data).digest()])


def test_c4_native_sha256_rejects_null_with_length(crypto_host):
    status, values = _run(crypto_host, "hash_null", b"x")
    assert status != 0
    assert values == []


def test_c4_native_sha256_accepts_null_empty(crypto_host):
    assert _run(crypto_host, "hash_null", b"") == (0, [hashlib.sha256(b"").digest()])


@pytest.mark.parametrize("name", NAMES)
def test_c4_native_crypto_hash_matches_fixture(crypto_host, name):
    v = _vector(name)
    canonical = bytes.fromhex(v["canonical_hex"])
    assert _run(crypto_host, "hash", canonical) == (
        0, [bytes.fromhex(v["payload_sha256"])],
    )


@pytest.mark.parametrize("name", NAMES)
def test_c4_native_signature_verifies_in_python(crypto_host, name):
    v = _vector(name)
    canonical = bytes.fromhex(v["canonical_hex"])
    status, values = _run(crypto_host, "sign", canonical)
    assert status == 0
    digest, der, public = values
    assert digest.hex() == v["payload_sha256"]
    key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    # Same verification method used by the production Python verifier.
    # Passing canonical bytes (rather than digest) detects double hashing.
    key.verify(der, canonical, ec.ECDSA(hashes.SHA256()))
    key.verify(der, digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
    with pytest.raises(InvalidSignature):
        key.verify(der, canonical[:-1] + bytes([canonical[-1] ^ 1]), ec.ECDSA(hashes.SHA256()))
    with pytest.raises(InvalidSignature):
        key.verify(der, digest, ec.ECDSA(hashes.SHA256()))
    other = ec.generate_private_key(ec.SECP256R1()).public_key()
    with pytest.raises(InvalidSignature):
        other.verify(der, canonical, ec.ECDSA(hashes.SHA256()))


@pytest.mark.parametrize("mode", ["no_sign", "destroyed_key", "public_only"])
def test_c4_native_signature_rejects_unusable_key(crypto_host, mode):
    data = bytes.fromhex(_vector(NAMES[0])["canonical_hex"])
    status, values = _run(crypto_host, mode, data)
    assert status != 0
    assert values == []


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"GNXPKT",
        b"BADPKT1",
        b"GNXPKT1" + bytes(8186),
    ],
    ids=[
        "empty-payload",
        "truncated-magic",
        "invalid-magic",
        "oversized-8193-byte-payload",
    ],
)
def test_c4_native_signature_rejects_invalid_canonical(crypto_host, data):
    status, values = _run(crypto_host, "sign", data)
    assert status != 0
    assert values == []
