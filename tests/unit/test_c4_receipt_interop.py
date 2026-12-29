"""GNXRCPT1 Python->C interoperability tests.

The C firmware receipt authenticator (c4_receipt_auth_verify) and the
full transport path (c4_transport_receive) are driven with receipts
issued by the real backend GatewayReceiptIssuer. Requires GCC + Mbed
TLS PSA headers, same as the other firmware host tests.
"""

import hashlib
import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.gateway_receipt import (
    GatewayReceiptIssuer,
    public_key_raw_uncompressed,
)

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
DEVICE = "Z01-C4-TEST-01"
ZONE = "Z01"
ISSUER_ID = "c4-backend"
RECEIPT_ID = "c4stage-" + "a" * 32


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _compiler():
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    return gcc


def _probe_psa(gcc):
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS and X.509 development headers are required")
        pytest.fail(probe.stderr)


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
def receipt_host(tmp_path_factory):
    gcc = _compiler()
    _probe_psa(gcc)
    return _build(
        gcc,
        tmp_path_factory.mktemp("c4_receipt") / "receipt_host.exe",
        ("src/c4_crypto.c", "src/c4_p256_der.c", "src/c4_encoder.c",
         "src/c4_outbox.c", "src/c4_wire.c", "src/c4_receipt.c",
         "tests/native_receipt_host.c"),
        ("-lmbedx509", "-lmbedcrypto"),
    )


@pytest.fixture(scope="module")
def transport_receipt_host(tmp_path_factory):
    gcc = _compiler()
    _probe_psa(gcc)
    return _build(
        gcc,
        tmp_path_factory.mktemp("c4_transport_receipt") / "host.exe",
        ("src/c4_encoder.c", "src/c4_p256_der.c", "src/c4_crypto.c",
         "src/c4_identity.c", "src/c4_signer.c", "src/c4_wire.c",
         "src/c4_signed_wire.c", "src/c4_session.c", "src/c4_session_wire.c",
         "src/c4_outbox.c", "src/c4_outbox_wire.c", "src/c4_sensor_pipeline.c",
         "src/c4_transport.c", "src/c4_receipt.c",
         "tests/native_transport_receipt_host.c"),
        ("-lmbedx509", "-lmbedcrypto"),
    )


@pytest.fixture
def issuer():
    return GatewayReceiptIssuer.generate(ISSUER_ID)


