"""Shared behavioral inputs for runtime and research collection."""

from collections.abc import Callable
from typing import Any

from components.c4_trust.cryptographic_gate import GateResult


def extract_verified_features(
    gate: GateResult,
    extract: Callable[..., dict[str, Any]],
    *,
    operating_mode: str,
    expected_interval_seconds: float | None = None,
) -> dict[str, Any]:
    packet = gate.signed_packet

    if (
        not gate.mandatory_security_pass
        or gate.is_idempotent_duplicate
        or packet is None
    ):
        raise ValueError("New security-verified packet required")

    return extract(
        device_id=packet.device_id,
        observed_at=packet.observed_at,
        boot_id=packet.boot_id,
        packet_size_bytes=len(packet.canonical_bytes),
        operating_mode=operating_mode,
        expected_interval_seconds=expected_interval_seconds,
        rssi_dbm=packet.gateway.rssi_dbm,
        snr_db=packet.gateway.snr_db,
        retry_count=packet.gateway.retry_count,
        device_health=packet.fields.get("device_health", {}),
    )
