"""Deterministic simulated accepted history; no database or native inference."""

import json
import runpy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from components.c1_credibility import context_provider as cp
from components.c1_credibility import handoff_processor as hp
from components.c1_credibility.assessment_service import AssessmentBlocked
from components.c1_credibility.runtime_features import assemble_runtime_features
from shared.contracts.telemetry import MeasurementEntry, TelemetryPacket
from shared.enums import SourceOrigin

FIX = runpy.run_path(str(Path(__file__).with_name("test_c1_runtime_features.py")))
F = runpy.run_path(str(Path(__file__).with_name("test_c1_assessment_service.py")))
T = FIX["T"]
STEP = FIX["STEP"]
A, B, C, RAIN = [FIX[k] for k in ("A", "B", "C", "GAUGE")]


def reading_packet(
    stream,
    at,
    value,
    *,
    suffix="",
    unit="%",
    sensor_type="SOIL_MOISTURE",
    received=None,
    accepted=None,
    visible=None,
):
    packet = TelemetryPacket(
        schema_version="1.0",
        packet_id=f"{stream.sensor_instance_id}-{at.isoformat()}{suffix}",
        device_id=stream.device_id,
        zone_id=stream.zone_id,
        observed_at=at,
        received_at=received or at,
        source_origin=stream.source_origin,
        test_run_id=stream.test_run_id,
        measurements=[
            MeasurementEntry(
                sensor_instance_id=stream.sensor_instance_id,
                sensor_type=sensor_type,
                unit=unit,
                value=value,
                raw_value=1200,
                calibration_version=stream.calibration_version,
            )
        ],
    )
    return cp.Accepted.from_packet(
        packet,
        accepted_id="acc:" + packet.packet_id,
        c4_assessment_id="c4:" + packet.packet_id,
        accepted_at=accepted or packet.received_at,
        available_at=visible or accepted or packet.received_at,
    )


def fixture():
    d = FIX["example"]()
    target = cp.Accepted.from_packet(
        d["packet"],
        accepted_id="target-accepted",
        c4_assessment_id="target-c4",
        accepted_at=T,
        available_at=T,
    )
    obs = hp.prepare_observations(target.packet)[0]
    records = [reading_packet(s, T - i * STEP, 40) for s in (A, B, C) for i in range(1, 6)]
    records.extend(reading_packet(s, T, v) for s, v in ((B, 43), (C, 39)))
    spans = []
    for i in range(36):
        end = T - i * STEP
        row = reading_packet(RAIN, end, 1, unit="mm", sensor_type="RAINFALL")
        records.append(row)
        spans.append(
            cp.RainSpan(
                observation_id=hp.prepare_observations(row.packet)[0].observation.observation_id,
                start=end - STEP,
                end=end,
                known_at=end,
                reference="fixture-interval-depth",
            )
        )
    route = cp.Route(
        observation_id=obs.observation.observation_id,
        assessment_id="fixture-assessment",
        topology=d["topology"],
        rain_stream=RAIN,
        voltage_mapping=d["voltage_mapping"],
        known_at=T,
        reference="fixture-registry",
    )
    plan = cp.Plan(
        target=target,
        as_of=T,
        snapshot=cp.Snapshot(reference="fixture-snapshot", accepted=records, rain_spans=spans),
        routes=(route,),
        manifest_json=json.dumps(d["manifest"]),
    )
    return plan, obs


def runtime(plan, reading):
    ctx = cp.prepare_context(plan, reading)
    d = plan.delivery()
    return assemble_runtime_features(
        packet=d.original,
        observation=reading.observation,
        available_at=d.available_at,
        as_of=d.as_of,
        **{k: getattr(ctx, k) for k in hp.Context.__annotations__ if k != "assessment_id"},
    )


def add(plan, *rows):
    return replace(plan, snapshot=replace(plan.snapshot, accepted=(*plan.snapshot.accepted, *rows)))


def remove(plan, predicate):
    return replace(
        plan,
        snapshot=replace(
            plan.snapshot,
            accepted=tuple(e for e in plan.snapshot.accepted if not predicate(e.packet)),
        ),
    )


