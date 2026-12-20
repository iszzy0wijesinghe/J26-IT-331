"""Unit tests for the C4 packet envelope and canonical encoding (Part 3)."""

import json

import pytest

from components.c4_trust.packet_envelope import (
    CANONICAL_MAGIC,
    MAX_ENVELOPE_BYTES,
    PacketFormatError,
    decode_signed_fields,
    encode_signed_fields,
    parse_envelope,
    validate_signed_fields,
)


def sample_fields(**overrides):
    fields = {
        "protocol_version": "c4pkt/1",
        "packet_id": "PKT-0001",
        "device_id": "DEV-1",
        "zone_id": "Z01",
        "observed_at_ms": 1765814400000,
        "boot_id": "boot-1",
        "sequence_no": 7,
        "certificate_id": "sha256:" + "ab" * 32,
        "signature_algorithm": "ECDSA-P256-SHA256",
        "message_type": "TELEMETRY",
        "measurements": [
            {
                "sensor_instance_id": "S1",
                "sensor_type": "piezometer",
                "channel": None,
                "raw_value": None,
                "value": 12.5,
                "unit": "kPa",
                "calibration_version": None,
            }
        ],
        "device_health": {
            "battery_voltage": 4.1,
            "supply_current": None,
            "restart_count": 2,
            "sensor_read_error": False,
            "sd_status": None,
        },
    }
    fields.update(overrides)
    return fields


def test_canonical_encoding_is_deterministic() -> None:
    f = sample_fields()
    assert encode_signed_fields(f) == encode_signed_fields(dict(f))
    assert encode_signed_fields(f).startswith(CANONICAL_MAGIC)


def test_canonical_roundtrip() -> None:
    f = validate_signed_fields(sample_fields())
    decoded = decode_signed_fields(encode_signed_fields(f))
    assert decoded["packet_id"] == "PKT-0001"
    assert decoded["sequence_no"] == 7
    assert decoded["measurements"][0]["value"] == 12.5
    assert decoded["device_health"]["restart_count"] == 2
    # Re-encoding decoded fields yields identical bytes.
    assert encode_signed_fields(decoded) == encode_signed_fields(f)


def test_field_order_matters() -> None:
    """Changing any signed field changes the canonical bytes."""
    base = encode_signed_fields(sample_fields())
    for key, value in [
        ("packet_id", "PKT-0002"),
        ("device_id", "DEV-2"),
        ("zone_id", "Z02"),
        ("sequence_no", 8),
        ("boot_id", "boot-2"),
        ("observed_at_ms", 1765814400001),
    ]:
        modified = sample_fields(**{key: value})
        assert encode_signed_fields(modified) != base


def test_missing_required_field_rejected() -> None:
    fields = sample_fields()
    del fields["sequence_no"]
    with pytest.raises(PacketFormatError):
        validate_signed_fields(fields)


def test_unknown_field_rejected() -> None:
    with pytest.raises(PacketFormatError):
        validate_signed_fields(sample_fields(extra_field="x"))


def test_non_finite_float_rejected() -> None:
    bad = sample_fields()
    bad["measurements"][0]["value"] = float("nan")
    with pytest.raises(PacketFormatError):
        encode_signed_fields(bad)
    bad2 = sample_fields()
    bad2["device_health"]["battery_voltage"] = float("inf")
    with pytest.raises(PacketFormatError):
        encode_signed_fields(bad2)


def test_measurement_requires_value() -> None:
    bad = sample_fields()
    bad["measurements"] = [
        {"sensor_instance_id": "S1", "sensor_type": "t", "value": None, "raw_value": None}
    ]
    with pytest.raises(PacketFormatError):
        validate_signed_fields(bad)


def test_bad_certificate_id_rejected() -> None:
    with pytest.raises(PacketFormatError):
        validate_signed_fields(sample_fields(certificate_id="md5:xyz"))
    with pytest.raises(PacketFormatError):
        validate_signed_fields(sample_fields(certificate_id="sha256:" + "zz" * 32))


def test_parse_envelope_roundtrip_and_tamper() -> None:
    import base64

    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    canonical = encode_signed_fields(sample_fields())
    sig = base64.b64encode(key.sign(canonical, ec.ECDSA(hashes.SHA256()))).decode()
    envelope = {
        "envelope_version": "c4pkt/1",
        "signature_algorithm": "ECDSA-P256-SHA256",
        "certificate_id": "sha256:" + "ab" * 32,
        "signature": sig,
        "signed_fields": sample_fields(),
        "gateway": {"received_at": "2026-12-15T12:00:01+00:00", "rssi_dbm": -80.0},
    }
    packet = parse_envelope(json.dumps(envelope).encode())
    assert packet.packet_id == "PKT-0001"
    assert packet.gateway.rssi_dbm == -80.0
    # Canonical bytes identical regardless of JSON key order/whitespace.
    shuffled = json.dumps(envelope, sort_keys=True)
    assert parse_envelope(shuffled).canonical_bytes == canonical


def test_duplicate_json_keys_rejected() -> None:
    raw = b'{"envelope_version":"c4pkt/1","envelope_version":"c4pkt/1"}'
    with pytest.raises(PacketFormatError):
        parse_envelope(raw)


def test_non_finite_json_rejected() -> None:
    raw = b'{"x": NaN}'
    with pytest.raises(PacketFormatError):
        parse_envelope(raw)


def test_unknown_envelope_key_rejected() -> None:
    raw = json.dumps({"envelope_version": "c4pkt/1", "bogus": 1}).encode()
    with pytest.raises(PacketFormatError):
        parse_envelope(raw)


def test_oversize_envelope_rejected() -> None:
    raw = b" " * (MAX_ENVELOPE_BYTES + 1)
    with pytest.raises(PacketFormatError):
        parse_envelope(raw)


def test_truncated_canonical_rejected() -> None:
    data = encode_signed_fields(sample_fields())[:-3]
    with pytest.raises(PacketFormatError):
        decode_signed_fields(data)


def test_canonical_rejects_trailing_bytes() -> None:
    data = encode_signed_fields(sample_fields()) + b"XX"
    with pytest.raises(PacketFormatError):
        decode_signed_fields(data)


def test_bad_magic_rejected() -> None:
    data = b"XXXXXXX" + encode_signed_fields(sample_fields())[7:]
    with pytest.raises(PacketFormatError):
        decode_signed_fields(data)
