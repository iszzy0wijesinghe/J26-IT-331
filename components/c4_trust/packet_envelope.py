"""Versioned signed packet envelope for GeoNex C4 telemetry (Part 3).

Wire format
-----------
The on-air/on-bus transport is a single UTF-8 JSON document::

    {
      "envelope_version": "c4pkt/1",
      "signature_algorithm": "ECDSA-P256-SHA256",
      "certificate_id": "sha256:<64 lowercase hex>",
      "signature": "<base64 DER ECDSA signature>",
      "signed_fields": { ... device-controlled fields ... },
      "gateway": { ... receiver-generated metadata ... }
    }

The signature is computed over a deterministic BINARY canonical encoding
of ``signed_fields`` (NOT over the JSON text), so JSON key order and
whitespace are irrelevant and the same bytes can be produced by Python
and by ESP32 firmware.

Canonical binary encoding (``GNXPKT1``)
---------------------------------------
All integers are big-endian. Strings are u16-length-prefixed UTF-8.
Optional fields are a u8 presence flag (0/1) followed by the value when
present. Floating point is IEEE-754 binary64 big-endian; NaN and
infinities are rejected on encode and decode.

Header: ASCII ``GNXPKT1`` (7 bytes).

Field order (fixed, no tags — order is the schema):

1. protocol_version        str
2. packet_id               str
3. device_id               str
4. zone_id                 str
5. observed_at_ms          i64  (Unix epoch milliseconds, UTC)
6. boot_id                 str  (session/boot identifier)
7. sequence_no             u64
8. certificate_id          str
9. signature_algorithm     str
10. message_type           str
11. measurements           u32 count, then per entry:
      - sensor_instance_id   str
      - sensor_type          str
      - channel              opt-str
      - raw_value            opt-f64
      - value                opt-f64
      - unit                 opt-str
      - calibration_version  opt-str
12. device_health          battery_voltage opt-f64,
                           supply_current opt-f64,
                           restart_count opt-u64,
                           sensor_read_error opt-u8,
                           sd_status opt-str

Limits: each string <= 256 bytes UTF-8, <= 64 measurements, canonical
payload <= 8192 bytes, whole JSON envelope <= 16384 bytes.

Gateway metadata (``received_at``, ``rssi_dbm``, ``snr_db``,
``retry_count``, ``gateway_id``) is receiver-generated, is NOT signed,
and must never be trusted as device claims. A device timestamp
(``observed_at``) is device-claimed and is authenticated but still only
freshness-checked by the deterministic gate.

Duplicate JSON object keys are rejected. Unknown top-level keys are
rejected. ``signature`` itself is never part of the signed bytes.
"""

from __future__ import annotations

import json
import math
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

PROTOCOL_VERSION = "c4pkt/1"
ENVELOPE_VERSION = "c4pkt/1"
SUPPORTED_SIGNATURE_ALGORITHM = "ECDSA-P256-SHA256"
CANONICAL_MAGIC = b"GNXPKT1"
CERTIFICATE_ID_PREFIX = "sha256:"

MAX_STRING_BYTES = 256
MAX_MEASUREMENTS = 64
MAX_CANONICAL_BYTES = 8192
MAX_ENVELOPE_BYTES = 16384
MAX_SEQUENCE_NO = (1 << 64) - 1

_REQUIRED_FIELD_KEYS = {
    "protocol_version",
    "packet_id",
    "device_id",
    "zone_id",
    "observed_at_ms",
    "boot_id",
    "sequence_no",
    "certificate_id",
    "signature_algorithm",
    "message_type",
    "measurements",
    "device_health",
}
_ALLOWED_FIELD_KEYS = _REQUIRED_FIELD_KEYS

_MEASUREMENT_KEYS = {
    "sensor_instance_id",
    "sensor_type",
    "channel",
    "raw_value",
    "value",
    "unit",
    "calibration_version",
}
_HEALTH_KEYS = {
    "battery_voltage",
    "supply_current",
    "restart_count",
    "sensor_read_error",
    "sd_status",
}