class TestContextProvider(TestCase):
    def setUp(self):
        self.plan, self.reading = fixture()

    def result(self, plan=None):
        return runtime(plan or self.plan, self.reading)

    def test_complete_vector(self):
        row = self.result()
        self.assertTrue(row.ready)
        self.assertEqual(row.model_vector(), FIX["EXPECTED"])

    def test_shuffle_and_repeats(self):
        s = self.plan.snapshot
        q = replace(
            self.plan,
            snapshot=replace(
                s,
                accepted=tuple(reversed(s.accepted)) + s.accepted,
                rain_spans=tuple(reversed(s.rain_spans)) + s.rain_spans,
            ),
        )
        self.assertEqual(
            cp.prepare_context(q, self.reading), cp.prepare_context(self.plan, self.reading)
        )

    def test_out_of_order_delay_before_cutoff(self):
        q = add(self.plan, reading_packet(A, T - STEP / 2, 42, received=T, accepted=T))
        self.assertTrue(self.result(q).ready)
        self.assertEqual(self.result(q).model_vector()[1], 0.8)
        self.assertEqual(self.result(q).model_vector()[-1], 6)

    def test_late_acceptance(self):
        q = add(self.plan, reading_packet(A, T - STEP, 99, suffix="-late", accepted=T + STEP))
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_late_projection_visibility(self):
        q = add(
            self.plan, reading_packet(A, T - STEP, 99, suffix="-late", accepted=T, visible=T + STEP)
        )
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_future_observation_even_if_later_decision(self):
        q = replace(add(self.plan, reading_packet(A, T + STEP, 99)), as_of=T + STEP)
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_receipt_after_acceptance(self):
        with self.assertRaises(ValueError):
            reading_packet(A, T, 42, received=T + STEP, accepted=T)

    def test_missing_simulated_run(self):
        with self.assertRaises(ValueError):
            reading_packet(replace(A, test_run_id=None), T, 44)

    def test_nonfinite_reading_rejected(self):
        with self.assertRaises(ValueError):
            reading_packet(A, T, float("nan"))

    def test_unsupported_accepted_contract(self):
        for field, value in (("message_type", "HEARTBEAT"), ("schema_version", "2.0")):
            with (
                self.subTest(field=field),
                self.assertRaisesRegex(ValueError, "Unsupported accepted telemetry"),
            ):
                packet = self.plan.target.packet.model_copy(update={field: value})
                replace(self.plan.target, packet_json=packet.model_dump_json())

    def test_ambiguous_historical_moisture_sensor(self):
        candidate = reading_packet(A, T - STEP / 2, 40)
        packet = candidate.packet
        packet.measurements.append(packet.measurements[0].model_copy(update={"channel": "other"}))
        q = add(self.plan, replace(candidate, packet_json=packet.model_dump_json()))
        with self.assertRaisesRegex(hp.BlockedPacket, "AMBIGUOUS_CONTEXT_SENSOR"):
            self.result(q)

    def test_ambiguous_rain_gauge(self):
        snapshot = self.plan.snapshot
        candidate = next(
            e
            for e in snapshot.accepted
            if e.packet.measurements[0].sensor_instance_id == RAIN.sensor_instance_id
            and e.packet.observed_at == T
        )
        packet = candidate.packet
        packet.measurements.append(packet.measurements[0].model_copy(update={"channel": "other"}))
        updated = replace(candidate, packet_json=packet.model_dump_json())
        q = replace(
            self.plan,
            snapshot=replace(
                snapshot,
                accepted=tuple(updated if e == candidate else e for e in snapshot.accepted),
            ),
        )
        with self.assertRaisesRegex(hp.BlockedPacket, "AMBIGUOUS_CONTEXT_SENSOR"):
            self.result(q)

    def test_target_unavailable(self):
        with self.assertRaises(ValueError):
            replace(self.plan, as_of=T - STEP)

    def test_naive_timestamp(self):
        with self.assertRaises(ValueError):
            replace(self.plan, as_of=T.replace(tzinfo=None))

    def test_isolation(self):
        others = [
            replace(A, **kw)
            for kw in (
                {"zone_id": "other"},
                {"device_id": "other"},
                {"source_origin": "EXTERNAL"},
                {"test_run_id": "other"},
                {"calibration_version": "other"},
                {"sensor_instance_id": "unapproved"},
            )
        ]
        q = add(
            self.plan,
            *(reading_packet(s, T - STEP, 99, suffix=f"-{i}") for i, s in enumerate(others)),
        )
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_conflicting_packet_identity(self):
        entry = self.plan.snapshot.accepted[0]
        packet = entry.packet
        packet.measurements[0].value = 81
        q = add(self.plan, replace(entry, packet_json=packet.model_dump_json()))
        with self.assertRaisesRegex(hp.BlockedPacket, "CONFLICTING_ACCEPTED"):
            self.result(q)

    def test_conflicting_same_stream_instant(self):
        q = add(self.plan, reading_packet(A, T - STEP, 99, suffix="-distinct"))
        with self.assertRaisesRegex(hp.BlockedPacket, "CONFLICTING_MOISTURE"):
            self.result(q)

    def test_equal_same_stream_instant(self):
        q = add(self.plan, reading_packet(A, T - STEP, 40, suffix="-distinct"))
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_cold_start(self):
        q = replace(self.plan, snapshot=cp.Snapshot(reference="empty", accepted=()))
        row = self.result(q)
        self.assertFalse(row.ready)
        self.assertIn("HISTORY_TOO_SHORT", row.reason_codes)
        self.assertIn("RAIN_3H_INCOMPLETE", row.reason_codes)

    def test_unknown_gap_is_not_inserted(self):
        q = remove(
            self.plan,
            lambda p: p.measurements[0].sensor_instance_id == "A1" and p.observed_at == T - STEP,
        )
        target = [s for s in cp.prepare_context(q, self.reading).moisture_history if s.stream == A]
        self.assertEqual(len(target), 4)
        self.assertFalse(self.result(q).ready)

    def test_known_gap(self):
        q = remove(
            self.plan,
            lambda p: p.measurements[0].sensor_instance_id == "A1" and p.observed_at == T - STEP,
        )
        gap = cp.KnownGap(stream=A, observed_at=T - STEP, known_at=T, reference="known-missing")
        q = replace(q, snapshot=replace(q.snapshot, gaps=(gap,)))
        ctx = cp.prepare_context(q, self.reading)
        self.assertEqual([s.value_pct for s in ctx.moisture_history if s.stream == A][-1], None)
        self.assertTrue(self.result(q).ready)

    def test_known_gap_superseded_and_future_gap_excluded(self):
        gap = cp.KnownGap(stream=B, observed_at=T, known_at=T, reference="known-missing")
        late = cp.KnownGap(stream=C, observed_at=T, known_at=T + STEP, reference="late")
        q = replace(self.plan, snapshot=replace(self.plan.snapshot, gaps=(gap, late)))
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_latest_explicit_peer_gap_blocks_fallback(self):
        q = remove(
            self.plan,
            lambda p: (
                p.measurements[0].sensor_instance_id == C.sensor_instance_id and p.observed_at == T
            ),
        )
        q = replace(
            q,
            snapshot=replace(
                q.snapshot,
                gaps=(cp.KnownGap(stream=C, observed_at=T, known_at=T, reference="known-missing"),),
            ),
        )
        self.assertFalse(self.result(q).ready)
        self.assertIn("NEIGHBOUR_VALUES_MISSING", self.result(q).reason_codes)

    def test_stale(self):
        q = remove(
            self.plan,
            lambda p: (
                p.measurements[0].sensor_instance_id == C.sensor_instance_id
                and p.observed_at >= T - 2 * STEP
            ),
        )
        self.assertFalse(self.result(q).ready)
        self.assertIn("STALE_NEIGHBOURS", self.result(q).reason_codes)

    def test_unknown_unit_not_converted(self):
        q = remove(
            self.plan,
            lambda p: (
                p.measurements[0].sensor_instance_id == C.sensor_instance_id and p.observed_at == T
            ),
        )
        q = add(q, reading_packet(C, T, 0.39, unit="fraction"))
        self.assertFalse(self.result(q).ready)
        self.assertIsNone(cp.prepare_context(q, self.reading).current_neighbours[-1].value_pct)

    def test_missing_rain_span(self):
        q = replace(
            self.plan,
            snapshot=replace(self.plan.snapshot, rain_spans=self.plan.snapshot.rain_spans[1:]),
        )
        self.assertFalse(self.result(q).ready)
        self.assertIn("RAIN_3H_INCOMPLETE", self.result(q).reason_codes)

    def test_late_rain_metadata(self):
        s = self.plan.snapshot
        q = replace(
            self.plan,
            snapshot=replace(
                s, rain_spans=(replace(s.rain_spans[0], known_at=T + STEP), *s.rain_spans[1:])
            ),
        )
        self.assertFalse(self.result(q).ready)

    def test_conflicting_interval_metadata(self):
        s = self.plan.snapshot
        q = replace(
            self.plan,
            snapshot=replace(
                s, rain_spans=(*s.rain_spans, replace(s.rain_spans[0], start=T - 2 * STEP))
            ),
        )
        with self.assertRaisesRegex(hp.BlockedPacket, "CONFLICTING_RAIN"):
            self.result(q)

    def test_zero_rain_is_not_missing(self):
        s = self.plan.snapshot
        e = next(
            e
            for e in s.accepted
            if e.packet.measurements[0].sensor_instance_id == RAIN.sensor_instance_id
            and e.packet.observed_at == T
        )
        p = e.packet
        p.measurements[0].value = 0
        q = replace(
            self.plan,
            snapshot=replace(
                s,
                accepted=tuple(
                    replace(e, packet_json=p.model_dump_json()) if x == e else x for x in s.accepted
                ),
            ),
        )
        row = self.result(q)
        self.assertTrue(row.ready)
        self.assertEqual(row.model_vector()[6:10], (2, 11, 35, 1))

    def test_dry_full_recency_cap(self):
        s = self.plan.snapshot
        dry = []
        spans = []
        for i in range(289):
            end = T - i * STEP
            e = reading_packet(RAIN, end, 0, unit="mm", sensor_type="RAINFALL")
            dry.append(e)
            spans.append(
                cp.RainSpan(
                    observation_id=hp.prepare_observations(e.packet)[0].observation.observation_id,
                    start=end - STEP,
                    end=end,
                    known_at=end,
                    reference="fixture-dry",
                )
            )
        q = replace(
            self.plan,
            snapshot=replace(
                s,
                accepted=tuple(
                    e
                    for e in s.accepted
                    if e.packet.measurements[0].sensor_instance_id != RAIN.sensor_instance_id
                )
                + tuple(dry),
                rain_spans=tuple(spans),
            ),
        )
        self.assertTrue(self.result(q).ready)
        self.assertEqual(self.result(q).model_vector()[6:10], (0, 0, 0, 288))

    def test_irregular_rain_exact_tiles(self):
        q = remove(
            self.plan,
            lambda p: (
                p.measurements[0].sensor_instance_id == RAIN.sensor_instance_id
                and p.observed_at == T
            ),
        )
        q = replace(
            q,
            snapshot=replace(
                q.snapshot, rain_spans=tuple(s for s in q.snapshot.rain_spans if s.end != T)
            ),
        )
        for start, end in ((T - STEP, T - timedelta(minutes=2)), (T - timedelta(minutes=2), T)):
            e = reading_packet(RAIN, end, 0.5, unit="mm", sensor_type="RAINFALL")
            span = cp.RainSpan(
                observation_id=hp.prepare_observations(e.packet)[0].observation.observation_id,
                start=start,
                end=end,
                known_at=end,
                reference="fixture-irregular",
            )
            q = add(q, e)
            q = replace(q, snapshot=replace(q.snapshot, rain_spans=(*q.snapshot.rain_spans, span)))
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_long_history_preserves_stuck_run(self):
        p = self.plan.target.packet
        p.measurements[0].value = 40
        q = replace(self.plan, target=replace(self.plan.target, packet_json=p.model_dump_json()))
        q = add(q, *(reading_packet(A, T - i * STEP, 40) for i in range(6, 20)))
        row = runtime(q, hp.prepare_observations(p)[0])
        self.assertTrue(row.ready)
        self.assertEqual(row.model_vector()[5], 20)
        self.assertEqual(row.model_vector()[-1], 12)

    def test_same_packet_peer(self):
        p = self.plan.target.packet
        p.measurements.append(
            p.measurements[0].model_copy(
                update={"sensor_instance_id": B.sensor_instance_id, "value": 43.0}
            )
        )
        q = remove(
            self.plan,
            lambda p: (
                p.measurements[0].sensor_instance_id == B.sensor_instance_id and p.observed_at == T
            ),
        )
        q = replace(q, target=replace(q.target, packet_json=p.model_dump_json()))
        self.assertEqual(self.result(q).model_vector(), self.result().model_vector())

    def test_unknown_rain_unit(self):
        s = self.plan.snapshot
        e = next(
            e
            for e in s.accepted
            if e.packet.measurements[0].sensor_instance_id == RAIN.sensor_instance_id
            and e.packet.observed_at == T
        )
        p = e.packet
        p.measurements[0].unit = "mm/h"
        q = replace(
            self.plan,
            snapshot=replace(
                s,
                accepted=tuple(
                    replace(e, packet_json=p.model_dump_json()) if x == e else x for x in s.accepted
                ),
            ),
        )
        self.assertFalse(self.result(q).ready)

    def test_no_rain_mapping_no_assumption(self):
        q = replace(self.plan, snapshot=replace(self.plan.snapshot, rain_spans=()))
        self.assertEqual(cp.prepare_context(q, self.reading).rainfall_history, ())
        self.assertFalse(self.result(q).ready)

    def test_bad_route_scope(self):
        r = self.plan.routes[0]
        q = replace(self.plan, routes=(replace(r, topology=hp.NeighbourTopology(B, (A, C))),))
        with self.assertRaisesRegex(hp.BlockedPacket, "ROUTE"):
            self.result(q)

    def test_future_config(self):
        q = replace(self.plan, routes=(replace(self.plan.routes[0], known_at=T + STEP),))
        self.assertIsNone(cp.prepare_context(q, self.reading))

    def test_copy_safety(self):
        s = cp.InMemoryPlanSource((self.plan,))
        d = s.get_plan(None, self.plan.target.packet.packet_id).delivery()
        d.original.measurements[0].value = 100
        ctx = cp.prepare_context(self.plan, self.reading)
        ctx.manifest["features"].clear()
        self.assertTrue(self.result().ready)

    def test_bindings_and_retry(self):
        item = SimpleNamespace(
            packet=self.plan.target.packet,
            observation_id=self.plan.target.accepted_id,
            c4_assessment_id=self.plan.target.c4_assessment_id,
        )
        session = Mock()
        stage = Mock(return_value="fixture-batch")
        b = cp.ContextBindings(cp.InMemoryPlanSource((self.plan,)), stage)
        service = Mock()
        service.assess.side_effect = lambda q: F["simulated"](q)[0]
        processor = hp.C1Processor(service, b, SourceOrigin.SIMULATED)
        with patch.object(hp, "_persist"), patch.object(hp, "_publish"):
            self.assertEqual(processor(session, item), "fixture-batch")
            self.assertEqual(processor(session, item), "fixture-batch")
        first, second = [call.args[1] for call in stage.call_args_list]
        self.assertEqual(first.results[0].assessment, second.results[0].assessment)
        self.assertEqual(first.results[0].evidence, second.results[0].evidence)
        self.assertIs(stage.call_args.args[0], session)

    def test_wrong_handoff(self):
        b = cp.ContextBindings(cp.InMemoryPlanSource((self.plan,)), Mock())
        with self.assertRaisesRegex(hp.BlockedPacket, "HANDOFF"):
            b.resolve(
                None,
                SimpleNamespace(
                    packet=self.plan.target.packet,
                    observation_id="wrong",
                    c4_assessment_id=self.plan.target.c4_assessment_id,
                ),
            )

    def test_changed_delivery(self):
        b = cp.ContextBindings(cp.InMemoryPlanSource((self.plan,)), Mock())
        with self.assertRaisesRegex(hp.BlockedPacket, "PLAN_CHANGED"):
            b.context(None, replace(self.plan.delivery(), as_of=T + STEP), self.reading)

    def test_cold_start_no_ack(self):
        q = replace(self.plan, snapshot=cp.Snapshot(reference="empty", accepted=()))
        item = SimpleNamespace(
            packet=q.target.packet,
            observation_id=q.target.accepted_id,
            c4_assessment_id=q.target.c4_assessment_id,
        )
        stage = Mock()
        service = Mock()
        service.assess.side_effect = lambda r: F["simulated"](r)[0]
        proc = hp.C1Processor(
            service, cp.ContextBindings(cp.InMemoryPlanSource((q,)), stage), SourceOrigin.SIMULATED
        )
        with patch.object(hp, "_persist") as persist, patch.object(hp, "_publish") as publish:
            with self.assertRaises(AssessmentBlocked):
                proc(Mock(), item)
        stage.assert_not_called()
        persist.assert_not_called()
        publish.assert_not_called()


def demonstrate():
    plan, reading = fixture()
    print("SIMULATED accepted measurements only; no predictor/database")
    row = runtime(plan, reading)
    print("complete:", row.ready, row.context_status.value, row.diagnostics())
    cold = replace(plan, snapshot=cp.Snapshot(reference="cold", accepted=()))
    row = runtime(cold, reading)
    print("cold:", row.ready, row.reason_codes)
    late = add(plan, reading_packet(A, T - STEP, 99, suffix="-late", accepted=T + STEP))
    print(
        "late record excluded:",
        runtime(late, reading).model_vector() == runtime(plan, reading).model_vector(),
    )
