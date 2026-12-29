"""C1 assembly tests and deterministic simulated examples. No database or model."""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from components.c1_credibility.feature_schema import FEATURE_NAMES
from components.c1_credibility.neighbour_features import NeighbourTopology
from components.c1_credibility.rainfall_features import RainInterval, RainStream
from components.c1_credibility.runtime_features import (
    VoltageMapping,
    assemble_runtime_features,
    extract_device_voltage,
)
from components.c1_credibility.temporal_features import MoistureSlot, MoistureStream
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.telemetry import SensorObservation, TelemetryPacket
from shared.enums import C1ContextStatus, C1CredibilityLabel, SourceOrigin

T = datetime(2026, 1, 2, 12, tzinfo=UTC)
STEP = timedelta(minutes=5)
A = MoistureStream(
    zone_id="A",
    device_id="node",
    sensor_instance_id="A1",
    source_origin="SIMULATED",
    test_run_id="demo",
    calibration_version="v1",
)
B = replace(A, sensor_instance_id="A2")
C = replace(A, sensor_instance_id="A3", device_id="other")
D = replace(A, sensor_instance_id="A4")
GAUGE = RainStream(
    zone_id="A",
    device_id="gauge",
    sensor_instance_id="RG",
    source_origin="SIMULATED",
    test_run_id="demo",
    calibration_version="v1",
)
MAPPING = VoltageMapping(
    zone_id="A",
    device_id="node",
    source_origin="SIMULATED",
    packet_unit="mV",
    model_unit="V",
    reference="SIMULATED-FIXTURE-ONLY",
)
EXPECTED = (44, 0.8, 40, 0, 4, 1, 3, 12, 36, 0, 2, 1, 3, 2, 0.5, 3.6, 5)


def manifest():
    if path := os.environ.get("C1_TEST_MANIFEST"):
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return {
        "model_version": "c1_xgboost_v2_realistic",
        "features": list(FEATURE_NAMES),
        "n_features": 17,
        "target_classes": ["CLEAN", "ANOMALY", "VALID_EVENT"],
        "label_mapping": {"CLEAN": 0, "ANOMALY": 1, "VALID_EVENT": 2},
    }


def slot(stream, value, steps=0):
    at = T - STEP * steps
    return MoistureSlot(stream=stream, value_pct=value, observed_at=at, available_at=at)


def example():
    common = dict(
        schema_version="1.0",
        packet_id="p1",
        device_id="node",
        zone_id="A",
        observed_at=T,
        received_at=T,
        source_origin=SourceOrigin.SIMULATED,
        test_run_id="demo",
        correlation_id="trace",
    )
    reading = dict(
        sensor_instance_id="A1", value=44, raw_value=1800, unit="%", calibration_version="v1"
    )
    packet = TelemetryPacket(
        **common,
        measurements=[dict(reading, sensor_type="SOIL_MOISTURE")],
        device_health={"battery_voltage": 3600},
    )
    obs = SensorObservation(**common, observation_id="sensor-reading-1", **reading)
    return dict(
        packet=packet,
        observation=obs,
        available_at=T,
        as_of=T,
        topology=NeighbourTopology(A, (B, C)),
        moisture_history=[slot(s, 40, i) for s in (A, B, C) for i in range(1, 6)],
        current_neighbours=[slot(B, 43), slot(C, 39)],
        rain_stream=GAUGE,
        rainfall_history=[
            RainInterval(
                stream=GAUGE,
                start=T - (i + 1) * STEP,
                end=T - i * STEP,
                available_at=T - i * STEP,
                amount_mm=1,
            )
            for i in range(36)
        ],
        voltage_mapping=MAPPING,
        manifest=manifest(),
    )


def build(**updates):
    return assemble_runtime_features(**{**example(), **updates})