class PacketFormatError(ValueError):
    """Raised when an envelope or canonical payload is malformed."""


@dataclass(frozen=True)
class GatewayMetadata:
    """Receiver-generated metadata. Never signed, never device-trusted."""

    received_at: datetime | None = None
    rssi_dbm: float | None = None
    snr_db: float | None = None
    retry_count: int | None = None
    gateway_id: str | None = None


@dataclass(frozen=True)
class SignedPacket:
    """Parsed signed packet: authenticated fields + signature + metadata."""

    fields: dict[str, Any]
    signature_b64: str
    certificate_id: str
    gateway: GatewayMetadata = field(default_factory=GatewayMetadata)
    canonical_bytes: bytes = b""

    # Convenience accessors for authenticated fields.
    @property
    def packet_id(self) -> str:
        return self.fields["packet_id"]

    @property
    def device_id(self) -> str:
        return self.fields["device_id"]

    @property
    def zone_id(self) -> str:
        return self.fields["zone_id"]

    @property
    def observed_at(self) -> datetime:
        return datetime.fromtimestamp(
            self.fields["observed_at_ms"] / 1000, tz=UTC
        )

    @property
    def boot_id(self) -> str:
        return self.fields["boot_id"]

    @property
    def sequence_no(self) -> int:
        return self.fields["sequence_no"]


# ---------------------------------------------------------------------------
# Low-level binary primitives
# ---------------------------------------------------------------------------


def _u8(buf: bytearray, value: int) -> None:
    buf += struct.pack(">B", value)


def _u32(buf: bytearray, value: int) -> None:
    buf += struct.pack(">I", value)


def _u64(buf: bytearray, value: int) -> None:
    buf += struct.pack(">Q", value)


def _i64(buf: bytearray, value: int) -> None:
    buf += struct.pack(">q", value)


def _f64(buf: bytearray, value: float) -> None:
    if not math.isfinite(value):
        raise PacketFormatError("non-finite float is not allowed")
    buf += struct.pack(">d", float(value))


def _str(buf: bytearray, value: str) -> None:
    data = value.encode("utf-8")
    if len(data) > MAX_STRING_BYTES:
        raise PacketFormatError("string exceeds maximum length")
    _u16(buf, len(data))
    buf += data


def _u16(buf: bytearray, value: int) -> None:
    buf += struct.pack(">H", value)


def _opt_u8_flag(buf: bytearray, present: bool) -> None:
    _u8(buf, 1 if present else 0)


# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _require_str(fields: dict[str, Any], key: str) -> str:
    value = fields.get(key)
    if not isinstance(value, str) or not value:
        raise PacketFormatError(f"missing or invalid field: {key}")
    return value


def _require_u64(fields: dict[str, Any], key: str) -> int:
    value = fields.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise PacketFormatError(f"missing or invalid field: {key}")
    if not (0 <= value <= MAX_SEQUENCE_NO):
        raise PacketFormatError(f"field out of range: {key}")
    return value


def _opt_f64(fields: dict[str, Any], key: str) -> float | None:
    value = fields.get(key)
    if value is None:
        return None
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise PacketFormatError(f"invalid numeric field: {key}")
    value = float(value)
    if not math.isfinite(value):
        raise PacketFormatError(f"non-finite value in field: {key}")
    return value


def _opt_str(fields: dict[str, Any], key: str) -> str | None:
    value = fields.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise PacketFormatError(f"invalid string field: {key}")
    return value


