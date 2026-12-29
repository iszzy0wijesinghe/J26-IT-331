"""Independent training examples and runtime eligibility tests for C1 neighbours."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from unittest import TestCase

from components.c1_credibility.feature_schema import FEATURE_NAMES, IncompleteFeaturesError
from components.c1_credibility.neighbour_features import (
    NeighbourTopology,
    build_neighbour_features,
)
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

T = datetime(2026, 1, 1, 12, tzinfo=UTC)
A = MoistureStream(
    zone_id="A",
    device_id="node",
    sensor_instance_id="A1",
    source_origin="SIMULATED",
    test_run_id="run",
    calibration_version="v1",
)
B = replace(A, sensor_instance_id="A2")
C = replace(A, sensor_instance_id="A3", device_id="node2", calibration_version="v2")
D = replace(A, sensor_instance_id="A4")
TOPOLOGY = NeighbourTopology(A, (B, C))


def slot(probe, value, age=0, delay=0):
    instant = T - timedelta(seconds=age)
    return MoistureSlot(
        stream=probe,
        value_pct=value,
        observed_at=instant,
        available_at=instant + timedelta(seconds=delay),
    )


def past(probe, values=(40,) * 5, offset=0):
    return [slot(probe, v, offset + i * 300) for i, v in enumerate(values, 1)]


TARGET = slot(A, 44)
CURRENT = (slot(B, 43), slot(C, 39))
HISTORY = past(A) + past(B) + past(C)


def build(current=CURRENT, history=HISTORY, *, topology=TOPOLOGY, target=TARGET, cutoff=T):
    return build_neighbour_features(target, current, history, topology=topology, as_of=cutoff)


class TestNeighbourFeatures(TestCase):
    def test_order_and_population_spread(self):
        r = build()
        self.assertEqual(tuple(r.as_features()), FEATURE_NAMES[10:15])
        self.assertEqual(tuple(r.as_features().values()), (2, 1, 3, 2, 0.5))
        self.assertTrue(r.neighbour_ready)
        self.assertEqual(r.contributors, ("A2", "A3"))

    def test_median_resists_outlier(self):
        result = build(
            [*CURRENT, slot(D, 90)], HISTORY + past(D), topology=NeighbourTopology(A, (B, C, D))
        )
        self.assertEqual(result.neighbour_consensus_change, 3)
        self.assertEqual(result.neighbour_rise_agree_frac, 0.6667)

    def test_individual_baselines(self):
        r = build(history=past(A) + past(B, [42] * 3) + past(C, [38] * 3))
        self.assertEqual(r.neighbour_consensus_change, 1)
        self.assertEqual(r.neighbour_change_spread, 0)

    def test_threshold_before_rounding(self):
        r = build([slot(B, 41.5), slot(C, 41.49999)])
        self.assertEqual(r.neighbour_rise_agree_frac, 0.5)

    def test_no_intermediate_rounding(self):
        r = build([slot(B, 41.00004), slot(C, 41.00004)], target=slot(A, 42.00006))
        self.assertEqual(r.target_minus_consensus, 1.0)

    def test_measured_zero(self):
        r = build([slot(B, 0), slot(C, 0)])
        self.assertEqual(r.neighbour_consensus_change, -40)
        self.assertEqual(r.neighbour_rise_agree_frac, 0)

    def test_empty_approved_set(self):
        r = build(topology=NeighbourTopology(A, ()))
        self.assertEqual(tuple(r.as_features().values()), (0, None, None, None, None))

    def test_no_history_fallback(self):
        r = build([])
        self.assertEqual(r.n_neighbours_fresh, 0)
        self.assertEqual(r.unavailable, ("A2", "A3"))

    def test_fresh_only_one_usable_change(self):
        r = build(history=past(A) + past(B) + past(C, [1, None, 3]))
        self.assertEqual(r.n_neighbours_fresh, 2)
        self.assertEqual(r.n_with_change, 1)
        self.assertEqual(r.insufficient_history, ("A3",))
        self.assertEqual(r.neighbour_consensus_change, 3)
        self.assertEqual(r.neighbour_rise_agree_frac, 1)
        self.assertIsNone(r.neighbour_change_spread)
        self.assertFalse(r.neighbour_ready)

    def test_no_usable_changes(self):
        r = build(history=past(A))
        self.assertEqual(tuple(r.as_features().values()), (2, None, None, None, None))

    def test_history_window_no_backfill(self):
        r = build(history=past(A) + past(B, [40, 40] + [None] * 10 + [40]) + past(C))
        self.assertEqual(r.insufficient_history, ("A2",))

    def test_target_history_missing(self):
        r = build(history=past(B) + past(C))
        self.assertEqual(r.n_with_change, 2)
        self.assertIsNone(r.target_minus_consensus)
        self.assertFalse(r.neighbour_ready)

    def test_missing_target(self):
        self.assertIsNone(build(target=slot(A, None)).target_minus_consensus)

    def test_missing_peer_blocks_older_candidate(self):
        r = build([slot(B, None), slot(B, 45, 60), slot(C, 39)])
        self.assertEqual(r.n_neighbours_fresh, 1)
        self.assertEqual(r.missing, ("A2",))
        self.assertIsNone(r.neighbour_change_spread)

    def test_freshness_inclusive_to_microsecond(self):
        h = past(A) + past(B, offset=600) + past(C, offset=601)
        r = build([slot(B, 43, 600), slot(C, 39, 600.000001)], h)
        self.assertEqual(r.contributors, ("A2",))
        self.assertEqual(r.stale, ("A3",))

    def test_schedule_override(self):
        r = build([slot(B, 43, 121)], topology=replace(TOPOLOGY, interval=timedelta(minutes=1)))
        self.assertEqual(r.stale, ("A2",))

    def test_invalid_interval(self):
        with self.assertRaises(ValueError):
            replace(TOPOLOGY, interval=timedelta(0))

    def test_exclude_self_and_unapproved(self):
        self.assertEqual(build([*CURRENT, TARGET, slot(D, 99)], HISTORY + past(D)), build())

    def test_reject_self_alias_and_duplicates(self):
        for peers in (
            (A,),
            (replace(A, device_id="other"),),
            (B, B),
            (B, replace(B, calibration_version="v3")),
        ):
            with self.subTest(peers=peers), self.assertRaises(ValueError):
                NeighbourTopology(A, peers)

    def test_reject_incompatible_topology(self):
        for peer in (
            replace(B, zone_id="B"),
            replace(B, test_run_id="run2"),
            replace(B, source_origin="EXTERNAL"),
        ):
            with self.subTest(peer=peer), self.assertRaises(ValueError):
                NeighbourTopology(A, (peer,))

    def test_wrong_target(self):
        with self.assertRaises(ValueError):
            build(target=slot(D, 44))

    def test_partition_contamination(self):
        for name in ("device_id", "zone_id", "test_run_id", "source_origin", "calibration_version"):
            foreign = replace(B, **{name: "other"})
            with self.subTest(field=name):
                self.assertEqual(build([slot(foreign, 99)]).n_neighbours_fresh, 0)
                self.assertEqual(build(history=past(foreign)).n_with_change, 0)

    def test_future_and_late_candidates(self):
        self.assertEqual(
            build([slot(B, 43, -1), slot(C, 39, delay=2)], cutoff=T + timedelta(seconds=1)),
            build([]),
        )

    def test_late_historical_and_future_readings(self):
        self.assertEqual(build(history=HISTORY + [slot(B, 99, 1, 2), slot(A, 99, -1)]), build())

    def test_available_at_cutoff(self):
        self.assertEqual(
            build([slot(B, 43, delay=1), CURRENT[1]], cutoff=T + timedelta(seconds=1)), build()
        )

    def test_history_strictly_before_peer_not_target(self):
        h = past(A) + past(B, offset=60) + [slot(B, 99, 30)]
        r = build([slot(B, 43, 60)], h)
        self.assertEqual(r.neighbour_consensus_change, 3)

    def test_target_unavailable_or_naive_cutoff(self):
        with self.assertRaises(ValueError):
            build(target=slot(A, 44, delay=1))
        with self.assertRaises(ValueError):
            build(cutoff=T.replace(tzinfo=None))

    def test_same_instant_duplicate_and_unsorted(self):
        local = timezone(timedelta(hours=5, minutes=30))
        copy = replace(CURRENT[0], observed_at=T.astimezone(local))
        self.assertEqual(build([copy, *reversed(CURRENT)], reversed(HISTORY * 2)), build())

    def test_conflicts(self):
        for current, history in (
            ([*CURRENT, slot(B, 70)], HISTORY),
            (CURRENT, HISTORY + [slot(B, 70, 300)]),
            (CURRENT, HISTORY + [slot(B, 70)]),
            (CURRENT, HISTORY + [slot(A, 70)]),
        ):
            with self.assertRaisesRegex(ValueError, "Conflicting"):
                build(current, history)


class TestAssembly(TestCase):
    def row(self, neighbours):
        gauge = RainStream(
            zone_id="A",
            device_id="g",
            sensor_instance_id="r",
            source_origin="SIMULATED",
            test_run_id="run",
            calibration_version="v1",
        )
        step = timedelta(minutes=5)
        rain = build_rainfall_features(
            gauge,
            [
                RainInterval(
                    stream=gauge,
                    start=T - (i + 1) * step,
                    end=T - i * step,
                    available_at=T - i * step,
                    amount_mm=1,
                )
                for i in range(36)
            ],
            target_at=T,
            as_of=T,
        )
        temporal = build_temporal_features(TARGET, HISTORY, as_of=T)
        return temporal.to_feature_row(
            {**rain.as_features(), **neighbours.as_features(), "device_voltage": 3.6}
        )

    def test_exact_vector(self):
        self.assertEqual(
            self.row(build()).model_vector(),
            (44, 0.8, 40, 0, 4, 1, 3, 12, 36, 0, 2, 1, 3, 2, 0.5, 3.6, 5),
        )

    def test_missing_spread_prevents_inference(self):
        row = self.row(build(CURRENT[:1]))
        self.assertEqual(row.missing, ("neighbour_change_spread",))
        with self.assertRaises(IncompleteFeaturesError):
            row.model_vector()
