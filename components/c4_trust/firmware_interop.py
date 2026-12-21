"""Offline firmware interoperability verification for C4 research."""

import argparse
import hashlib
import json
from pathlib import Path

from cryptography import x509

from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import SignatureVerifier

MAX_DOCUMENT_BYTES = 128 * 1024
MAX_CANONICAL_BYTES = 8192


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value

    return result


def load_document(path: Path) -> dict:
    with path.open("rb") as file:
        data = file.read(MAX_DOCUMENT_BYTES + 1)

    if len(data) > MAX_DOCUMENT_BYTES:
        raise ValueError("Document exceeds size limit")

    document = json.loads(
        data.decode("utf-8"),
        object_pairs_hook=unique_object,
    )

    if not isinstance(document, dict):
        raise ValueError("JSON object required")

    return document


def canonical_from_hex(value: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError("Canonical hex must be a string")

    if len(value) > MAX_CANONICAL_BYTES * 2:
        raise ValueError("Canonical data exceeds size limit")

    decoded = bytes.fromhex(value)

    if not decoded or len(value) != len(decoded) * 2:
        raise ValueError("Invalid canonical hex format")

    return decoded


def check_vector(
    fixture: dict,
    capture: dict | None = None,
) -> dict:
    root = x509.load_pem_x509_certificate(
        fixture["trusted_root_pem"].encode()
    )
    certificate = x509.load_pem_x509_certificate(
        fixture["device_certificate_pem"].encode()
    )

    expected = fixture["expected"]
    envelope = fixture["envelope"]

    packet = parse_envelope(envelope)
    canonical = packet.canonical_bytes

    reference_bytes = canonical_from_hex(
        fixture["canonical_hex"]
    )

    reference_hash = fixture["payload_sha256"]
    computed_hash = hashlib.sha256(canonical).hexdigest()

    registry = DeviceRegistry()

    registry.register_device(
        expected["device_id"],
        expected["zone_id"],
    )

    registry.register_certificate(
        expected["device_id"],
        certificate,
    )

    verifier = SignatureVerifier(
        CertificateValidator(root, registry),
        registry,
    )

    # Select a deterministic reference time during the shared
    # certificate validity period. This is an offline fixture
    # check, not current-time physical device validation.
    start = max(
        root.not_valid_before_utc,
        certificate.not_valid_before_utc,
    )

    end = min(
        root.not_valid_after_utc,
        certificate.not_valid_after_utc,
    )

    if start >= end:
        raise ValueError("Certificate validity periods do not overlap")

    verification_time = start + (end - start) / 2

    result = verifier.verify(
        json.dumps(envelope).encode(),
        expected_device_id=expected["device_id"],
        expected_zone=expected["zone_id"],
        at_time=verification_time,
    )

    reference_checks = {
        "canonical_bytes_match": canonical == reference_bytes,
        "payload_sha256_match": computed_hash == reference_hash,
        "reference_signature_verified": result.verified,
        "packet_id_match": result.packet_id == expected["packet_id"],
        "sequence_match": result.sequence_no == expected["sequence_no"],
        "verifier_hash_match": result.payload_sha256 == reference_hash,
    }

    capture_checks = None

    if capture is not None:
        if set(capture) != {"canonical_hex", "payload_sha256"}:
            raise ValueError("Unexpected capture fields")

        capture_bytes = canonical_from_hex(
            capture["canonical_hex"]
        )

        capture_hash = hashlib.sha256(
            capture_bytes
        ).hexdigest()

        capture_checks = {
            "canonical_bytes_match": capture_bytes == reference_bytes,
            "capture_hash_valid": (
                capture_hash == capture["payload_sha256"]
            ),
            "reference_hash_match": capture_hash == reference_hash,
        }

    reference_pass = all(reference_checks.values())

    capture_pass = (
        all(capture_checks.values())
        if capture_checks is not None
        else None
    )

    return {
        "mode": (
            "CAPTURE_COMPARISON"
            if capture is not None
            else "REFERENCE_ONLY"
        ),
        "device_id": expected["device_id"],
        "reference_verification_time": verification_time.isoformat(),
        "canonical_size_bytes": len(canonical),
        "reference_checks": reference_checks,
        "reference_pass": reference_pass,
        "reference_reason_codes": list(result.reason_codes),
        "capture_checks": capture_checks,
        "capture_comparison_pass": capture_pass,
        "passed": (
            reference_pass
            and (capture_pass is not False)
        ),
        "signature_scope": "REFERENCE_ENVELOPE_ONLY",
        "physical_hardware_verified": False,
        "production_approved": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Offline C4 firmware interoperability verifier"
    )

    parser.add_argument(
        "--fixture",
        type=Path,
        required=True,
    )

    parser.add_argument(
        "--capture",
        type=Path,
    )

    args = parser.parse_args()

    try:
        fixture = load_document(args.fixture)

        capture = (
            load_document(args.capture)
            if args.capture is not None
            else None
        )

        report = check_vector(fixture, capture)

    except (OSError, ValueError, KeyError, TypeError) as error:
        print(json.dumps({
            "passed": False,
            "error_type": type(error).__name__,
            "physical_hardware_verified": False,
            "production_approved": False,
        }, indent=2))

        return 2

    print(json.dumps(report, indent=2))

    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
