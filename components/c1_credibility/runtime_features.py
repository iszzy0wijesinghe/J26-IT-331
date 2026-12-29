"""C1 V2 as-of assembly. No DB access, model loading or evidence publication.

Only call from an eligible C4 delivery or a provenance-preserving offline replay.
The caller supplies Core-resolved per-measurement identity, C4 availability time,
approved topology, gauge, voltage mapping, and eligible context as of the cutoff.
No packet field alone proves acceptance. Do not pass the packet receipt ID as a
substitute for a sensor observation ID. All moisture context is in percentage points.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from math import isfinite

from components.c1_credibility.feature_schema import FEATURE_NAMES, C1FeatureRow, validate_manifest
from components.c1_credibility.neighbour_features import (
    MIN_FRESH,
    NeighbourFeatures,
    NeighbourTopology,
    build_neighbour_features,
)
from components.c1_credibility.rainfall_features import (
    RainfallFeatures,
    RainInterval,
    RainStream,
    build_rainfall_features,
)
from components.c1_credibility.temporal_features import (
    MoistureSlot,
    MoistureStream,
    TemporalFeatures,
    build_temporal_features,
)
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.enums import C1ContextStatus


def _utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("Expected timezone-aware timestamps")
    return value.astimezone(UTC)


@dataclass(frozen=True, slots=True, kw_only=True)
class VoltageMapping:
    """Trusted configuration external to the packet, never inferred from magnitude.

    A reference identifies the reviewed mapping of this device's battery field
    to the training quantity and both units. Tests use a simulated mapping only.
    """

    zone_id: str
    device_id: str
    source_origin: str
    packet_unit: str
    model_unit: str
    reference: str

    def __post_init__(self) -> None:
        for value in (self.zone_id, self.device_id, self.source_origin, self.reference):
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Voltage mapping needs a nonblank scope and reference")
        if self.packet_unit not in ("V", "mV") or self.model_unit not in ("V", "mV"):
            raise ValueError("Explicit packet and model units must each be V or mV")


def extract_device_voltage(
    packet: TelemetryPacket, mapping: VoltageMapping | None
) -> tuple[float | None, str | None]:
    """Map only battery_voltage. No fallback to current, extra metrics or history."""
    if mapping is not None and (mapping.zone_id, mapping.device_id, mapping.source_origin) != (
        packet.zone_id,
        packet.device_id,
        packet.source_origin.value,
    ):
        raise ValueError("Voltage mapping scope mismatch")
    raw = packet.device_health.battery_voltage
    if raw is None:
        return None, "VOLTAGE_MISSING"
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, "VOLTAGE_INVALID"
    try:
        value = float(raw)
    except OverflowError:
        return None, "VOLTAGE_INVALID"
    if not isfinite(value) or value < 0:
        return None, "VOLTAGE_INVALID"
    if mapping is None:
        return None, "VOLTAGE_MAPPING_UNCONFIRMED"
    if mapping.packet_unit != mapping.model_unit:
        value = value / 1000 if mapping.packet_unit == "mV" else value * 1000
    if not isfinite(value):
        return None, "VOLTAGE_INVALID"
    return value, None


def _target(
    packet: TelemetryPacket, obs: SensorObservation, available: datetime, cutoff: datetime
) -> tuple[MoistureSlot, str | None]:
    for field in (
        "packet_id",
        "zone_id",
        "device_id",
        "source_origin",
        "test_run_id",
        "correlation_id",
    ):
        if getattr(obs, field) != getattr(packet, field):
            raise ValueError(f"Observation/packet mismatch: {field}")
    now = _utc(obs.observed_at)
    received = _utc(obs.received_at)
    if now != _utc(packet.observed_at) or received != _utc(packet.received_at):
        raise ValueError("Observation/packet timestamp mismatch")
    if not now <= received <= available <= cutoff:
        raise ValueError("Expected observation <= receipt <= eligibility <= decision")
    matches = [m for m in packet.measurements if m.sensor_instance_id == obs.sensor_instance_id]
    if len(matches) != 1:
        raise ValueError("Expected exactly one matching packet measurement")
    entry = matches[0]
    if entry.sensor_type.upper() != "SOIL_MOISTURE":
        raise ValueError("Expected soil moisture")
    for field in ("raw_value", "value", "unit", "calibration_version"):
        if getattr(obs, field) != getattr(entry, field):
            raise ValueError(f"Measurement/observation mismatch: {field}")
    stream = MoistureStream(
        zone_id=obs.zone_id,
        device_id=obs.device_id,
        sensor_instance_id=obs.sensor_instance_id,
        source_origin=obs.source_origin.value,
        test_run_id=obs.test_run_id,
        calibration_version=obs.calibration_version,
    )
    reason = None
    if obs.value is None:
        reason = "TARGET_VALUE_UNAVAILABLE"
    elif obs.unit != "%":
        reason = "TARGET_UNIT_UNCONFIRMED"
    return MoistureSlot(
        stream=stream,
        observed_at=now,
        available_at=available,
        value_pct=obs.value if reason is None else None,
    ), reason


def _merge(*groups: Mapping[str, float | int | None]) -> C1FeatureRow:
    fields: dict[str, float | int | None] = {}
    for group in groups:
        if fields.keys() & group.keys():
            raise ValueError("Duplicate C1 feature ownership")
        fields.update(group)
    # Strict schema rejects missing keys and any extra metadata, identifiers or labels.
    return C1FeatureRow(fields)


@dataclass(frozen=True, slots=True)
class RuntimeFeatures:
    """Diagnostic snapshot. Consume model_vector() only after all eligibility checks."""

    observation_id: str
    correlation_id: str | None
    test_run_id: str | None
    voltage_reference: str | None
    context_status: C1ContextStatus
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    temporal: TemporalFeatures
    rainfall: RainfallFeatures
    neighbours: NeighbourFeatures
    _row: C1FeatureRow

    @property
    def missing(self) -> tuple[str, ...]:
        return self._row.missing

    @property
    def reason_codes(self) -> tuple[str, ...]:
        return self.blockers + self.warnings

    @property
    def ready(self) -> bool:
        return (
            not self.blockers
            and not self.missing
            and self.context_status in (C1ContextStatus.COMPLETE, C1ContextStatus.PARTIAL)
        )

    def model_vector(self) -> tuple[float, ...]:
        if not self.ready:
            raise ValueError("C1 inference blocked: " + ", ".join(self.blockers + self.missing))
        return self._row.model_vector()

    def diagnostics(self) -> dict[str, float | int | None]:
        """Copy for inspection, never use as a substitute for the guarded vector."""
        return dict(zip(FEATURE_NAMES, self._row.values, strict=True))


def assemble_runtime_features(
    *,
    packet: TelemetryPacket,
    observation: SensorObservation,
    available_at: datetime,
    as_of: datetime,
    topology: NeighbourTopology,
    moisture_history: Iterable[MoistureSlot],
    current_neighbours: Iterable[MoistureSlot],
    rain_stream: RainStream,
    rainfall_history: Iterable[RainInterval],
    voltage_mapping: VoltageMapping | None,
    manifest: Mapping[str, object],
) -> RuntimeFeatures:
    """Validate binding and manifest, then build all groups using a single cutoff.

    Binding, manifest and duplicate errors raise. Missing data yields diagnostics.
    PARTIAL can score with two usable peers. Uncertain rain recency is retained
    numerically for V2 parity but blocks scoring until a policy is approved.
    """
    validate_manifest(manifest)
    cutoff = _utc(as_of)
    target, target_reason = _target(packet, observation, _utc(available_at), cutoff)
    scope = target.stream
    if topology.target != scope:
        raise ValueError("Wrong topology for target")
    if (rain_stream.zone_id, rain_stream.source_origin, rain_stream.test_run_id) != (
        scope.zone_id,
        scope.source_origin,
        scope.test_run_id,
    ):
        raise ValueError("Rain stream provenance mismatch")
    voltage, voltage_reason = extract_device_voltage(packet, voltage_mapping)
    history = tuple(moisture_history)
    temporal = build_temporal_features(target, history, as_of=cutoff)
    rain = build_rainfall_features(
        rain_stream, rainfall_history, target_at=target.observed_at, as_of=cutoff
    )
    peers = build_neighbour_features(
        target, current_neighbours, history, topology=topology, as_of=cutoff
    )
    row = _merge(
        temporal.as_features(), rain.as_features(), peers.as_features(), {"device_voltage": voltage}
    )
    blockers = [code for code in (target_reason, voltage_reason) if code is not None]
    warnings: list[str] = []
    if not temporal.history_sufficient:
        blockers.append("HISTORY_TOO_SHORT")
    if temporal.baseline_mean is None:
        blockers.append("BASELINE_UNAVAILABLE")
    if temporal.elapsed_seconds is None:
        blockers.append("PREVIOUS_READING_MISSING")
    if not rain.rain_available:
        blockers.append("RAIN_1H_INCOMPLETE")
    if not rain.windows_complete:
        blockers.append("RAIN_3H_INCOMPLETE")
    if rain.recency_uncertain:
        blockers.append("RAIN_RECENCY_UNCERTAIN")
    if peers.n_neighbours_fresh < MIN_FRESH:
        blockers.append("TOO_FEW_FRESH_NEIGHBOURS")
    if peers.n_with_change < 2:
        blockers.append("TOO_FEW_NEIGHBOUR_CHANGES")
    if peers.stale:
        warnings.append("STALE_NEIGHBOURS")
    if peers.insufficient_history:
        warnings.append("NEIGHBOUR_HISTORY_INSUFFICIENT")
    if peers.missing:
        warnings.append("NEIGHBOUR_VALUES_MISSING")
    if peers.unavailable:
        warnings.append("NEIGHBOURS_UNAVAILABLE")
    if row.missing:
        blockers.append("FEATURES_MISSING")
    if blockers:
        # Staleness is decisive only if it explains the shortage of fresh peers.
        stale_only = (
            peers.n_neighbours_fresh < MIN_FRESH <= peers.n_neighbours_fresh + len(peers.stale)
            and not peers.insufficient_history
            and temporal.temporal_ready
            and rain.windows_complete
            and not rain.recency_uncertain
            and voltage is not None
        )
        status = (
            C1ContextStatus.STALE_CONTEXT if stale_only else C1ContextStatus.INSUFFICIENT_CONTEXT
        )
    elif warnings:
        status = C1ContextStatus.PARTIAL
    else:
        status = C1ContextStatus.COMPLETE
    return RuntimeFeatures(
        observation.observation_id,
        observation.correlation_id,
        observation.test_run_id,
        voltage_mapping.reference if voltage_mapping else None,
        status,
        tuple(blockers),
        tuple(warnings),
        temporal,
        rain,
        peers,
        row,
    )
