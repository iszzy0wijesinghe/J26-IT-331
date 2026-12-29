"""As-of and V2 compatibility tests for the C1 gauge projection."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest import TestCase

from components.c1_credibility.feature_schema import IncompleteFeaturesError
from components.c1_credibility.rainfall_features import (
    RainInterval,
    RainStream,
    build_rainfall_features,
)
from components.c1_credibility.temporal_features import (
    MoistureSlot,
    MoistureStream,
    build_temporal_features,
)

T = datetime(2026, 1, 2, 12, tzinfo=UTC)
GAUGE = RainStream(
    zone_id="A",
    device_id="gauge",
    sensor_instance_id="R1",
    source_origin="SIMULATED",
    test_run_id="demo",
    calibration_version="v1",
)


def ago(minutes):
    return T - timedelta(minutes=minutes)


def rain(index=0, amount=0.0):
    end = ago(index * 5)
    return RainInterval(
        stream=GAUGE,
        start=ago(index * 5 + 5),
        end=end,
        available_at=end,
        amount_mm=amount,
    )


def series(n, amount=0.0):
    return [rain(i, amount) for i in range(n)]


def result(data, cutoff=T):
    return build_rainfall_features(GAUGE, data, target_at=T, as_of=cutoff)


class TestRainfall(TestCase):
    def test_normal(self):
        r = result(rain(i, i) for i in range(36))
        self.assertEqual(r.rain_15m_mm, 3)
        self.assertEqual(r.rain_1h_mm, 66)
        self.assertEqual(r.rain_3h_mm, 630)
        self.assertEqual(r.steps_since_rain, 1)
        self.assertFalse(r.recency_uncertain)

    def test_dry(self):
        r = result(series(289))
        self.assertEqual(tuple(r.as_features().values()), (0, 0, 0, 288))
        self.assertFalse(r.qualifying_rain_found)
        self.assertFalse(r.recency_uncertain)

    def test_heavy(self):
        r = result(series(36, 10.5))
        self.assertEqual(tuple(r.as_features().values()), (31.5, 126, 378, 0))

    def test_rounding(self):
        self.assertEqual(result(series(3, 0.123456)).rain_15m_mm, 0.3704)

    def test_threshold_strict_before_rounding(self):
        r = result([rain(0, 0.05), rain(1, 0.050001), rain(2)])
        self.assertEqual(r.steps_since_rain, 1)
        self.assertEqual(r.rain_15m_mm, 0.1)

    def test_empty(self):
        r = result([])
        self.assertEqual(tuple(r.as_features().values()), (None, None, None, 288))
        self.assertTrue(r.recency_uncertain)
        self.assertFalse(r.rain_available)

    def test_short_dry_history(self):
        r = result(series(36))
        self.assertTrue(r.windows_complete)
        self.assertTrue(r.recency_uncertain)
        self.assertEqual(r.steps_since_rain, 288)

    def test_window_boundaries(self):
        for n in (2, 3, 11, 12, 35, 36):
            with self.subTest(n=n):
                r = result(series(n, 1))
                self.assertEqual(r.rain_15m_mm, 3 if n >= 3 else None)
                self.assertEqual(r.rain_1h_mm, 12 if n >= 12 else None)
                self.assertEqual(r.rain_3h_mm, 36 if n >= 36 else None)
                self.assertEqual(r.rain_available, n >= 12)

    def test_excludes_left_includes_right(self):
        data = series(37)
        for i in (0, 3, 12, 36):
            data[i] = rain(i, 1)
        self.assertEqual(tuple(result(data).as_features().values()), (1, 2, 3, 0))

    def test_missing_is_not_dry(self):
        data = series(36)
        data[1] = rain(1, None)
        data[2] = rain(2, 2)
        r = result(data)
        self.assertIsNone(r.rain_15m_mm)
        self.assertIsNone(r.rain_1h_mm)
        self.assertIsNone(r.rain_3h_mm)
        self.assertEqual(r.steps_since_rain, 2)
        self.assertEqual(r.missing_steps_scanned, 1)

    def test_no_backfill(self):
        data = series(40, 1)
        del data[12]
        r = result(data)
        self.assertEqual(r.rain_1h_mm, 12)
        self.assertIsNone(r.rain_3h_mm)

    def test_stale_gauge(self):
        self.assertIsNone(result(series(40, 1)[1:]).rain_15m_mm)

    def test_recency_inclusive_cap(self):
        r = result(series(288) + [rain(288, 1)])
        self.assertTrue(r.qualifying_rain_found)
        self.assertEqual(r.steps_since_rain, 288)

    def test_older_than_cap(self):
        r = result(series(289) + [rain(289, 1)])
        self.assertFalse(r.qualifying_rain_found)

    def test_future_even_when_known_by_decision(self):
        r = result(series(36) + [rain(-1, 99)], ago(-10))
        self.assertEqual(r.rain_3h_mm, 0)
        self.assertEqual(r.steps_since_rain, 288)

    def test_late_data_and_exact_cutoff(self):
        data = series(3)
        data[1] = replace(rain(1, 2), available_at=ago(-1))
        self.assertIsNone(result(data).rain_15m_mm)
        self.assertEqual(result(data, ago(-1)).rain_15m_mm, 2)

    def test_partition_isolation(self):
        for field, other in (
            ("zone_id", "B"),
            ("source_origin", "EXTERNAL"),
            ("test_run_id", "other"),
            ("device_id", "other"),
            ("sensor_instance_id", "R2"),
            ("calibration_version", "v2"),
        ):
            with self.subTest(field=field):
                foreign = replace(rain(0, 10), stream=replace(GAUGE, **{field: other}))
                self.assertIsNone(result([foreign, rain(1), rain(2)]).rain_15m_mm)

    def test_irregular_exact_subintervals(self):
        a = replace(rain(0, 0.03), end=ago(2))
        b = replace(rain(0, 0.03), start=ago(2))
        r = result([b, rain(1), a, rain(2)])
        self.assertEqual(r.rain_15m_mm, 0.06)
        self.assertEqual(r.steps_since_rain, 0)

    def test_partial_gap(self):
        a = replace(rain(0, 1), end=ago(3))
        b = replace(rain(0, 2), start=ago(2))
        self.assertIsNone(result([a, b, rain(1), rain(2)]).rain_15m_mm)

    def test_unsplittable_interval(self):
        long = replace(rain(0, 20), start=ago(10))
        r = result([rain(2), long])
        self.assertIsNone(r.rain_15m_mm)
        self.assertFalse(r.qualifying_rain_found)

    def test_duplicate_time_zone(self):
        local = timezone(timedelta(hours=5, minutes=30))
        duplicate = replace(rain(0, 2), end=T.astimezone(local))
        self.assertEqual(result(series(3, 2) + [duplicate]).rain_15m_mm, 6)

    def test_conflicting_duplicate(self):
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            result([rain(), rain(0, 1)])

    def test_overlap(self):
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            result([rain(), replace(rain(), start=ago(2))])

    def test_invalid_depth(self):
        for value in (-1, True, "0", float("inf"), float("nan"), 10**400):
            with self.subTest(value=value), self.assertRaises((ValueError, TypeError)):
                rain(0, value)

    def test_invalid_time(self):
        with self.assertRaises(ValueError):
            replace(rain(), available_at=ago(1))
        with self.assertRaises(ValueError):
            replace(rain(), start=T)
        with self.assertRaises(ValueError):
            result([], ago(1))
        with self.assertRaises(ValueError):
            result([], T.replace(tzinfo=None))

    def test_blank_identity(self):
        with self.assertRaises(ValueError):
            replace(GAUGE, zone_id=" ")


class TestCombinedFeatures(TestCase):
    def row(self, rainfall):
        stream = MoistureStream(
            zone_id="A",
            device_id="node",
            sensor_instance_id="SM1",
            source_origin="SIMULATED",
            test_run_id="demo",
            calibration_version="v1",
        )
        samples = [
            MoistureSlot(stream=stream, observed_at=ago(i), available_at=ago(i), value_pct=40)
            for i in range(25, -1, -5)
        ]
        temporal = build_temporal_features(samples[-1], samples[:-1], as_of=T)
        return temporal.to_feature_row(
            {
                **rainfall.as_features(),
                "device_voltage": 3.6,
                "n_neighbours_fresh": 2,
                "neighbour_consensus_change": 0,
                "target_minus_consensus": 0,
                "neighbour_change_spread": 0,
                "neighbour_rise_agree_frac": 0,
            }
        )

    def test_model_positions(self):
        vector = self.row(result(series(36, 1))).model_vector()
        self.assertEqual(len(vector), 17)
        self.assertEqual(vector[6:10], (3, 12, 36, 0))

    def test_hourly_context_is_not_model_completeness(self):
        r = result(series(12, 1))
        self.assertTrue(r.rain_available)
        row = self.row(r)
        self.assertEqual(row.missing, ("rain_3h_mm",))
        with self.assertRaises(IncompleteFeaturesError):
            row.model_vector()
