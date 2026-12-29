"""Native wire-format and full C signing-to-Python verification tests."""

import base64
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_envelope import encode_signed_fields, parse_envelope
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import SignatureVerifier

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
VECTORS = ROOT / "tests/fixtures/c4"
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
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror",
        *(() if libraries else ("-pedantic",)),
        "-I", str(C4 / "include"), *(str(C4 / src) for src in sources),
        *libraries, "-o", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


@pytest.fixture(scope="module")
def wire_host(tmp_path_factory):
    return _build(
        _compiler(), tmp_path_factory.mktemp("c4_wire") / "wire_host.exe",
        ("src/c4_wire.c", "tests/native_wire_host.c"),
    )


@pytest.fixture(scope="module")
def signed_wire_host(tmp_path_factory):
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
        gcc, tmp_path_factory.mktemp("c4_signed_wire") / "signed_wire_host.exe",
        ("src/c4_encoder.c", "src/c4_p256_der.c", "src/c4_crypto.c",
         "src/c4_identity.c", "src/c4_signer.c", "src/c4_wire.c",
         "src/c4_signed_wire.c", "tests/native_signed_wire_host.c"),
        ("-lmbedx509", "-lmbedcrypto"),
    )


def _vector(name="packet_vectors.json"):
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


def _wire(exe, canonical, signature, capacity=16385):
    # Hex on stdin avoids Windows command line and pytest test-ID limits.
    result = subprocess.run(
        [str(exe), str(capacity)], input=canonical.hex() + "\n" + signature.hex() + "\n",
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    status, encoded = result.stdout.splitlines()
    return int(status), bytes.fromhex(encoded)


def _verifier(ca, cert, device, zone):
    registry = DeviceRegistry()
    registry.register_device(device, zone)
    registry.register_certificate(device, cert)
    return SignatureVerifier(CertificateValidator(ca, registry), registry)


@pytest.mark.parametrize("name", ["packet_vectors.json", "packet_vectors_edge.json"])
def test_c4_native_wire_matches_reference_and_verifies(wire_host, name):
    vector = _vector(name)
    env = vector["envelope"]
    canonical = bytes.fromhex(vector["canonical_hex"])
    signature = base64.b64decode(env["signature"], validate=True)
    status, wire = _wire(wire_host, canonical, signature)
    assert status == 0
    packet = parse_envelope(wire)
    assert packet.canonical_bytes == canonical
    assert packet.signature_b64 == env["signature"]
    assert "gateway" not in json.loads(wire)
    ca = x509.load_pem_x509_certificate(vector["trusted_root_pem"].encode("ascii"))
    cert = x509.load_pem_x509_certificate(vector["device_certificate_pem"].encode("ascii"))
    verifier = _verifier(ca, cert, packet.device_id, packet.zone_id)
    when = max(ca.not_valid_before_utc, cert.not_valid_before_utc) + timedelta(seconds=1)
    result = verifier.verify(wire, at_time=when)
    assert result.verified, result.reason_codes
    assert result.payload_sha256 == vector["payload_sha256"]


@pytest.mark.parametrize("case", [
    "unicode-controls", "empty-optionals", "integer-bounds", "float-extremes",
    "negative-zero", "no-measurements", "max-measurements", "uppercase-cert",
])
def test_c4_native_wire_round_trips_canonical_bits(wire_host, case):
    fields = copy.deepcopy(_vector()["envelope"]["signed_fields"])
    fields["measurements"] = [{"sensor_instance_id": "S1", "sensor_type": "tilt", "value": 0.25}]
    fields["device_health"] = {}
    m = fields["measurements"][0]
    if case == "unicode-controls":
        fields["packet_id"] = "\u0dc3\u0dd9\u0db1\u0dca\u0dc3\u0dbb-\U0001f4e1"
        m["channel"] = 'A\x00\x01\x1f\n\r\t"\\B'
    elif case == "empty-optionals":
        m["channel"] = ""
        m["unit"] = ""
        fields["device_health"] = {"sd_status": "", "sensor_read_error": False}
    elif case == "integer-bounds":
        fields["sequence_no"] = 2**64 - 1
        fields["observed_at_ms"] = 4102444800000
        fields["device_health"]["restart_count"] = 2**64 - 1
    elif case == "float-extremes":
        m.update(raw_value=sys.float_info.max, value=float.fromhex("0x0.0000000000001p-1022"))
        fields["device_health"] = {"battery_voltage": -sys.float_info.max,
                                   "supply_current": sys.float_info.min}
    elif case == "negative-zero":
        m.update(raw_value=-0.0, value=-0.0)
        fields["device_health"] = {"battery_voltage": -0.0, "sensor_read_error": True}
    elif case == "no-measurements":
        fields["measurements"] = []
    elif case == "max-measurements":
        fields["measurements"] = [m] * 64
    elif case == "uppercase-cert":
        cert = fields["certificate_id"]
        fields["certificate_id"] = cert[:7] + cert[7:].upper()
    canonical = encode_signed_fields(fields)
    # Format-only test: use an existing public DER signature, not a claim
    # that this modified payload is authenticated.
    sig = base64.b64decode(_vector()["envelope"]["signature"])
    status, wire = _wire(wire_host, canonical, sig)
    assert status == 0
    assert parse_envelope(wire).canonical_bytes == canonical
    assert base64.b64decode(json.loads(wire)["signature"], validate=True) == sig


@pytest.mark.parametrize("signature_hex", [
    "3006020101020101", "300702020080020101", "30080202008002020081",
])
def test_c4_native_wire_base64_padding(wire_host, signature_hex):
    canonical = bytes.fromhex(_vector()["canonical_hex"])
    signature = bytes.fromhex(signature_hex)
    status, wire = _wire(wire_host, canonical, signature)
    assert status == 0
    assert json.loads(wire)["signature"] == base64.b64encode(signature).decode("ascii")


@pytest.mark.parametrize("case", [
    "empty", "magic", "truncated", "trailing", "oversize", "version",
    "empty-packet", "bad-utf8", "bad-cert", "bad-health-flag", "bad-float",
])
def test_c4_native_wire_rejects_invalid_canonical(wire_host, case):
    canonical = bytes.fromhex(_vector()["canonical_hex"])
    signature = base64.b64decode(_vector()["envelope"]["signature"])
    if case == "empty":
        canonical = b""
    elif case == "magic":
        canonical = b"X" + canonical[1:]
    elif case == "truncated":
        canonical = canonical[:-1]
    elif case == "trailing":
        canonical += b"\x00"
    elif case == "oversize":
        canonical = b"GNXPKT1" + bytes(8193 - 7)
    elif case == "version":
        canonical = canonical.replace(b"c4pkt/1", b"c4pkt/2", 1)
    elif case == "empty-packet":
        canonical = canonical[:16] + b"\x00\x00" + canonical[18:]
    elif case == "bad-utf8":
        canonical = canonical[:18] + b"\xff" + canonical[19:]
    elif case == "bad-cert":
        position = canonical.index(b"sha256:") + 7
        canonical = canonical[:position] + b"g" + canonical[position + 1:]
    elif case == "bad-health-flag":
        fields = copy.deepcopy(_vector()["envelope"]["signed_fields"])
        fields["device_health"] = {}
        canonical = encode_signed_fields(fields)[:-1] + b"\x02"
    elif case == "bad-float":
        fields = copy.deepcopy(_vector()["envelope"]["signed_fields"])
        fields["device_health"] = {"battery_voltage": 1.0}
        canonical = encode_signed_fields(fields)
        canonical = canonical[:-12] + bytes.fromhex("7ff0000000000000") + canonical[-4:]
    assert _wire(wire_host, canonical, signature) == (1, b"")


@pytest.mark.parametrize("size", [0, 7, 73])
def test_c4_native_wire_rejects_invalid_signature_length(wire_host, size):
    canonical = bytes.fromhex(_vector()["canonical_hex"])
    assert _wire(wire_host, canonical, bytes(size)) == (1, b"")


def test_c4_native_wire_exact_capacity(wire_host):
    canonical = bytes.fromhex(_vector()["canonical_hex"])
    sig = base64.b64decode(_vector()["envelope"]["signature"])
    status, wire = _wire(wire_host, canonical, sig)
    assert status == 0
    assert _wire(wire_host, canonical, sig, len(wire) + 1) == (0, wire)
    assert _wire(wire_host, canonical, sig, len(wire)) == (2, b"")
    assert _wire(wire_host, canonical, sig, 0) == (2, b"")


def test_c4_native_wire_enforces_json_size_limit(wire_host):
    fields = copy.deepcopy(_vector()["envelope"]["signed_fields"])
    fields["measurements"] = [
        {"sensor_instance_id": "S1", "sensor_type": "tilt", "value": 0.25,
         "channel": "\x00" * 90}
    ] * 50
    canonical = encode_signed_fields(fields)
    assert len(canonical) <= 8192
    sig = base64.b64decode(_vector()["envelope"]["signature"])
    # Even though the caller supplies more space, the protocol limit applies.
    assert _wire(wire_host, canonical, sig, 16386) == (2, b"")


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
    # Disposable test-only key, supplied privately over stdin.
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    result = subprocess.run(
        [str(exe), mode, der.hex(), pin, DEVICE, ZONE, str(ms)],
        input=scalar + "\n", capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[:2] == ["0", "sha256:" + pin]
    return lines[2:]


def test_c4_native_signed_wire_verifies_without_python_envelope_building(signed_wire_host, issued):
    ca, key, cert = issued
    status, hex_wire = _signed_run(signed_wire_host, "sign", key, cert)
    assert status == "0"
    wire = bytes.fromhex(hex_wire)
    packet = parse_envelope(wire)
    assert packet.device_id == DEVICE and packet.zone_id == ZONE
    assert packet.fields["measurements"][0]["value"] == 0.25
    assert "gateway" not in json.loads(wire)
    verifier = _verifier(ca.certificate, cert, DEVICE, ZONE)
    result = verifier.verify(wire, expected_device_id=DEVICE, expected_zone=ZONE)
    assert result.verified, result.reason_codes
    assert result.payload_sha256 == hashlib.sha256(packet.canonical_bytes).hexdigest()
    tampered = wire.replace(b'"value":0.25', b'"value":9.25')
    assert tampered != wire
    assert not verifier.verify(tampered, expected_device_id=DEVICE, expected_zone=ZONE).verified


@pytest.mark.parametrize("mode,expected", [
    ("wrong_device", "2"), ("wrong_zone", "2"), ("wrong_certificate", "2"),
    ("clear", "2"), ("destroyed", "2"), ("bad_fields", "2"),
    ("small_scratch", "2"), ("small_output", "3"),
])
def test_c4_native_signed_wire_fails_closed(signed_wire_host, issued, mode, expected):
    _, key, cert = issued
    assert _signed_run(signed_wire_host, mode, key, cert) == [expected]