def _validate_measurements(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        raise PacketFormatError("measurements must be a list")
    if len(raw) > MAX_MEASUREMENTS:
        raise PacketFormatError("too many measurements")
    out: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise PacketFormatError("measurement entry must be an object")
        unknown = set(entry) - _MEASUREMENT_KEYS
        if unknown:
            raise PacketFormatError(f"unknown measurement keys: {sorted(unknown)}")
        inst = entry.get("sensor_instance_id")
        stype = entry.get("sensor_type")
        if not isinstance(inst, str) or not inst:
            raise PacketFormatError("measurement missing sensor_instance_id")
        if not isinstance(stype, str) or not stype:
            raise PacketFormatError("measurement missing sensor_type")
        if entry.get("raw_value") is None and entry.get("value") is None:
            raise PacketFormatError("measurement missing value")
        _opt_f64(entry, "raw_value")
        _opt_f64(entry, "value")
        out.append(
            {
                "sensor_instance_id": inst,
                "sensor_type": stype,
                "channel": _opt_str(entry, "channel"),
                "raw_value": _opt_f64(entry, "raw_value"),
                "value": _opt_f64(entry, "value"),
                "unit": _opt_str(entry, "unit"),
                "calibration_version": _opt_str(entry, "calibration_version"),
            }
        )
    return out


def _validate_device_health(raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise PacketFormatError("device_health must be an object")
    unknown = set(raw) - _HEALTH_KEYS
    if unknown:
        raise PacketFormatError(f"unknown device_health keys: {sorted(unknown)}")
    restart = raw.get("restart_count")
    if restart is not None and (
        not isinstance(restart, int) or isinstance(restart, bool) or restart < 0
    ):
        raise PacketFormatError("invalid restart_count")
    err = raw.get("sensor_read_error")
    if err is not None and not isinstance(err, bool):
        raise PacketFormatError("invalid sensor_read_error")
    return {
        "battery_voltage": _opt_f64(raw, "battery_voltage"),
        "supply_current": _opt_f64(raw, "supply_current"),
        "restart_count": restart,
        "sensor_read_error": err,
        "sd_status": _opt_str(raw, "sd_status"),
    }


def validate_signed_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize the signed_fields object.

    Returns a normalized dict guaranteed encodable by
    ``encode_signed_fields``. Raises PacketFormatError on any violation.
    """
    if not isinstance(fields, dict):
        raise PacketFormatError("signed_fields must be an object")
    unknown = set(fields) - _ALLOWED_FIELD_KEYS
    if unknown:
        raise PacketFormatError(f"unknown signed_fields keys: {sorted(unknown)}")
    missing = _REQUIRED_FIELD_KEYS - set(fields)
    if missing:
        raise PacketFormatError(f"missing signed_fields keys: {sorted(missing)}")

    if fields["protocol_version"] != PROTOCOL_VERSION:
        raise PacketFormatError("unsupported protocol_version")
    if fields["signature_algorithm"] != SUPPORTED_SIGNATURE_ALGORITHM:
        raise PacketFormatError("unsupported signature_algorithm")
    if fields["message_type"] != "TELEMETRY":
        raise PacketFormatError("unsupported message_type")

    observed_ms = fields["observed_at_ms"]
    if not isinstance(observed_ms, int) or isinstance(observed_ms, bool):
        raise PacketFormatError("observed_at_ms must be an integer")
    # Plausibility bounds: 2000-01-01 .. 2100-01-01 in epoch ms.
    if not (946_684_800_000 <= observed_ms <= 4_102_444_800_000):
        raise PacketFormatError("observed_at_ms out of plausible range")

    cert_id = _require_str(fields, "certificate_id")
    if not cert_id.startswith(CERTIFICATE_ID_PREFIX) or len(cert_id) != len(
        CERTIFICATE_ID_PREFIX
    ) + 64:
        raise PacketFormatError("certificate_id must be 'sha256:' + 64 hex chars")
    try:
        int(cert_id[len(CERTIFICATE_ID_PREFIX):], 16)
    except ValueError as exc:
        raise PacketFormatError("certificate_id is not hex") from exc

    normalized = {
        "protocol_version": PROTOCOL_VERSION,
        "packet_id": _require_str(fields, "packet_id"),
        "device_id": _require_str(fields, "device_id"),
        "zone_id": _require_str(fields, "zone_id"),
        "observed_at_ms": observed_ms,
        "boot_id": _require_str(fields, "boot_id"),
        "sequence_no": _require_u64(fields, "sequence_no"),
        "certificate_id": cert_id.lower(),
        "signature_algorithm": SUPPORTED_SIGNATURE_ALGORITHM,
        "message_type": "TELEMETRY",
        "measurements": _validate_measurements(fields["measurements"]),
        "device_health": _validate_device_health(fields["device_health"]),
    }
    return normalized


# ---------------------------------------------------------------------------
# Canonical binary encoding / decoding
# ---------------------------------------------------------------------------


def encode_signed_fields(fields: dict[str, Any]) -> bytes:
    """Encode validated signed_fields to canonical GNXPKT1 bytes."""
    f = validate_signed_fields(fields)
    buf = bytearray()
    buf += CANONICAL_MAGIC

    _str(buf, f["protocol_version"])
    _str(buf, f["packet_id"])
    _str(buf, f["device_id"])
    _str(buf, f["zone_id"])
    _i64(buf, f["observed_at_ms"])
    _str(buf, f["boot_id"])
    _u64(buf, f["sequence_no"])
    _str(buf, f["certificate_id"])
    _str(buf, f["signature_algorithm"])
    _str(buf, f["message_type"])

    measurements = f["measurements"]
    _u32(buf, len(measurements))
    for m in measurements:
        _str(buf, m["sensor_instance_id"])
        _str(buf, m["sensor_type"])
        _opt_u8_flag(buf, m["channel"] is not None)
        if m["channel"] is not None:
            _str(buf, m["channel"])
        _opt_u8_flag(buf, m["raw_value"] is not None)
        if m["raw_value"] is not None:
            _f64(buf, m["raw_value"])
        _opt_u8_flag(buf, m["value"] is not None)
        if m["value"] is not None:
            _f64(buf, m["value"])
        _opt_u8_flag(buf, m["unit"] is not None)
        if m["unit"] is not None:
            _str(buf, m["unit"])
        _opt_u8_flag(buf, m["calibration_version"] is not None)
        if m["calibration_version"] is not None:
            _str(buf, m["calibration_version"])

    h = f["device_health"]
    _opt_u8_flag(buf, h["battery_voltage"] is not None)
    if h["battery_voltage"] is not None:
        _f64(buf, h["battery_voltage"])
    _opt_u8_flag(buf, h["supply_current"] is not None)
    if h["supply_current"] is not None:
        _f64(buf, h["supply_current"])
    _opt_u8_flag(buf, h["restart_count"] is not None)
    if h["restart_count"] is not None:
        _u64(buf, h["restart_count"])
    _opt_u8_flag(buf, h["sensor_read_error"] is not None)
    if h["sensor_read_error"] is not None:
        _u8(buf, 1 if h["sensor_read_error"] else 0)
    _opt_u8_flag(buf, h["sd_status"] is not None)
    if h["sd_status"] is not None:
        _str(buf, h["sd_status"])

    if len(buf) > MAX_CANONICAL_BYTES:
        raise PacketFormatError("canonical payload exceeds maximum size")
    return bytes(buf)


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise PacketFormatError("truncated canonical payload")
        out = self.data[self.pos : self.pos + n]
        self.pos += n
        return out

    def u8(self) -> int:
        return self.take(1)[0]

    def u16(self) -> int:
        return struct.unpack(">H", self.take(2))[0]

    def u32(self) -> int:
        return struct.unpack(">I", self.take(4))[0]

    def u64(self) -> int:
        return struct.unpack(">Q", self.take(8))[0]

    def i64(self) -> int:
        return struct.unpack(">q", self.take(8))[0]

    def f64(self) -> float:
        value = struct.unpack(">d", self.take(8))[0]
        if not math.isfinite(value):
            raise PacketFormatError("non-finite float in canonical payload")
        return value

    def string(self) -> str:
        length = self.u16()
        if length > MAX_STRING_BYTES:
            raise PacketFormatError("string exceeds maximum length")
        raw = self.take(length)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PacketFormatError("invalid UTF-8 in canonical payload") from exc

    def opt_flag(self) -> bool:
        flag = self.u8()
        if flag not in (0, 1):
            raise PacketFormatError("invalid optional-field flag")
        return bool(flag)


def decode_signed_fields(data: bytes) -> dict[str, Any]:
    """Decode GNXPKT1 canonical bytes back to a normalized fields dict."""
    if not isinstance(data, (bytes, bytearray)):
        raise PacketFormatError("canonical payload must be bytes")
    if len(data) > MAX_CANONICAL_BYTES:
        raise PacketFormatError("canonical payload exceeds maximum size")
    r = _Reader(bytes(data))
    if r.take(len(CANONICAL_MAGIC)) != CANONICAL_MAGIC:
        raise PacketFormatError("bad canonical magic")

    fields: dict[str, Any] = {
        "protocol_version": r.string(),
        "packet_id": r.string(),
        "device_id": r.string(),
        "zone_id": r.string(),
        "observed_at_ms": r.i64(),
        "boot_id": r.string(),
        "sequence_no": r.u64(),
        "certificate_id": r.string(),
        "signature_algorithm": r.string(),
        "message_type": r.string(),
    }

    count = r.u32()
    if count > MAX_MEASUREMENTS:
        raise PacketFormatError("too many measurements")
    measurements: list[dict[str, Any]] = []
    for _ in range(count):
        entry: dict[str, Any] = {
            "sensor_instance_id": r.string(),
            "sensor_type": r.string(),
        }
        if r.opt_flag():
            entry["channel"] = r.string()
        else:
            entry["channel"] = None
        if r.opt_flag():
            entry["raw_value"] = r.f64()
        else:
            entry["raw_value"] = None
        if r.opt_flag():
            entry["value"] = r.f64()
        else:
            entry["value"] = None
        if r.opt_flag():
            entry["unit"] = r.string()
        else:
            entry["unit"] = None
        if r.opt_flag():
            entry["calibration_version"] = r.string()
        else:
            entry["calibration_version"] = None
        measurements.append(entry)
    fields["measurements"] = measurements

    health: dict[str, Any] = {}
    health["battery_voltage"] = r.f64() if r.opt_flag() else None
    health["supply_current"] = r.f64() if r.opt_flag() else None
    health["restart_count"] = r.u64() if r.opt_flag() else None
    health["sensor_read_error"] = (
        (r.u8() == 1) if r.opt_flag() else None
    )
    health["sd_status"] = r.string() if r.opt_flag() else None
    fields["device_health"] = health

    if r.pos != len(r.data):
        raise PacketFormatError("trailing bytes in canonical payload")

    return validate_signed_fields(fields)


# ---------------------------------------------------------------------------
# JSON envelope parsing (strict)
# ---------------------------------------------------------------------------


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise PacketFormatError(f"duplicate JSON key: {key}")
        out[key] = value
    return out


def _reject_constant(value: str) -> None:
    raise PacketFormatError(f"non-finite JSON constant: {value}")


def _parse_iso_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise PacketFormatError("gateway timestamps must be ISO-8601 strings")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise PacketFormatError("invalid gateway timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PacketFormatError("gateway timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


def _parse_gateway(raw: Any) -> GatewayMetadata:
    if raw is None:
        return GatewayMetadata()
    if not isinstance(raw, dict):
        raise PacketFormatError("gateway must be an object")
    allowed = {"received_at", "rssi_dbm", "snr_db", "retry_count", "gateway_id"}
    unknown = set(raw) - allowed
    if unknown:
        raise PacketFormatError(f"unknown gateway keys: {sorted(unknown)}")

    rssi = raw.get("rssi_dbm")
    if rssi is not None and (
        not isinstance(rssi, (int, float)) or isinstance(rssi, bool)
    ):
        raise PacketFormatError("invalid rssi_dbm")
    snr = raw.get("snr_db")
    if snr is not None and (
        not isinstance(snr, (int, float)) or isinstance(snr, bool)
    ):
        raise PacketFormatError("invalid snr_db")
    retry = raw.get("retry_count")
    if retry is not None and (
        not isinstance(retry, int) or isinstance(retry, bool) or retry < 0
    ):
        raise PacketFormatError("invalid retry_count")
    gid = raw.get("gateway_id")
    if gid is not None and not isinstance(gid, str):
        raise PacketFormatError("invalid gateway_id")

    return GatewayMetadata(
        received_at=_parse_iso_datetime(raw.get("received_at")),
        rssi_dbm=None if rssi is None else float(rssi),
        snr_db=None if snr is None else float(snr),
        retry_count=retry,
        gateway_id=gid,
    )


def parse_envelope(raw: bytes | str | dict[str, Any]) -> SignedPacket:
    """Parse a wire envelope into a SignedPacket.

    Accepts raw bytes/str (JSON) or an already-decoded dict. All parsing is
    strict: duplicate keys, unknown keys, oversize payloads, non-finite
    numbers and malformed fields are rejected with PacketFormatError.
    """
    if isinstance(raw, dict):
        envelope = raw
    else:
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        if not isinstance(raw, (bytes, bytearray)):
            raise PacketFormatError("envelope must be bytes, str or dict")
        if len(raw) > MAX_ENVELOPE_BYTES:
            raise PacketFormatError("envelope exceeds maximum size")
        try:
            text = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise PacketFormatError("envelope is not valid UTF-8") from exc
        try:
            envelope = json.loads(
                text,
                object_pairs_hook=_no_duplicate_keys,
                parse_constant=_reject_constant,
            )
        except PacketFormatError:
            raise
        except json.JSONDecodeError as exc:
            raise PacketFormatError(f"invalid JSON envelope: {exc}") from exc

    if not isinstance(envelope, dict):
        raise PacketFormatError("envelope must be a JSON object")

    allowed_top = {
        "envelope_version",
        "signature_algorithm",
        "certificate_id",
        "signature",
        "signed_fields",
        "gateway",
    }
    unknown = set(envelope) - allowed_top
    if unknown:
        raise PacketFormatError(f"unknown envelope keys: {sorted(unknown)}")
    missing = {"envelope_version", "signature_algorithm", "certificate_id",
               "signature", "signed_fields"} - set(envelope)
    if missing:
        raise PacketFormatError(f"missing envelope keys: {sorted(missing)}")

    if envelope["envelope_version"] != ENVELOPE_VERSION:
        raise PacketFormatError("unsupported envelope_version")
    if envelope["signature_algorithm"] != SUPPORTED_SIGNATURE_ALGORITHM:
        raise PacketFormatError("unsupported signature_algorithm")

    signature = envelope["signature"]
    if not isinstance(signature, str) or not signature:
        raise PacketFormatError("signature must be a non-empty base64 string")

    fields = validate_signed_fields(envelope["signed_fields"])
    canonical = encode_signed_fields(fields)

    # The authenticated signature_algorithm inside signed_fields must match
    # the transport-level hint.
    if fields["signature_algorithm"] != envelope["signature_algorithm"]:
        raise PacketFormatError("signature_algorithm mismatch")
    if fields["certificate_id"] != envelope["certificate_id"]:
        raise PacketFormatError("certificate_id mismatch")

    gateway = _parse_gateway(envelope.get("gateway"))

    return SignedPacket(
        fields=fields,
        signature_b64=signature,
        certificate_id=envelope["certificate_id"],
        gateway=gateway,
        canonical_bytes=canonical,
    )


def build_envelope(
    fields: dict[str, Any],
    signature_b64: str,
    *,
    gateway: GatewayMetadata | None = None,
) -> dict[str, Any]:
    """Build a wire envelope dict from signed fields + signature."""
    normalized = validate_signed_fields(fields)
    return {
        "envelope_version": ENVELOPE_VERSION,
        "signature_algorithm": SUPPORTED_SIGNATURE_ALGORITHM,
        "certificate_id": normalized["certificate_id"],
        "signature": signature_b64,
        "signed_fields": normalized,
        "gateway": {
            "received_at": (
                gateway.received_at.isoformat() if gateway and gateway.received_at else None
            ),
            "rssi_dbm": gateway.rssi_dbm if gateway else None,
            "snr_db": gateway.snr_db if gateway else None,
            "retry_count": gateway.retry_count if gateway else None,
            "gateway_id": gateway.gateway_id if gateway else None,
        },
    }