def _run_receipt_host(exe, issuer, packet: bytes, receipt: bytes,
                      device_id=DEVICE, trusted_issuers=None):
    issuers = trusted_issuers or [issuer]
    args = [str(exe), ISSUER_ID, device_id]
    for trusted in issuers:
        args += [
            public_key_raw_uncompressed(trusted.public_key).hex(),
            trusted.key_id,
        ]
    result = subprocess.run(
        args,
        input=packet.hex() + "\n" + receipt.hex() + "\n",
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip().splitlines()


def _issue_for(issuer, packet: bytes, disposition="ACCEPT", **kw):
    return issuer.issue(
        device_id=kw.pop("device_id", DEVICE),
        packet_id=kw.pop("packet_id", "c4-boot-0000000000000001"),
        receipt_id=RECEIPT_ID,
        wire_sha256=hashlib.sha256(packet).digest(),
        disposition=disposition,
        issued_at_ms=int(datetime.now(UTC).timestamp() * 1000),
        **kw,
    )


# ------------------------------------------------- standalone C verifier


def test_c_receipt_verify_accept(receipt_host, issuer) -> None:
    packet = b"GNXPKT1-envelope-bytes-for-receipt-test"
    receipt = _issue_for(issuer, packet, "ACCEPT")
    out = _run_receipt_host(receipt_host, issuer, packet, receipt)
    assert out == [f"PASS 1 1 {DISP['ACCEPT']}"]


DISP = {"ACCEPT": 1, "QUARANTINE": 2, "REJECT": 3}


@pytest.mark.parametrize("disposition", ["ACCEPT", "QUARANTINE", "REJECT"])
def test_c_receipt_verify_all_dispositions(receipt_host, issuer,
                                            disposition) -> None:
    packet = b"packet-" + disposition.encode()
    receipt = _issue_for(issuer, packet, disposition)
    out = _run_receipt_host(receipt_host, issuer, packet, receipt)
    assert out == [f"PASS 1 1 {DISP[disposition]}"]


def test_c_receipt_rejects_wrong_packet(receipt_host, issuer) -> None:
    packet = b"real-packet"
    other = b"different-packet"
    receipt = _issue_for(issuer, other)  # receipt binds other bytes
    out = _run_receipt_host(receipt_host, issuer, packet, receipt)
    assert out == ["FAIL"]


def test_c_receipt_rejects_wrong_device(receipt_host, issuer) -> None:
    packet = b"packet"
    receipt = _issue_for(issuer, packet, device_id="Z01-C4-TEST-99")
    out = _run_receipt_host(receipt_host, issuer, packet, receipt)
    assert out == ["FAIL"]


def test_c_receipt_rejects_foreign_issuer_key(receipt_host, issuer) -> None:
    packet = b"packet"
    forged = GatewayReceiptIssuer.generate("evil-gw")
    receipt = _issue_for(forged, packet)
    # Host trusts only `issuer`; forged key_id + signature must fail.
    out = _run_receipt_host(receipt_host, issuer, packet, receipt)
    assert out == ["FAIL"]


def test_c_receipt_rejects_tampered_bytes(receipt_host, issuer) -> None:
    packet = b"packet"
    receipt = bytearray(_issue_for(issuer, packet))
    receipt[30] ^= 0x01  # inside signed region
    out = _run_receipt_host(receipt_host, issuer, packet, bytes(receipt))
    assert out == ["FAIL"]


def test_c_receipt_rejects_truncated(receipt_host, issuer) -> None:
    packet = b"packet"
    receipt = _issue_for(issuer, packet)[:-10]
    out = _run_receipt_host(receipt_host, issuer, packet, receipt)
    assert out == ["FAIL"]


def test_c_receipt_rejects_garbage(receipt_host, issuer) -> None:
    packet = b"packet"
    out = _run_receipt_host(receipt_host, issuer, packet, b"\x00" * 64)
    assert out == ["FAIL"]


def test_c_receipt_key_rotation_overlap(receipt_host, issuer) -> None:
    """During rotation both retiring and new keys verify; a key absent
    from the trust set does not."""
    packet = b"rotation-packet"
    old = GatewayReceiptIssuer.generate(ISSUER_ID, key_id="gnxrcpt-key-1")
    new = GatewayReceiptIssuer.generate(ISSUER_ID, key_id="gnxrcpt-key-2")
    retired = GatewayReceiptIssuer.generate(ISSUER_ID, key_id="gnxrcpt-key-0")

    # Both rotation keys trusted -> both receipts verify.
    for active in (old, new):
        receipt = _issue_for(active, packet)
        out = _run_receipt_host(
            receipt_host, issuer, packet, receipt,
            trusted_issuers=[old, new],
        )
        assert out == ["PASS 1 1 1"]

    # Retired key not in trust set -> rejected even with valid signature.
    receipt = _issue_for(retired, packet)
    out = _run_receipt_host(
        receipt_host, issuer, packet, receipt, trusted_issuers=[old, new]
    )
    assert out == ["FAIL"]

    # Single-key trust set: only that key verifies.
    receipt = _issue_for(new, packet)
    out = _run_receipt_host(receipt_host, issuer, packet, receipt,
                            trusted_issuers=[new])
    assert out == ["PASS 1 1 1"]
    receipt = _issue_for(old, packet)
    out = _run_receipt_host(receipt_host, issuer, packet, receipt,
                            trusted_issuers=[new])
    assert out == ["FAIL"]


# ------------------------------------------------- full transport pipeline


@pytest.fixture
def issued():
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, DEVICE)
    cert = ca.issue_device_certificate(csr, DEVICE).certificate
    return key, cert


def _receipt_for_wire(issuer, wire: bytes, packet_id: str,
                      disposition="ACCEPT"):
    return issuer.issue(
        device_id=DEVICE,
        packet_id=packet_id,
        receipt_id=RECEIPT_ID,
        wire_sha256=hashlib.sha256(wire).digest(),
        disposition=disposition,
        issued_at_ms=int(datetime.now(UTC).timestamp() * 1000),
    ).hex()


