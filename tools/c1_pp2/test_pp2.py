import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as N

import binding as b
import verify


class Contract(unittest.TestCase):
    def setUp(self):
        self.t = datetime(2026, 1, 2, tzinfo=UTC)
        self.profile = b.Approval(
            reference="fixture",
            known_at=self.t,
            origin="SIMULATED",
            run_id="demo",
            zone="z",
            device="node",
            sensor="s",
            calibration="v1",
            quantity="VWC",
            percent_range=(0, 85),
            voltage_range=(3, 4),
            voltage_unit="V",
            model_voltage_unit="V",
            mapping_reference="map",
            topology_reference="route",
            expected_peer_interval_s=300,
            rain_quantity="INTERVAL_DEPTH_MM",
            gauge=("g", "r", "v1"),
            peers=(("n", "p", "v1"), ("n", "q", "v1")),
        )
        self.packet = N(
            zone_id="z",
            device_id="node",
            source_origin=N(value="SIMULATED"),
            test_run_id="demo",
            device_health=N(battery_voltage=3.6, sensor_read_error=False),
        )
        self.entry = N(
            sensor_type="soil_moisture",
            sensor_instance_id="s",
            value=42,
            raw_value=1200,
            unit="%",
            calibration_version="v1",
        )

    def validate(self, **updates):
        return b.validate_target(
            replace(self.profile, **updates), self.packet, self.entry, self.t
        )

    def test_target(self):
        self.assertEqual(self.validate(), 42)
        self.assertEqual(self.entry.raw_value, 1200)

    def test_fraction(self):
        self.assertEqual(
            b.vwc_percent(
                0.42,
                "fraction",
                quantity="VWC",
                calibration="v1",
                approved_version="v1",
            ),
            42,
        )
        self.entry.unit = "fraction"
        with self.assertRaisesRegex(ValueError, "UPSTREAM"):
            self.validate()

    def test_bad_measurements(self):
        for value in (True, None, float("nan"), float("inf"), -1, 86, 150):
            self.entry.value = value
            with self.assertRaises(ValueError):
                self.validate()

    def test_bad_registry(self):
        for update in (
            dict(known_at=self.t + timedelta(seconds=1)),
            dict(quantity="ADC"),
            dict(device="other"),
            dict(calibration="v2"),
            dict(peers=()),
            dict(expected_peer_interval_s=0),
            dict(voltage_unit="auto"),
            dict(run_id="other"),
            dict(rain_quantity="RATE"),
            dict(reference=""),
        ):
            with self.assertRaises(ValueError):
                self.validate(**update)

    def test_health(self):
        self.packet.device_health.sensor_read_error = True
        with self.assertRaisesRegex(ValueError, "READ_ERROR"):
            self.validate()
        self.packet.device_health.sensor_read_error = False
        self.packet.device_health.battery_voltage = None
        with self.assertRaisesRegex(ValueError, "BATTERY"):
            self.validate()

    def test_type(self):
        self.entry.sensor_type = "temperature"
        with self.assertRaisesRegex(ValueError, "UNSUPPORTED"):
            self.validate()

    def test_export_scope(self):
        for n in (
            ".env",
            "backups/x.sql",
            "models/c1/x.json",
            "../x.py",
            "data/external/rainfall.csv",
        ):
            self.assertFalse(verify.wanted(n, "c1_credibility", True))
        self.assertFalse(
            verify.wanted("shared/contracts/telemetry.py", "c4_trust", False)
        )
        self.assertTrue(
            verify.wanted("components/c4_trust/c1_handoff.py", "c4_trust", False)
        )


if __name__ == "__main__":
    unittest.main()
