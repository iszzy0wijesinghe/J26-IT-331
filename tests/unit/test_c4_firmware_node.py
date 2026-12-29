"""c4_node orchestration host tests: boot -> sign -> queue -> snapshot ->
transport send -> GNXRCPT1 receipt -> delivered, including a simulated
reboot that restores the durable outbox snapshot and retransmits the
identical signed bytes. Requires GCC + Mbed TLS PSA headers."""

import hashlib
import json
import os
import secrets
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
DEVICE = "Z01-C4-NODE-01"
ZONE = "Z01"
ISSUER_ID = "c4-backend"
RECEIPT_ID = "c4node-" + "b" * 32


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


@pytest.fixture(scope="module")
def node_host(tmp_path_factory):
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
    exe = tmp_path_factory.mktemp("c4_node") / "node_host.exe"
    sources = sorted((C4 / "src").glob("*.c"))
    result = subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
         "-I", str(C4 / "include"),
         *(str(src) for src in sources),
         str(C4 / "tests/native_node_host.c"),
         "-lmbedx509", "-lmbedcrypto", "-o", str(exe)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return exe


@pytest.fixture
def issued():
    ca = CertificateAuthority.generate()
    ca.authorize_device(DEVICE)
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, DEVICE)
    cert = ca.issue_device_certificate(csr, DEVICE).certificate
    return key, cert


@pytest.fixture
def issuer():
    return GatewayReceiptIssuer.generate(ISSUER_ID)


def _start(exe, mode, cert, pin, issuer, key_id, scalar):
    der = cert.public_bytes(serialization.Encoding.DER)
    pub = public_key_raw_uncompressed(issuer.public_key).hex()
    proc = subprocess.Popen(
        [str(exe), mode, der.hex(), pin, DEVICE, ZONE,
         str(int(datetime.now(UTC).timestamp() * 1000)),
         ISSUER_ID, str(key_id), pub, issuer.key_id],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    proc.stdin.write(scalar + "\n")
    proc.stdin.flush()
    return proc



def _read_until(proc, sentinel):
    """Read stdout lines until sentinel; return (lines, sent_records)."""
    lines, sent = [], []
    while True:
        line = proc.stdout.readline()
        assert line, f"host exited early: {proc.poll()} {proc.stderr.read()}"
        lines.append(line.rstrip("\n"))
        if line.startswith("SENT "):
            _, wire_hex, digest_hex = line.split()
            sent.append((bytes.fromhex(wire_hex), bytes.fromhex(digest_hex)))
        if line.startswith(sentinel):
            return lines, sent


def _issue_for_wire(issuer, wire: bytes):
    packet_id = json.loads(wire)["signed_fields"]["packet_id"]
    return issuer.issue(
        device_id=DEVICE,
        packet_id=packet_id,
        receipt_id=RECEIPT_ID,
        wire_sha256=hashlib.sha256(wire).digest(),
        disposition="ACCEPT",
        issued_at_ms=int(datetime.now(UTC).timestamp() * 1000),
    )


def _finish(proc):
    proc.stdin.close()
    out = proc.stdout.read().splitlines()
    proc.wait(timeout=30)
    assert proc.returncode == 0, f"rc={proc.returncode}\n{out}"
    return out


def test_c_node_deliver_signed_packet(node_host, issued, issuer) -> None:
    key, cert = issued
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    key_id = 0x10000000 | secrets.randbits(28)

    proc = _start(node_host, "deliver", cert, pin, issuer, key_id, scalar)
    lines, sent = _read_until(proc, "POLL SENT")
    assert lines[0].startswith("BOOT B1 OK SNAP NOT_FOUND TR OK ATT 1")
    assert len(sent) == 1
    wire, digest = sent[0]
    assert digest == hashlib.sha256(wire).digest()
    assert b'"c4pkt/1"' in wire
    receipt = _issue_for_wire(issuer, wire)
    proc.stdin.write(receipt.hex() + "\n")
    proc.stdin.flush()
    rest = _finish(proc)
    assert rest[0] == "RESULT DELIVERED DISP 1"
    assert rest[-1] == "DONE"


def test_c_node_reboot_restores_snapshot(node_host, issued, issuer) -> None:
    """Boot1 sends but never receives; after a simulated reboot with a
    reset monotonic clock the SAME signed bytes are retransmitted and a
    real backend receipt completes delivery."""
    key, cert = issued
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    key_id = 0x10000000 | secrets.randbits(28)

    proc = _start(node_host, "reboot", cert, pin, issuer, key_id, scalar)
    # Boot 1: submit + send.
    _, sent1 = _read_until(proc, "POLL SENT")
    # Boot 2: snapshot restore + retransmit (no new sample).
    lines2, sent2 = _read_until(proc, "POLL SENT")
    assert any("BOOT B2 OK SNAP OK" in line for line in lines2), lines2
    assert len(sent1) == 1 and len(sent2) == 1
    assert sent1[0][0] == sent2[0][0], "retransmission must be byte-identical"
    wire = sent2[0][0]
    receipt = _issue_for_wire(issuer, wire)
    proc.stdin.write(receipt.hex() + "\n")
    proc.stdin.flush()
    rest = _finish(proc)
    assert rest[0] == "RESULT DELIVERED DISP 1"
    assert rest[-1] == "DONE"


def test_c_node_corrupt_snapshot_fails_closed(node_host, issued, issuer) -> None:
    key, cert = issued
    der = cert.public_bytes(serialization.Encoding.DER)
    pin = hashlib.sha256(der).hexdigest()
    scalar = key.private_numbers().private_value.to_bytes(32, "big").hex()
    key_id = 0x10000000 | secrets.randbits(28)

    proc = _start(node_host, "corrupt", cert, pin, issuer, key_id, scalar)
    _read_until(proc, "POLL SENT")          # boot 1 sends
    out = _finish(proc)                     # boot 2 must not send
    boot2 = [line for line in out if line.startswith("BOOT B2")]
    assert boot2 and "SNAP CORRUPT" in boot2[0], out
    assert any(line == "POLL EMPTY" for line in out), out
    assert out[-1] == "DONE"
    assert not any(line.startswith("SENT ") for line in out[1:]), out
