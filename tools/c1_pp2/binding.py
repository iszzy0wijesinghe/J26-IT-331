"""C1 shadow input checks. Never mutate accepted packets or issue acknowledgements."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def numeric(value):
    return type(value) in (int, float) and isfinite(value)


def vwc_percent(value, unit, *, quantity, calibration, approved_version):
    """Cross-check an approved engineering value upstream of signed ACCEPT."""
    require(quantity == "VWC", "UNVERIFIED_QUANTITY")
    require(
        isinstance(calibration, str)
        and calibration.strip()
        and calibration == approved_version,
        "CALIBRATION_MISMATCH",
    )
    require(numeric(value), "MISSING_OR_INVALID_VALUE")
    require(unit in ("fraction", "%"), "UNKNOWN_UNIT")
    require(0 <= value <= (1 if unit == "fraction" else 100), "OUTSIDE_VWC_DOMAIN")
    return float(value * 100 if unit == "fraction" else value)


@dataclass(frozen=True, kw_only=True)
class Approval:
    reference: str
    known_at: datetime
    origin: str
    run_id: str | None
    zone: str
    device: str
    sensor: str
    calibration: str
    quantity: str
    percent_range: tuple[float, float]
    voltage_range: tuple[float, float]
    voltage_unit: str
    model_voltage_unit: str
    mapping_reference: str
    topology_reference: str
    expected_peer_interval_s: int
    rain_quantity: str
    gauge: tuple[str, str, str]
    peers: tuple[tuple[str, str, str], ...]


def within(x, limits, code):
    lo, hi = limits
    require(all(numeric(v) for v in (lo, hi, x)) and lo < hi and lo <= x <= hi, code)


def validate_target(profile, packet, entry, cutoff):
    require(profile.origin in ("SIMULATED", "PHYSICAL_DEMO"), "ORIGIN")
    require(
        all(
            isinstance(v, str) and v.strip()
            for v in (
                profile.reference,
                profile.mapping_reference,
                profile.topology_reference,
                profile.zone,
                profile.device,
                profile.sensor,
                profile.calibration,
            )
        ),
        "UNBOUND",
    )
    require(
        profile.known_at.utcoffset() is not None
        and cutoff.utcoffset() is not None
        and profile.known_at <= cutoff,
        "REGISTRY_NOT_VISIBLE",
    )
    require(
        (
            packet.zone_id,
            packet.device_id,
            packet.source_origin.value,
            packet.test_run_id,
            entry.sensor_instance_id,
        )
        == (
            profile.zone,
            profile.device,
            profile.origin,
            profile.run_id,
            profile.sensor,
        ),
        "SCOPE",
    )
    require(
        profile.origin != "SIMULATED" or bool((profile.run_id or "").strip()), "RUN_ID"
    )
    require(entry.sensor_type.upper() == "SOIL_MOISTURE", "UNSUPPORTED_TARGET")
    require(entry.unit == "%", "NEEDS_UPSTREAM_NORMALIZATION")
    pct = vwc_percent(
        entry.value,
        entry.unit,
        quantity=profile.quantity,
        calibration=entry.calibration_version,
        approved_version=profile.calibration,
    )
    within(pct, profile.percent_range, "OUTSIDE_APPROVED_RANGE")
    require(packet.device_health.sensor_read_error is not True, "READ_ERROR")
    require(
        profile.voltage_unit in ("V", "mV")
        and profile.model_voltage_unit in ("V", "mV"),
        "VOLTAGE_UNIT",
    )
    within(packet.device_health.battery_voltage, profile.voltage_range, "BATTERY_RANGE")
    require(profile.rain_quantity == "INTERVAL_DEPTH_MM", "RAIN_SEMANTICS")
    require(
        len(set(profile.peers)) >= 2
        and len(profile.peers) == len(set(profile.peers))
        and all(
            len(t) == 3 and all(isinstance(v, str) and v.strip() for v in t)
            for t in (*profile.peers, profile.gauge)
        ),
        "UNBOUND_CONTEXT",
    )
    require(
        type(profile.expected_peer_interval_s) is int
        and profile.expected_peer_interval_s > 0,
        "INTERVAL",
    )
    return pct


def shadow(profile, plan, observation_id, pinned_digest, adapter):
    """For an already authenticated Core plan, with independently retained pin."""
    from components.c1_credibility import assessment_persistence as ap
    from components.c1_credibility import context_provider as cp
    from components.c1_credibility import handoff_processor as hp
    from components.c1_credibility.runtime_features import assemble_runtime_features

    require(bool(pinned_digest) and ap.plan_digest(plan) == pinned_digest, "PLAN_PIN")
    packet = plan.target.packet
    readings = hp.prepare_observations(packet)
    matches = [
        (r, m)
        for r, m in zip(readings, packet.measurements, strict=True)
        if r.observation.observation_id == observation_id
    ]
    require(len(matches) == 1, "OBSERVATION")
    reading, entry = matches[0]
    validate_target(profile, packet, entry, plan.as_of)
    routes = [r for r in plan.routes if r.observation_id == observation_id]
    require(
        len(routes) == 1 and routes[0].reference == profile.topology_reference, "ROUTE"
    )
    route = routes[0]
    require(route.known_at <= plan.as_of, "ROUTE_NOT_VISIBLE")

    def key(s):
        return s.device_id, s.sensor_instance_id, s.calibration_version

    require(
        set(map(key, route.topology.neighbours)) == set(profile.peers)
        and key(route.rain_stream) == profile.gauge
        and route.topology.interval.total_seconds() == profile.expected_peer_interval_s,
        "TOPOLOGY",
    )
    vm = route.voltage_mapping
    require(
        vm
        and (vm.packet_unit, vm.model_unit, vm.reference)
        == (
            profile.voltage_unit,
            profile.model_voltage_unit,
            profile.mapping_reference,
        ),
        "VOLTAGE_MAP",
    )
    ctx = cp.prepare_context(plan, reading)
    require(ctx is not None, "NO_CONTEXT")
    row = assemble_runtime_features(
        packet=packet,
        observation=reading.observation,
        available_at=plan.target.available_at,
        as_of=plan.as_of,
        **{
            k: getattr(ctx, k)
            for k in hp.Context.__annotations__
            if k != "assessment_id"
        },
    )
    return row, adapter.predict(row) if row.ready else None
