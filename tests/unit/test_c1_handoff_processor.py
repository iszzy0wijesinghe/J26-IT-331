"""No database or native dependencies. Actual C1.5 with simulated predictions."""

import runpy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from components.c1_credibility import handoff_processor as hp
from components.c1_credibility.assessment_service import AssessmentBlocked
from shared.contracts.telemetry import MeasurementEntry
from shared.enums import SourceOrigin
from shared.telemetry.identifiers import make_observation_id

F = runpy.run_path(str(Path(__file__).with_name("test_c1_assessment_service.py")))
D = F["DATA"]


def mixed():
    packet = D["example"]()["packet"]
    packet.transport.rssi_dbm = -70
    packet.measurements.insert(
        0,
        MeasurementEntry(sensor_instance_id="temp", sensor_type="temperature", value=21, unit="C"),
    )
    packet.measurements.append(
        packet.measurements[1].model_copy(
            update={"sensor_instance_id": "A2", "channel": "probe2", "value": 43.0}
        )
    )
    return packet


def context(r):
    d = D["example"]()
    if r.observation.sensor_instance_id == "A2":
        d["topology"] = hp.NeighbourTopology(D["B"], (D["A"], D["C"]))
        d["current_neighbours"] = [D["slot"](D["A"], 44), D["slot"](D["C"], 39)]
    return hp.Context(
        assessment_id="fixture-" + r.observation.observation_id,
        **{k: d[k] for k in hp.Context.__annotations__ if k != "assessment_id"},
    )


class TestHandoff(TestCase):
    def setUp(self):
        self.packet = mixed()
        self.session = Mock(spec=["in_transaction"])
        self.session.in_transaction.return_value = True
        self.item = SimpleNamespace(
            observation_id="accepted",
            c4_assessment_id="c4",
            packet=self.packet.model_copy(deep=True),
        )
        self.item.packet.transport.rssi_dbm = None
        self.b = Mock()
        self.b.resolve.return_value = hp.Delivery(
            original=self.packet, available_at=D["T"], as_of=D["T"]
        )
        self.b.context.side_effect = lambda s, d, r: context(r)
        self.b.stage_results.return_value = "fixture-batch"
        self.service = Mock()
        self.service.assess.side_effect = lambda q: F["simulated"](q)[0]
        self.processor = hp.C1Processor(self.service, self.b, SourceOrigin.SIMULATED)
        self.persist = self.enterContext(patch.object(hp, "_persist"))
        self.publish = self.enterContext(patch.object(hp, "_publish"))

    def process(self):
        return self.processor(self.session, self.item)

    def blocked(self, code):
        with self.assertRaisesRegex(hp.BlockedPacket, code):
            self.process()
        self.publish.assert_not_called()

    def test_projection(self):
        a, b, c = hp.prepare_observations(self.packet)
        self.assertEqual([x.index for x in (a, b, c)], [0, 1, 2])
        self.assertEqual(c.channel, "probe2")
        for r in (a, b, c):
            o = r.observation
            self.assertEqual(o.observation_id, make_observation_id("p1", r.index))
            for k, v in o.model_dump(exclude={"observation_id"}).items():
                source = (
                    self.packet if hasattr(self.packet, k) else self.packet.measurements[r.index]
                )
                self.assertEqual(v, getattr(source, k))
        b.observation.value = 1
        self.assertEqual(self.packet.measurements[1].value, 44)

    def test_mixed(self):
        self.assertEqual(self.process(), "fixture-batch")
        s, batch = self.b.stage_results.call_args.args
        self.assertIs(s, self.session)
        self.assertEqual((batch.accepted_id, batch.c4_assessment_id), ("accepted", "c4"))
        self.assertEqual(len(batch.readings), 3)
        self.assertEqual(
            [x.assessment.observation_id for x in batch.results],
            [make_observation_id("p1", i) for i in (1, 2)],
        )
        self.persist.assert_called_once_with(s, self.packet, batch.readings)
        self.publish.assert_called_once_with(s, batch.results)
        self.assertEqual(self.service.assess.call_count, 2)

    def test_retry_stable_ids(self):
        self.process()
        self.process()
        x, y = [call.args[1] for call in self.publish.call_args_list]
        self.assertEqual([r.evidence.event_id for r in x], [r.evidence.event_id for r in y])

    def test_scope(self):
        self.processor = replace(self.processor, origin=SourceOrigin.EXTERNAL)
        self.blocked("ORIGIN")
        self.b.resolve.assert_not_called()

    def test_transaction(self):
        self.session.in_transaction.return_value = False
        self.blocked("TRANSACTION")

    def test_identity(self):
        self.item.observation_id = " "
        self.blocked("INVALID_HANDOFF")

    def test_conflict(self):
        self.item.packet.measurements.reverse()
        self.blocked("PROJECTION")

    def test_future(self):
        self.b.resolve.return_value = replace(
            self.b.resolve.return_value, as_of=datetime.now(UTC) + timedelta(days=1)
        )
        self.blocked("CUTOFF")

    def test_no_target(self):
        for p in (self.packet, self.item.packet):
            p.measurements = p.measurements[:1]
        self.blocked("NO_MOISTURE")
        self.service.assess.assert_not_called()

    def test_duplicate(self):
        for p in (self.packet, self.item.packet):
            p.measurements[-1].sensor_instance_id = "A1"
        self.blocked("AMBIGUOUS")

    def test_fraction(self):
        for p in (self.packet, self.item.packet):
            p.measurements[1].unit = "fraction"
            p.measurements[1].value = 0.42
        self.blocked("PERCENT")
        self.service.assess.assert_not_called()

    def test_raw_only(self):
        for p in (self.packet, self.item.packet):
            p.measurements[1].value = None
        self.blocked("PERCENT")

    def test_no_context(self):
        self.b.context.side_effect = lambda *args: None
        self.blocked("CONTEXT")

    def test_duplicate_assessment(self):
        self.b.context.side_effect = lambda s, d, r: replace(context(r), assessment_id="dup")
        self.blocked("INVALID_ASSESSMENT")

    def test_second_fails_atomically(self):
        self.b.context.side_effect = lambda s, d, r: (
            context(r) if r.index == 1 else replace(context(r), voltage_mapping=None)
        )
        with self.assertRaises(AssessmentBlocked):
            self.process()
        self.persist.assert_not_called()
        self.b.stage_results.assert_not_called()
        self.publish.assert_not_called()

    def test_no_receipt(self):
        self.b.stage_results.return_value = " "
        self.blocked("MISSING_BATCH")

    def test_staging_error(self):
        self.b.stage_results.side_effect = RuntimeError("store failed")
        with self.assertRaisesRegex(RuntimeError, "store failed"):
            self.process()
        self.publish.assert_not_called()

    def test_evidence_error(self):
        self.publish.side_effect = RuntimeError("flush failed")
        with self.assertRaisesRegex(RuntimeError, "flush failed"):
            self.process()