class TestDeviceHealth(TestCase):
    def test_millivolts(self):
        self.assertEqual(build().model_vector()[15], 3.6)

    def test_explicit_volts(self):
        packet = example()["packet"]
        packet.device_health.battery_voltage = 3.7
        r = build(packet=packet, voltage_mapping=replace(MAPPING, packet_unit="V"))
        self.assertEqual(r.model_vector()[15], 3.7)

    def test_no_magnitude_guess(self):
        packet = example()["packet"]
        packet.device_health.battery_voltage = 3.7
        self.assertEqual(build(packet=packet).model_vector()[15], 0.0037)

    def test_model_millivolts(self):
        packet = example()["packet"]
        packet.device_health.battery_voltage = 3.6
        m = replace(MAPPING, packet_unit="V", model_unit="mV")
        self.assertEqual(extract_device_voltage(packet, m), (3600, None))

    def test_missing_mapping(self):
        r = build(voltage_mapping=None)
        self.assertIn("VOLTAGE_MAPPING_UNCONFIRMED", r.blockers)
        self.assertEqual(r.missing, ("device_voltage",))
        with self.assertRaises(ValueError):
            r.model_vector()

    def test_unsupported_unit(self):
        for unit in ("", "volts", "A", None):
            with self.subTest(unit=unit), self.assertRaises(ValueError):
                replace(MAPPING, packet_unit=unit)

    def test_no_fallback(self):
        packet = example()["packet"]
        packet.device_health.battery_voltage = None
        packet.device_health.extra_metrics["voltage"] = 3.6
        packet.device_health.supply_current = 2
        self.assertIn("VOLTAGE_MISSING", build(packet=packet).blockers)

    def test_measured_zero(self):
        packet = example()["packet"]
        packet.device_health.battery_voltage = 0
        self.assertEqual(build(packet=packet).model_vector()[15], 0)

    def test_invalid_battery(self):
        for bad in (-1, float("nan"), float("inf"), float("-inf"), True, "raw"):
            packet = example()["packet"]
            # Bypass fixture coercion to exercise defensive checks on malformed inputs.
            health = packet.device_health.model_copy(update={"battery_voltage": bad})
            r = build(packet=packet.model_copy(update={"device_health": health}))
            self.assertIn("VOLTAGE_INVALID", r.blockers)
            self.assertFalse(r.ready)

    def test_wrong_device_mapping(self):
        for field in ("zone_id", "device_id", "source_origin"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                build(voltage_mapping=replace(MAPPING, **{field: "different"}))


class TestAssembly(TestCase):
    def test_model_vector(self):
        r = build()
        self.assertTrue(r.ready)
        self.assertIs(r.context_status, C1ContextStatus.COMPLETE)
        self.assertEqual(r.model_vector(), EXPECTED)
        self.assertEqual(r.reason_codes, ())

    def test_manifest_order(self):
        with self.assertRaisesRegex(ValueError, "features"):
            build(manifest=dict(manifest(), features=list(reversed(FEATURE_NAMES))))

    def test_manifest_extra_label(self):
        with self.assertRaises(ValueError):
            build(manifest=dict(manifest(), features=[*FEATURE_NAMES, "credibility_label"]))

    def test_no_metadata_and_no_mutation(self):
        d = example()
        before = d["observation"].model_dump()
        d["packet"].device_health.extra_metrics.update(credibility_label="CLEAN", device_voltage=99)
        r = assemble_runtime_features(**d)
        snapshot = r.diagnostics()
        self.assertEqual(tuple(snapshot), FEATURE_NAMES)
        snapshot["value"] = 0
        self.assertEqual(r.model_vector(), EXPECTED)
        self.assertEqual(d["observation"].model_dump(), before)

    def test_overlap_refused(self):
        with (
            patch(
                "components.c1_credibility.rainfall_features.RainfallFeatures.as_features",
                return_value={"value": 12},
            ),
            self.assertRaisesRegex(ValueError, "ownership"),
        ):
            build()

    def test_contract_and_reconstructed_packet(self):
        d = example()
        d["packet"] = TelemetryPacket.model_validate(d["packet"].model_dump(mode="json"))
        r = assemble_runtime_features(**d)
        # Contract interoperability only. This fixture is not a model prediction.
        assessment = C1CredibilityAssessment(
            schema_version="1.0",
            assessment_id="fixture",
            observation_id=r.observation_id,
            credibility_label=C1CredibilityLabel.CLEAN,
            generated_at=T,
            context_status=r.context_status,
            reason_codes=list(r.reason_codes),
            test_run_id=r.test_run_id,
            correlation_id=r.correlation_id,
        )
        self.assertEqual(assessment.observation_id, "sensor-reading-1")
        self.assertEqual(r.model_vector(), EXPECTED)

    def test_generator_history(self):
        d = example()
        d["moisture_history"] = iter(d["moisture_history"])
        self.assertEqual(assemble_runtime_features(**d).model_vector(), EXPECTED)

    def test_insufficient_numeric_history(self):
        r = build(
            moisture_history=[
                s for s in example()["moisture_history"] if s.observed_at > T - 5 * STEP
            ]
        )
        self.assertEqual(r.missing, ())
        self.assertIn("HISTORY_TOO_SHORT", r.blockers)
        with self.assertRaises(ValueError):
            r.model_vector()

    def test_no_history(self):
        r = build(moisture_history=[])
        self.assertIn("BASELINE_UNAVAILABLE", r.blockers)
        self.assertIn("PREVIOUS_READING_MISSING", r.blockers)
        self.assertIs(r.context_status, C1ContextStatus.INSUFFICIENT_CONTEXT)

    def test_partial_with_two_usable(self):
        r = build(topology=NeighbourTopology(A, (B, C, D)))
        self.assertTrue(r.ready)
        self.assertIs(r.context_status, C1ContextStatus.PARTIAL)
        self.assertIn("NEIGHBOURS_UNAVAILABLE", r.warnings)

    def test_stale_peer(self):
        r = build(current_neighbours=[slot(B, 43), slot(C, 40, 3)])
        self.assertIs(r.context_status, C1ContextStatus.STALE_CONTEXT)
        self.assertIn("STALE_NEIGHBOURS", r.warnings)
        self.assertFalse(r.ready)

    def test_missing_peer_history(self):
        r = build(moisture_history=[s for s in example()["moisture_history"] if s.stream != C])
        self.assertEqual(r.neighbours.n_neighbours_fresh, 2)
        self.assertIn("TOO_FEW_NEIGHBOUR_CHANGES", r.blockers)

    def test_missing_rain(self):
        r = build(rainfall_history=[])
        self.assertIn("RAIN_1H_INCOMPLETE", r.blockers)
        self.assertIsNone(r.diagnostics()["rain_15m_mm"])
        self.assertFalse(r.ready)

    def test_missing_long_window(self):
        r = build(rainfall_history=example()["rainfall_history"][:12])
        self.assertEqual(r.missing, ("rain_3h_mm",))
        self.assertFalse(r.ready)

    def test_uncertain_dry_history(self):
        r = build(rainfall_history=[replace(x, amount_mm=0) for x in example()["rainfall_history"]])
        self.assertEqual(r.diagnostics()["steps_since_rain"], 288)
        self.assertEqual(r.missing, ())
        self.assertIn("RAIN_RECENCY_UNCERTAIN", r.blockers)
        self.assertFalse(r.ready)

    def test_late_rain(self):
        rain = example()["rainfall_history"]
        rain[0] = replace(rain[0], available_at=T + STEP)
        self.assertFalse(build(rainfall_history=rain).ready)

    def test_future_and_late_moisture(self):
        h = example()["moisture_history"] + [
            slot(A, 99, -1),
            replace(slot(B, 99, 1), available_at=T + STEP),
        ]
        self.assertEqual(build(moisture_history=h).model_vector(), EXPECTED)

    def test_provenance_mismatch(self):
        for name in ("zone_id", "test_run_id", "source_origin"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                build(rain_stream=replace(GAUGE, **{name: "other"}))

    def test_wrong_topology(self):
        with self.assertRaises(ValueError):
            build(topology=NeighbourTopology(D, (B, C)))

    def test_wrong_packet_or_observation(self):
        for name in (
            "packet_id",
            "device_id",
            "zone_id",
            "test_run_id",
            "correlation_id",
            "calibration_version",
            "sensor_instance_id",
            "unit",
            "source_origin",
        ):
            obs = example()["observation"]
            with self.subTest(name=name), self.assertRaises(ValueError):
                build(observation=obs.model_copy(update={name: "different"}))

    def test_changed_value(self):
        d = example()
        d["observation"].value = 42
        with self.assertRaises(ValueError):
            assemble_runtime_features(**d)

    def test_ambiguous_measurement(self):
        p = example()["packet"]
        p.measurements.append(p.measurements[0])
        with self.assertRaises(ValueError):
            build(packet=p)

    def test_wrong_sensor_family(self):
        p = example()["packet"]
        p.measurements[0].sensor_type = "TILT"
        with self.assertRaises(ValueError):
            build(packet=p)

    def test_raw_only_and_unknown_units(self):
        for field, value, reason in (
            ("value", None, "TARGET_VALUE_UNAVAILABLE"),
            ("unit", "fraction", "TARGET_UNIT_UNCONFIRMED"),
        ):
            d = example()
            setattr(d["observation"], field, value)
            setattr(d["packet"].measurements[0], field, value)
            r = assemble_runtime_features(**d)
            self.assertIn(reason, r.blockers)
            self.assertIn("value", r.missing)

    def test_eligibility_times(self):
        for instant in (T - STEP, T + STEP, T.replace(tzinfo=None)):
            with self.subTest(instant=instant), self.assertRaises(ValueError):
                build(available_at=instant)

    def test_observation_timestamp_mismatch(self):
        d = example()
        d["observation"].received_at = T + STEP
        with self.assertRaises(ValueError):
            assemble_runtime_features(**d)


def demonstrate():
    """Run via runpy to keep execution inside the repository's Python import root."""
    cases = {
        "simulated": {},
        "unconfirmed voltage": {"voltage_mapping": None},
        "missing rain": {"rainfall_history": []},
        "short history": {"moisture_history": []},
        "stale peer": {"current_neighbours": [slot(B, 43), slot(C, 40, 3)]},
        "partial": {"topology": NeighbourTopology(A, (B, C, D))},
    }
    for name, values in cases.items():
        r = build(**values)
        print(name, r.context_status.value, "ready=", r.ready, "reasons=", r.reason_codes)
        if r.ready:
            print(r.model_vector())
