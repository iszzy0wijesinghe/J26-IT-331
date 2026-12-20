"""C4 telemetry adapter (component-owned).

Converts a parsed :class:`SignedPacket` — the authenticated output of
:mod:`components.c4_trust.packet_envelope` — into the shared
:class:`shared.contracts.telemetry.TelemetryPacket` contract used by
evidence publication and Core ingestion.

Trust boundaries
----------------
- ``device_id`` / ``zone_id`` inside ``signed_fields`` are *device claims*.
  They are authenticated by the signature but are only authoritative after
  the cryptographic gate compares them with server-side registry/topology
  values. This adapter therefore accepts optional ``expected_device_id`` /
  ``expected_zone`` arguments; when supplied, any mismatch is rejected.
  Callers integrating with Core MUST pass the server-authorized values —
  never values echoed back by the device.
- ``received_at`` is the *trusted gateway receipt time* and must be
  supplied by the caller (server clock). It is never read from the signed
  fields.
- ``source_origin`` is explicit deployment configuration, not a packet
  claim.
- Nothing is invented: every mapped value comes from the signed packet or
  caller-supplied trusted context. Missing required values raise
  :class:`TelemetryAdapterError`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from components.c4_trust.packet_envelope import SignedPacket
from shared.contracts.telemetry import (
    DeviceHealth,
    MeasurementEntry,
    SecurityMetadata,
    TelemetryPacket,
    TransportMetadata,
)
from shared.enums import SourceOrigin

ADAPTER_VERSION = "c4-telemetry-adapter/1.0"
TELEMETRY_SCHEMA_VERSION = "1.0"


class TelemetryAdapterError(ValueError):
    """Raised when a signed packet cannot be converted safely."""


def _require_aware(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TelemetryAdapterError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise TelemetryAdapterError(f"{field_name} must be timezone-aware")
    return value.astimezone(UTC)


def _map_measurements(raw: list[dict[str, Any]]) -> list[MeasurementEntry]:
    out: list[MeasurementEntry] = []
    for index, entry in enumerate(raw):
        try:
            out.append(
                MeasurementEntry(
                    sensor_instance_id=entry["sensor_instance_id"],
                    sensor_type=entry["sensor_type"],
                    channel=entry.get("channel"),
                    raw_value=entry.get("raw_value"),
                    value=(
                        float(entry["value"])
                        if entry.get("value") is not None
                        else None
                    ),
                    unit=entry.get("unit"),
                    calibration_version=entry.get("calibration_version"),
                )
            )
        except (KeyError, TypeError, ValidationError) as exc:
            raise TelemetryAdapterError(
                f"invalid measurement at index {index}: {exc}"
            ) from exc
    return out


def _map_device_health(raw: dict[str, Any]) -> DeviceHealth:
    try:
        return DeviceHealth(
            battery_voltage=raw.get("battery_voltage"),
            supply_current=raw.get("supply_current"),
            restart_count=raw.get("restart_count"),
            sensor_read_error=raw.get("sensor_read_error"),
            sd_status=raw.get("sd_status"),
        )
    except ValidationError as exc:
        raise TelemetryAdapterError(f"invalid device_health: {exc}") from exc


def _map_transport(gateway: Any) -> TransportMetadata:
    return TransportMetadata(
        rssi_dbm=gateway.rssi_dbm if gateway else None,
        snr_db=gateway.snr_db if gateway else None,
        retry_count=gateway.retry_count if gateway else None,
        gateway_id=gateway.gateway_id if gateway else None,
    )


def signed_packet_to_telemetry(
    packet: SignedPacket,
    *,
    received_at: datetime,
    source_origin: SourceOrigin,
    expected_device_id: str | None = None,
    expected_zone: str | None = None,
    correlation_id: str | None = None,
    test_run_id: str | None = None,
) -> TelemetryPacket:
    """Convert a verified :class:`SignedPacket` to ``TelemetryPacket``.

    Parameters
    ----------
    packet:
        Parsed signed packet (output of ``parse_envelope``). The caller is
        responsible for having run the cryptographic gate; this adapter does
        not verify signatures.
    received_at:
        Trusted gateway receipt time (server clock), timezone-aware.
    source_origin:
        Explicit deployment provenance (PHYSICAL_DEMO / SYNTHETIC /
        SIMULATED / EXTERNAL). Required — never inferred from the packet.
    expected_device_id, expected_zone:
        Optional server-authorized identity/zone. When provided, a mismatch
        with the signed claims raises :class:`TelemetryAdapterError`.
    correlation_id, test_run_id:
        Optional request/experiment context propagated to the contract.

    Raises
    ------
    TelemetryAdapterError
        On any missing, malformed or inconsistent value.
    """
    if not isinstance(packet, SignedPacket):
        raise TelemetryAdapterError("packet must be a SignedPacket")

    received_at = _require_aware(received_at, "received_at")
    observed_at = packet.observed_at  # already UTC from signed fields
    observed_at = _require_aware(observed_at, "observed_at")

    device_id = packet.device_id
    zone_id = packet.zone_id
    if not device_id or not zone_id:
        raise TelemetryAdapterError("packet missing device_id or zone_id")
    if expected_device_id is not None and device_id != expected_device_id:
        raise TelemetryAdapterError(
            f"device_id mismatch: packet claims {device_id!r}, "
            f"server expects {expected_device_id!r}"
        )
    if expected_zone is not None and zone_id != expected_zone:
        raise TelemetryAdapterError(
            f"zone_id mismatch: packet claims {zone_id!r}, "
            f"server expects {expected_zone!r}"
        )

    fields = packet.fields
    boot_id = fields.get("boot_id")
    sequence_no = fields.get("sequence_no")
    if not isinstance(boot_id, str) or not boot_id:
        raise TelemetryAdapterError("packet missing boot_id")
    if not isinstance(sequence_no, int) or isinstance(sequence_no, bool):
        raise TelemetryAdapterError("packet missing valid sequence_no")

    measurements_raw = fields.get("measurements")
    if not isinstance(measurements_raw, list):
        raise TelemetryAdapterError("packet measurements must be a list")

    health_raw = fields.get("device_health")
    if health_raw is None:
        health_raw = {}
    if not isinstance(health_raw, dict):
        raise TelemetryAdapterError("packet device_health must be an object")

    try:
        return TelemetryPacket(
            schema_version=TELEMETRY_SCHEMA_VERSION,
            packet_id=packet.packet_id,
            device_id=device_id,
            zone_id=zone_id,
            boot_id=boot_id,
            sequence_no=sequence_no,
            observed_at=observed_at,
            received_at=received_at,
            message_type=str(fields.get("message_type") or "TELEMETRY"),
            measurements=_map_measurements(measurements_raw),
            device_health=_map_device_health(health_raw),
            transport=_map_transport(packet.gateway),
            security=SecurityMetadata(
                credential_id=packet.certificate_id,
                integrity_present=True,
                freshness_counter=sequence_no,
                session_id=boot_id,
                extra_metadata={
                    "adapter_version": ADAPTER_VERSION,
                    "signature_algorithm": fields.get("signature_algorithm"),
                },
            ),
            source_origin=source_origin,
            correlation_id=correlation_id,
            test_run_id=test_run_id,
        )
    except ValidationError as exc:
        raise TelemetryAdapterError(
            f"signed packet violates TelemetryPacket contract: {exc}"
        ) from exc
