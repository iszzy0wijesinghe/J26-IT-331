"""C1 temporal calculations and compatibility with the verified V2 schema."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest import TestCase

from components.c1_credibility.feature_schema import (
    FEATURE_NAMES,
    C1FeatureRow,
    IncompleteFeaturesError,
)
from components.c1_credibility.temporal_features import (
    MoistureSlot,
    MoistureStream,
    build_temporal_features,
)

START = datetime(2026, 1, 1, tzinfo=UTC)
STREAM = MoistureStream(
    zone_id="A",
    device_id="node-1",
    sensor_instance_id="SM_A1",
    source_origin="SIMULATED",
    test_run_id="run-1",
    calibration_version="v1",
)
OTHER = {
    "rain_15m_mm": 0.0,
    "rain_1h_mm": 0.0,
    "rain_3h_mm": 1.0,
    "steps_since_rain": 15,
    "n_neighbours_fresh": 2,
    "neighbour_consensus_change": 0.1,
    "target_minus_consensus": 0.2,
    "neighbour_change_spread": 0.1,
    "neighbour_rise_agree_frac": 1.0,
    "device_voltage": 3.6,
}


def slot(minutes, value, *, stream=STREAM, delay=0):
    observed = START + timedelta(minutes=minutes)
    return MoistureSlot(
        stream=stream,
        observed_at=observed,
        available_at=observed + timedelta(minutes=delay),
        value_pct=value,
    )


def series(*values):
    samples = [slot(i * 5, v) for i, v in enumerate(values)]
    return build_temporal_features(samples[-1], samples[:-1], as_of=samples[-1].available_at)


class TestTemporalFeatures(TestCase):
    def test_regular_training_example(self):
        result = series(10, 11, 12, 13, 14, 16)
        self.assertEqual(result.baseline_mean, 12)
        self.assertEqual(result.baseline_std, 1.4142)
        self.assertEqual(result.value_minus_baseline, 4)
        self.assertEqual(result.delta_prev_pct_per_min, 0.4)
        self.assertEqual(result.stuck_run_len, 1)
        self.assertTrue(result.temporal_ready)

    def test_unrounded_mean_used_for_difference(self):
        result = series(10, 10, 11, 11.00006)
        self.assertEqual(result.baseline_mean, 10.3333)
        self.assertEqual(result.value_minus_baseline, 0.6667)

    def test_first_reading(self):
        result = series(15)
        self.assertEqual(result.history_obs, 0)
        self.assertEqual(result.stuck_run_len, 1)
        self.assertIsNone(result.elapsed_seconds)
        self.assertIsNone(result.delta_prev_pct_per_min)
        self.assertFalse(result.temporal_ready)

    def test_two_valid_readings_are_insufficient(self):
        result = series(None, 7, None, None, 8, 9)
        self.assertEqual(result.valid_baseline_count, 2)
        self.assertIsNone(result.baseline_mean)
        self.assertIsNone(result.baseline_std)
        self.assertIsNone(result.value_minus_baseline)
        self.assertTrue(result.history_sufficient)
        self.assertFalse(result.temporal_ready)

    def test_three_values_before_five_slots(self):
        result = series(1, 2, 3, 4)
        self.assertEqual(result.baseline_std, 0.8165)
        self.assertFalse(result.history_sufficient)
        self.assertFalse(result.temporal_ready)

    def test_missing_slots_count_but_are_excluded_from_mean(self):
        result = series(10, None, 12, 14, None, 15)
        self.assertEqual(result.history_obs, 5)
        self.assertEqual(result.valid_baseline_count, 3)
        self.assertEqual(result.baseline_mean, 12)
        self.assertEqual(result.elapsed_seconds, 600)
        self.assertEqual(result.delta_prev_pct_per_min, 0.1)
        self.assertTrue(result.temporal_ready)

    def test_missing_target(self):
        result = series(1, 2, 3, 4, 5, None)
        self.assertEqual(result.baseline_mean, 3)
        self.assertIsNone(result.delta_prev_pct_per_min)
        self.assertIsNone(result.value_minus_baseline)
        self.assertEqual(result.stuck_run_len, 0)
        self.assertFalse(result.temporal_ready)

    def test_all_history_missing(self):
        result = series(None, None, None, None, None, 0)
        self.assertEqual(result.value, 0)
        self.assertIsNone(result.baseline_mean)
        self.assertIsNone(result.delta_prev_pct_per_min)

    def test_irregular_elapsed_minutes_and_unordered_history(self):
        target = slot(12.5, 17)
        history = [slot(10, 20), slot(0, 10), slot(1, 15)]
        result = build_temporal_features(target, iter(history), as_of=target.available_at)
        self.assertEqual(result.elapsed_seconds, 150)
        self.assertEqual(result.delta_prev_pct_per_min, -1.2)
        self.assertEqual(result.baseline_mean, 15)

    def test_long_run_exceeds_baseline_window(self):
        result = series(99, *([20] * 15))
        self.assertEqual(result.history_obs, 12)
        self.assertEqual(result.baseline_mean, 20)
        self.assertEqual(result.baseline_std, 0)
        self.assertEqual(result.stuck_run_len, 15)

    def test_missing_slot_breaks_run(self):
        self.assertEqual(series(4, 4, None, 4, 4).stuck_run_len, 2)

    def test_no_tolerance_or_clipping(self):
        self.assertEqual(series(101, 101, 101.00001).stuck_run_len, 1)
        self.assertEqual(series(-1).value, -1)

    def test_previous_valid_before_window(self):
        result = series(10, *([None] * 12), 23)
        self.assertEqual(result.valid_baseline_count, 0)
        self.assertEqual(result.delta_prev_pct_per_min, 0.2)
        self.assertFalse(result.temporal_ready)

    def test_no_backfill_from_outside_window(self):
        result = series(999, None, *([10] * 11), 15)
        self.assertEqual(result.valid_baseline_count, 11)
        self.assertEqual(result.baseline_mean, 10)

    def test_excludes_future_equal_and_late_arrivals(self):
        target = slot(10, 8, delay=5)
        history = [slot(0, 3), slot(5, 99, delay=11), slot(10, 77), slot(12, 88)]
        result = build_temporal_features(target, history, as_of=target.available_at)
        self.assertEqual(result.history_obs, 1)
        self.assertEqual(result.delta_prev_pct_per_min, 0.5)

    def test_cutoff_is_inclusive_for_availability(self):
        target = slot(10, 8)
        result = build_temporal_features(target, [slot(5, 3, delay=5)], as_of=target.available_at)
        self.assertEqual(result.history_obs, 1)

    def test_target_must_be_available(self):
        with self.assertRaises(ValueError):
            build_temporal_features(slot(0, 10, delay=1), [], as_of=START)

    def test_partition_isolation(self):
        target = slot(5, 8)
        for field, other in (
            ("zone_id", "B"),
            ("device_id", "node-2"),
            ("sensor_instance_id", "SM_A2"),
            ("source_origin", "EXTERNAL"),
            ("test_run_id", "run-2"),
            ("calibration_version", "v2"),
        ):
            with self.subTest(field=field):
                foreign = slot(0, 99, stream=replace(STREAM, **{field: other}))
                result = build_temporal_features(target, [foreign], as_of=target.available_at)
                self.assertEqual(result.history_obs, 0)
                self.assertIsNone(result.delta_prev_pct_per_min)

    def test_duplicate_across_time_zones(self):
        target = slot(5, 10)
        local = timezone(timedelta(hours=5, minutes=30))
        first = slot(0, 10)
        duplicate = replace(first, observed_at=START.astimezone(local))
        result = build_temporal_features(target, [first, duplicate], as_of=target.available_at)
        self.assertEqual(result.history_obs, 1)
        self.assertEqual(result.stuck_run_len, 2)

    def test_conflicting_duplicate(self):
        target = slot(5, 10)
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            build_temporal_features(target, [slot(0, 1), slot(0, 2)], as_of=target.available_at)

    def test_invalid_times(self):
        with self.assertRaises(ValueError):
            slot(0, 1, delay=-1)
        with self.assertRaises(ValueError):
            replace(slot(0, 1), observed_at=START.replace(tzinfo=None))
        with self.assertRaises(ValueError):
            build_temporal_features(slot(0, 1), [], as_of=START.replace(tzinfo=None))

    def test_invalid_value(self):
        for v in (float("nan"), float("inf"), True, "12", 10**400):
            with self.subTest(value=v), self.assertRaises((TypeError, ValueError)):
                slot(0, v)

    def test_empty_identity(self):
        with self.assertRaises(ValueError):
            replace(STREAM, sensor_instance_id=" ")

    def test_schema_integration(self):
        result = series(10, 11, 12, 13, 14, 16)
        fields = result.as_features()
        self.assertEqual(set(fields), set(FEATURE_NAMES) - set(OTHER))
        row = result.to_feature_row(OTHER)
        vector = row.model_vector()
        self.assertEqual(len(vector), 17)
        self.assertEqual(vector[:6], (16, 0.4, 12, 1.4142, 4, 1))
        self.assertEqual(vector[-1], 5)

    def test_numeric_vector_before_history_gate(self):
        result = series(1, 2, 3, 4, 5)
        self.assertTrue(all(v is not None for v in result.as_features().values()))
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            result.to_feature_row(OTHER)

    def test_temporal_override_rejected(self):
        with self.assertRaisesRegex(ValueError, "override"):
            series(1, 2, 3, 4, 5, 6).to_feature_row(dict(OTHER, value=90))

    def test_rain_still_required(self):
        row = series(1, 2, 3, 4, 5, 6).to_feature_row(dict(OTHER, rain_15m_mm=None))
        self.assertEqual(row.missing, ("rain_15m_mm",))
        with self.assertRaises(IncompleteFeaturesError):
            row.model_vector()

    def test_missing_context_prevents_vector(self):
        row = C1FeatureRow({**OTHER, **series(1, 2).as_features()})
        with self.assertRaises(IncompleteFeaturesError):
            row.model_vector()
