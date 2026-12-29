"""Sensor pipeline contract and real native signing interoperability tests."""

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
        gcc,
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-UNDEBUG",
        *(() if libraries else ("-pedantic",)),
        "-I",
        str(C4 / "include"),
        *(str(C4 / src) for src in sources),
        *libraries,
        "-o",
        str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


@pytest.fixture(scope="module")
def sensor_signed_host(tmp_path_factory):
    gcc = _compiler()
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS and X.509 development headers are required")
        pytest.fail(probe.stderr)
    return _build(
        gcc,
        tmp_path_factory.mktemp("c4_signed_sensor") / "sensor_signed_host.exe",
        (
            "src/c4_encoder.c",
            "src/c4_p256_der.c",
            "src/c4_crypto.c",
            "src/c4_identity.c",
            "src/c4_signer.c",
            "src/c4_wire.c",
            "src/c4_signed_wire.c",
            "src/c4_session.c",
            "src/c4_session_wire.c",
            "src/c4_outbox.c",
            "src/c4_outbox_wire.c",
            "src/c4_sensor_pipeline.c",
            "tests/native_sensor_pipeline_signed_host.c",
        ),
        ("-lmbedx509", "-lmbedcrypto"),
    )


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
        input=scalar + "\n",
        capture_output=True,
        text=True,
        check=False,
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


@pytest.fixture(scope="module")
def sensor_host(tmp_path_factory):
    gcc = _compiler()
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("PSA development headers are required")
        pytest.fail(probe.stderr)
    return _build(
        gcc,
        tmp_path_factory.mktemp("c4_sensor_pipeline") / "sensor_host.exe",
        (
            "src/c4_sensor_pipeline.c",
            "src/c4_session.c",
            "src/c4_outbox.c",
            "src/c4_outbox_wire.c",
            "tests/native_sensor_pipeline_host.c",
        ),
    )


@pytest.mark.parametrize(
    "case",
    [
        "unbound",
        "inactive",
        "exhausted",
        "mismatch",
        "null_clock",
        "short_wire",
        "short_storage",
        "null_canonical",
        "bad_config",
        "null_runtime",
        "before_init",
        "null_sample",
        "null_report",
        "unsynced",
        "bad_count",
        "missing_array",
        "clock_failed",
        "cleared_runtime",
        "reinit",
        "clock_regression",
        "sign_failure",
        "evict",
        "full_inflight",
        "queued_copy",
    ],
)
def test_c4_sensor_pipeline_contract(sensor_host, case):
    result = subprocess.run(
        [str(sensor_host), case],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, f"{case}: {result.stdout}\n{result.stderr}"
    assert result.stdout.splitlines() == ["PASS"]


def test_c4_sensor_pipeline_mixed_samples_verify_through_gateway(sensor_signed_host, issued):
    ca, key, cert = issued
    wires = _run(sensor_signed_host, "mixed", key, cert)
    assert len(wires) == 3 and wires[0] == wires[1]
    verifier = _verifier(ca, cert)
    packets = [_verify(verifier, wire)[0] for wire in wires]
    assert [p.sequence_no for p in packets] == [1, 1, 2]
    assert len({p.boot_id for p in packets}) == 1
    for packet in packets:
        fields = packet.fields
        tilt, moisture = fields["measurements"]
        assert tilt["sensor_instance_id"] == "TILT-01"
        assert moisture["sensor_instance_id"] == "SM-01"
        assert moisture["sensor_type"] == "soil_moisture"
        assert moisture["value"] == 0.4
        assert moisture["raw_value"] == 1200.0
        assert moisture["calibration_version"] == "bench-v1"
        assert fields["device_health"]["battery_voltage"] == 4.05
    assert packets[0].fields["measurements"][0]["value"] == 0.25
    assert packets[2].fields["measurements"][0]["value"] == 0.5
    tampered = wires[0].replace(b'"value":0.25', b'"value":9.25')
    assert tampered != wires[0]
    assert not verifier.verify(tampered, expected_device_id=DEVICE, expected_zone=ZONE).verified


def test_c4_sensor_pipeline_invalid_sample_preserves_queued_packet(sensor_signed_host, issued):
    ca, key, cert = issued
    wires = _run(sensor_signed_host, "bad_sample", key, cert)
    assert len(wires) == 1
    packet, _ = _verify(_verifier(ca, cert), wires[0])
    assert packet.sequence_no == 1
    assert packet.fields["measurements"][1]["value"] == 0.4


def test_c4_sensor_pipeline_small_slot_never_sends_partial_packet(sensor_signed_host, issued):
    _, key, cert = issued
    assert _run(sensor_signed_host, "small_slot", key, cert) == []
