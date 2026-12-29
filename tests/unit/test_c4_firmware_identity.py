"""Host identity binding and native-C to Python gateway integration tests."""

import base64
import hashlib
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_envelope import build_envelope, encode_signed_fields
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import SignatureVerifier

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
DEVICE = "Z01-C4-TEST-01"
ZONE = "Z01"


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def identity_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS and X.509 development headers are required")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_identity") / "identity_host.exe"
    sources = (
        "src/c4_encoder.c", "src/c4_p256_der.c", "src/c4_crypto.c",
        "src/c4_identity.c", "src/c4_signer.c", "tests/native_identity_host.c",
    )
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(C4 / "include"),
        *(str(C4 / source) for source in sources),
        "-lmbedx509", "-lmbedcrypto", "-o", str(exe),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return exe


@pytest.fixture
def issued():
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, DEVICE)
    cert = ca.issue_device_certificate(csr, DEVICE).certificate
    return ca, key, cert


def _der(cert):
    return cert.public_bytes(serialization.Encoding.DER)


def _run(exe, mode, key, der, pin, *, device=DEVICE, zone=ZONE, observed_ms=None):
    ms = observed_ms if observed_ms is not None else int(datetime.now(UTC).timestamp() * 1000)
    # Test-only private scalar: no files, command-line secret or logged output.
    secret = key.private_numbers().private_value.to_bytes(32, "big").hex()
    result = subprocess.run(
        [str(exe), mode, der.hex(), pin.hex(), device, zone, str(ms)],
        input=secret + "\n", capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def _certificate_with_san(key, uris):
    # Local negative-test certificate only: deliberately not the GeoNex CA.
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, DEVICE)])
    builder = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
    )
    if uris is not None:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.UniformResourceIdentifier(u) for u in uris]),
            critical=False,
        )
    return _der(builder.sign(key, hashes.SHA256()))


def test_c4_native_identity_binds_issued_certificate(identity_host, issued):
    _, key, cert = issued
    der = _der(cert)
    pin = hashlib.sha256(der).digest()
    assert _run(identity_host, "bind", key, der, pin) == ["0", "sha256:" + pin.hex()]


@pytest.mark.parametrize(
    "case,expected", [
        ("pin_mismatch", 2),
        ("wrong_key", 5),
        ("wrong_device", 4),
        ("missing_san", 4),
        ("ambiguous_san", 4),
        ("malformed_der", 3),
        ("trailing_bytes", 3),
        ("oversized_certificate", 1),
        ("empty_device", 1),
        ("empty_zone", 1),
        ("no_sign", 5),
        ("exportable", 5),
    ],
)
def test_c4_native_identity_rejects_bad_binding(identity_host, issued, case, expected):
    _, key, cert = issued
    der = _der(cert)
    device, zone, mode = DEVICE, ZONE, "bind"
    if case == "wrong_key":
        key = ec.generate_private_key(ec.SECP256R1())
    if case == "wrong_device":
        device = "OTHER"
    if case == "missing_san":
        der = _certificate_with_san(key, None)
    if case == "ambiguous_san":
        der = _certificate_with_san(key, [f"geonex:device:{DEVICE}", "geonex:device:OTHER"])
    if case == "malformed_der":
        der = b"not a certificate"
    if case == "trailing_bytes":
        der += b"\x00"
    if case == "oversized_certificate":
        der = bytes(4097)
    if case == "empty_device":
        device = ""
    if case == "empty_zone":
        zone = ""
    if case in ("no_sign", "exportable"):
        mode = case
    pin = hashlib.sha256(der).digest()
    if case == "pin_mismatch":
        pin = bytes([pin[0] ^ 1]) + pin[1:]
    assert _run(identity_host, mode, key, der, pin, device=device, zone=zone) == [
        str(expected)
    ]


@pytest.mark.parametrize(
    "mode,expected",
    [
        ("wrong_device", 2),
        ("wrong_zone", 2),
        ("wrong_certificate", 2),
        ("clear", 2),
        ("destroyed", 2),
        ("bad_fields", 3),
        ("small_buffer", 3),
    ],
)
def test_c4_native_signer_fails_closed(identity_host, issued, mode, expected):
    _, key, cert = issued
    der = _der(cert)
    pin = hashlib.sha256(der).digest()
    assert _run(identity_host, mode, key, der, pin) == [
        "0", "sha256:" + pin.hex(), str(expected),
    ]


def test_c4_native_signed_packet_verifies_through_gateway(identity_host, issued):
    ca, key, cert = issued
    der = _der(cert)
    pin = hashlib.sha256(der).digest()
    ms = int(datetime.now(UTC).timestamp() * 1000)
    result = _run(identity_host, "sign", key, der, pin, observed_ms=ms)
    assert result[:3] == ["0", "sha256:" + pin.hex(), "0"]
    canonical, digest, signature = map(bytes.fromhex, result[3:])
    fields = {
        "protocol_version": "c4pkt/1",
        "packet_id": "C4-NATIVE-BOUND-1",
        "device_id": DEVICE,
        "zone_id": ZONE,
        "observed_at_ms": ms,
        "boot_id": "bench-boot",
        "sequence_no": 1,
        "certificate_id": "sha256:" + pin.hex(),
        "signature_algorithm": "ECDSA-P256-SHA256",
        "message_type": "TELEMETRY",
        "measurements": [{"sensor_instance_id": "S1", "sensor_type": "tilt",
                          "value": 0.25, "unit": "deg"}],
        "device_health": {},
    }
    assert canonical == encode_signed_fields(fields)
    assert digest == hashlib.sha256(canonical).digest()

    registry = DeviceRegistry()
    registry.register_device(DEVICE, ZONE)
    registry.register_certificate(DEVICE, cert)
    verifier = SignatureVerifier(CertificateValidator(ca.certificate, registry), registry)
    env = build_envelope(fields, base64.b64encode(signature).decode("ascii"))
    result = verifier.verify(env, expected_device_id=DEVICE, expected_zone=ZONE)
    assert result.verified, result.reason_codes
    assert result.payload_sha256 == digest.hex()

    env["signed_fields"]["measurements"][0]["value"] = 9.0
    rejected = verifier.verify(env, expected_device_id=DEVICE, expected_zone=ZONE)
    assert not rejected.verified
