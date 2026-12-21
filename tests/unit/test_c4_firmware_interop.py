"""Tests for offline C4 firmware interoperability verification."""

import hashlib
from pathlib import Path

import pytest

from components.c4_trust.firmware_interop import (
    check_vector,
    load_document,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "c4"


def get_fixture():
    return load_document(
        FIXTURES / "packet_vectors.json"
    )


@pytest.mark.parametrize(
    "filename",
    [
        "packet_vectors.json",
        "packet_vectors_edge.json",
    ],
)
def test_reference_vector_passes(filename):
    fixture = load_document(FIXTURES / filename)

    report = check_vector(fixture)

    assert report["passed"]
    assert report["reference_pass"]
    assert report["capture_comparison_pass"] is None
    assert report["physical_hardware_verified"] is False
    assert report["production_approved"] is False


def test_matching_capture_passes():
    fixture = get_fixture()

    capture = {
        "canonical_hex": fixture["canonical_hex"],
        "payload_sha256": fixture["payload_sha256"],
    }

    report = check_vector(fixture, capture)

    assert report["passed"]
    assert report["capture_comparison_pass"]
    assert report["physical_hardware_verified"] is False


def test_modified_capture_fails():
    fixture = get_fixture()

    changed = bytearray(
        bytes.fromhex(fixture["canonical_hex"])
    )

    changed[0] ^= 1

    capture = {
        "canonical_hex": changed.hex(),
        "payload_sha256": hashlib.sha256(changed).hexdigest(),
    }

    report = check_vector(fixture, capture)

    assert not report["passed"]
    assert not report["capture_comparison_pass"]


def test_incorrect_capture_hash_fails():
    fixture = get_fixture()

    capture = {
        "canonical_hex": fixture["canonical_hex"],
        "payload_sha256": "0" * 64,
    }

    report = check_vector(fixture, capture)

    assert not report["passed"]
    assert not report["capture_checks"]["capture_hash_valid"]


def test_incorrect_reference_hash_fails():
    fixture = get_fixture()

    fixture["payload_sha256"] = "0" * 64

    report = check_vector(fixture)

    assert not report["passed"]
    assert not report["reference_pass"]


def test_duplicate_json_keys_rejected(tmp_path):
    path = tmp_path / "duplicate.json"

    path.write_text(
        '{"canonical_hex": "00", "canonical_hex": "11"}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Duplicate JSON key"):
        load_document(path)