@pytest.mark.parametrize("disposition,disp_code", [
    ("ACCEPT", 1), ("QUARANTINE", 2), ("REJECT", 3),
])
def test_c_transport_real_receipt_delivers(
        transport_receipt_host, issued, issuer, disposition, disp_code) -> None:
    key, cert = issued
    # First run collects the wire; we need the receipt before the process
    # finishes, so drive it manually.
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    ms = int(datetime.now(UTC).timestamp() * 1000)
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    pub = public_key_raw_uncompressed(issuer.public_key).hex()
    proc = subprocess.Popen(
        [str(transport_receipt_host), der.hex(), pin, DEVICE, ZONE, str(ms),
         ISSUER_ID, pub, issuer.key_id],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    proc.stdin.write(scalar + "\n")
    proc.stdin.flush()
    wire = bytes.fromhex(proc.stdout.readline().strip())
    proc.stdout.readline()  # digest line
    packet_id = json.loads(wire)["signed_fields"]["packet_id"]
    receipt_hex = _receipt_for_wire(issuer, wire, packet_id, disposition)
    proc.stdin.write(receipt_hex + "\n")
    proc.stdin.close()
    out = proc.stdout.read().splitlines()
    proc.wait(timeout=30)
    assert proc.returncode == 0
    assert out[0] == f"RESULT1 DELIVERED DISP {disp_code}"
    assert out[1] == "RESULT2 RECEIPT_IGNORED"  # duplicate ignored
    assert out[2] == "DONE"


def test_c_transport_rejects_forged_receipt(
        transport_receipt_host, issued, issuer) -> None:
    key, cert = issued
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    ms = int(datetime.now(UTC).timestamp() * 1000)
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    pub = public_key_raw_uncompressed(issuer.public_key).hex()
    proc = subprocess.Popen(
        [str(transport_receipt_host), der.hex(), pin, DEVICE, ZONE, str(ms),
         ISSUER_ID, pub, issuer.key_id],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    proc.stdin.write(scalar + "\n")
    proc.stdin.flush()
    wire = bytes.fromhex(proc.stdout.readline().strip())
    proc.stdout.readline()
    # Receipt signed by an attacker's key for the REAL packet bytes.
    forged = GatewayReceiptIssuer.generate("evil-gw")
    packet_id = json.loads(wire)["signed_fields"]["packet_id"]
    forged_hex = forged.issue(
        device_id=DEVICE, packet_id=packet_id, receipt_id="evil",
        wire_sha256=hashlib.sha256(wire).digest(), disposition="ACCEPT",
        issued_at_ms=int(datetime.now(UTC).timestamp() * 1000),
    ).hex()
    proc.stdin.write(forged_hex + "\n")
    proc.stdin.close()
    out = proc.stdout.read().splitlines()
    proc.wait(timeout=30)
    assert proc.returncode == 0
    assert out[0] == "RESULT1 RECEIPT_IGNORED"
    assert out[1] == "RESULT2 RECEIPT_IGNORED"


def test_c_transport_rejects_wrong_packet_receipt(
        transport_receipt_host, issued, issuer) -> None:
    key, cert = issued
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    ms = int(datetime.now(UTC).timestamp() * 1000)
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    pub = public_key_raw_uncompressed(issuer.public_key).hex()
    proc = subprocess.Popen(
        [str(transport_receipt_host), der.hex(), pin, DEVICE, ZONE, str(ms),
         ISSUER_ID, pub, issuer.key_id],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    proc.stdin.write(scalar + "\n")
    proc.stdin.flush()
    wire = bytes.fromhex(proc.stdout.readline().strip())
    proc.stdout.readline()
    # Valid signature, but bound to different packet bytes.
    packet_id = json.loads(wire)["signed_fields"]["packet_id"]
    wrong_hex = issuer.issue(
        device_id=DEVICE, packet_id=packet_id, receipt_id="wrong",
        wire_sha256=hashlib.sha256(b"other-bytes").digest(),
        disposition="ACCEPT",
        issued_at_ms=int(datetime.now(UTC).timestamp() * 1000),
    ).hex()
    proc.stdin.write(wrong_hex + "\n")
    proc.stdin.close()
    out = proc.stdout.read().splitlines()
    proc.wait(timeout=30)
    assert proc.returncode == 0
    assert out[0] == "RESULT1 RECEIPT_IGNORED"
