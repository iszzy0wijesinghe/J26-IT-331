"""Synthetic predictor responses with real C1 assembly. SQLite uses the standard library."""

import json
import runpy
import sqlite3
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from components.c1_credibility import assessment_persistence as ap
from components.c1_credibility import context_provider as cp
from components.c1_credibility import handoff_processor as hp
from shared.enums import SourceOrigin

F = runpy.run_path(str(Path(__file__).with_name("test_c1_context_provider.py")))


def scenario():
    plan, _ = F["fixture"]()
    packet = plan.target.packet
    packet.measurements.append(
        packet.measurements[0].model_copy(update={"sensor_instance_id": "A2", "value": 43.0})
    )
    plan = F["remove"](
        plan, lambda p: p.measurements[0].sensor_instance_id == "A2" and p.observed_at == F["T"]
    )
    second = hp.prepare_observations(packet)[1]
    route = replace(
        plan.routes[0],
        assessment_id="second",
        observation_id=second.observation.observation_id,
        topology=hp.NeighbourTopology(F["B"], (F["A"], F["C"])),
    )
    return replace(
        plan,
        target=replace(plan.target, packet_json=packet.model_dump_json()),
        routes=(*plan.routes, route),
    )


def item(plan):
    return SimpleNamespace(
        packet=plan.target.packet,
        observation_id=plan.target.accepted_id,
        c4_assessment_id=plan.target.c4_assessment_id,
    )


def sample(plan):
    service = Mock()
    service.assess.side_effect = lambda q: F["F"]["simulated"](q)[0]
    return service


def batch_for(plan):
    capture = Mock(return_value="fixture")
    bindings = cp.ContextBindings(cp.InMemoryPlanSource((ap.identify(plan),)), capture)
    with patch.object(hp, "_persist"), patch.object(hp, "_publish"):
        hp.C1Processor(sample(plan), bindings, SourceOrigin.SIMULATED)(Mock(), item(plan))
    return capture.call_args.args[1]


class Local:
    is_active = True

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS fixture (oid TEXT PRIMARY KEY, "
            "aid TEXT UNIQUE, ref TEXT, body TEXT)"
        )
        self.db.execute("BEGIN")

    def in_transaction(self):
        return self.db.in_transaction

    def flush(self):
        pass

    def find(self, s, oid):
        row = s.db.execute("SELECT * FROM fixture WHERE oid=?", (oid,)).fetchone()
        return ap.Document(*row) if row else None

    def add(self, s, r):
        s.db.execute(
            "INSERT INTO fixture VALUES (?,?,?,?)",
            (r.observation_id, r.assessment_id, r.reference, r.body),
        )

    def count(self):
        return self.db.execute("SELECT COUNT(*) FROM fixture").fetchone()[0]


class TestPersistence(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plan = ap.identify(scenario())
        cls.batch = batch_for(cls.plan)

    def setUp(self):
        self.s = Local(":memory:")
        self.addCleanup(self.s.db.close)

    def write(self, batch=None):
        return ap.stage(self.s, self.plan, batch or self.batch, self.s)

    def test_stable_key(self):
        self.assertEqual(ap.identify(self.plan), self.plan)
        self.assertEqual(ap.identify(scenario()), self.plan)
        a, b = self.plan.routes
        self.assertNotEqual(a.assessment_id, b.assessment_id)
        self.assertLessEqual(len(a.assessment_id) + 3, 128)

    def test_reference_namespace(self):
        self.assertNotEqual(ap.assessment_id("abc"), ap.processing_reference("abc"))

    def test_blank(self):
        for key in ("", " ", None):
            with self.assertRaises(ValueError):
                ap.assessment_id(key)

    def test_complete(self):
        ref = self.write()
        self.assertEqual(self.s.count(), 2)
        for n, r in enumerate(self.batch.results):
            doc = self.s.find(self.s, r.assessment.observation_id)
            self.assertEqual(doc.reference, ref)
            body = json.loads(doc.body)
            self.assertEqual(body["measurement_index"], n)
            self.assertEqual(body["assessment"], r.assessment.model_dump(mode="json"))
            self.assertEqual(
                body["trace"]["observation"], r.trace.observation.model_dump(mode="json")
            )
            self.assertEqual(body["trace"]["test_run_id"], "demo")
            self.assertEqual(body["trace"]["source_origin"], "SIMULATED")
            self.assertEqual(body["c4_assessment_id"], self.batch.c4_assessment_id)
            self.assertEqual(body["model"]["model_sha256"], r.model.model_sha256)
            self.assertEqual(body["evidence"], r.evidence.model_dump(mode="json"))
            self.assertEqual(body["snapshot_reference"], self.plan.snapshot.reference)

    def test_exact_duplicate(self):
        self.assertEqual(self.write(), self.write())
        self.assertEqual(self.s.count(), 2)

    def test_conflict(self):
        self.write()
        self.s.db.execute("UPDATE fixture SET body='changed'")
        with self.assertRaisesRegex(hp.BlockedPacket, "CONFLICT"):
            self.write()

    def test_partial_existing(self):
        self.write()
        self.s.db.execute("DELETE FROM fixture WHERE rowid=1")
        with self.assertRaisesRegex(hp.BlockedPacket, "CONFLICT"):
            self.write()
        self.assertEqual(self.s.count(), 1)

    def test_bad_batch(self):
        b = self.batch
        for change in [
            dict(accepted_id="bad"),
            dict(c4_assessment_id="bad"),
            dict(results=b.results[:1]),
            dict(readings=b.readings[::-1]),
            dict(results=b.results[::-1]),
        ]:
            with self.subTest(fields=list(change)), self.assertRaises(hp.BlockedPacket):
                self.write(replace(b, **change))
        self.assertEqual(self.s.count(), 0)

    def test_invalid_result(self):
        first, r = self.batch.results
        for k, v in [
            ("test_run_id", "wrong"),
            ("correlation_id", "bad"),
            ("confidence", 0.2),
            ("class_probabilities", {ap.C1CredibilityLabel.CLEAN: 1.0}),
            ("assessment_id", "alien"),
            ("model_version", "wrong"),
        ]:
            a = r.assessment.model_copy(update={k: v})
            with self.subTest(k=k), self.assertRaises((hp.BlockedPacket, ValueError)):
                self.write(replace(self.batch, results=(first, replace(r, assessment=a))))
        self.assertEqual(self.s.count(), 0)

    def test_bad_trace_or_evidence(self):
        first, r = self.batch.results
        for invalid in [
            replace(r, trace=replace(r.trace, as_of=F["T"] + F["STEP"])),
            replace(r, trace=replace(r.trace, c4_assessment_id="other")),
            replace(r, evidence=first.evidence),
            replace(r, model=replace(r.model, model_sha256="bad")),
        ]:
            with self.assertRaises(hp.BlockedPacket):
                self.write(replace(self.batch, results=(first, invalid)))
        self.assertEqual(self.s.count(), 0)

    def test_no_transaction(self):
        self.s.db.rollback()
        with self.assertRaisesRegex(hp.BlockedPacket, "ACTIVE_TRANSACTION"):
            self.write()

    def test_missing_readback(self):
        with patch.object(self.s, "add"), self.assertRaisesRegex(hp.BlockedPacket, "READBACK"):
            self.write()

    def test_second_insert_failure(self):
        self.s.db.execute(
            "CREATE TRIGGER fail BEFORE INSERT ON fixture "
            "WHEN (SELECT COUNT(*) FROM fixture)>0 BEGIN SELECT RAISE(ABORT,'forced'); END"
        )
        with self.assertRaises(sqlite3.IntegrityError):
            self.write()
        self.assertTrue(self.s.in_transaction())
        self.s.db.rollback()
        self.assertEqual(self.s.count(), 0)
        self.s.db.execute("BEGIN")
        self.write()
        self.assertEqual(self.s.count(), 2)

    def test_source_read_once(self):
        source = Mock()
        source.get_plan.return_value = self.plan
        proc = ap.PersistentProcessor(sample(self.plan), source, self.s, SourceOrigin.SIMULATED)
        with patch.object(hp, "_persist"), patch.object(hp, "_publish") as publish:
            self.assertEqual(
                proc(self.s, item(self.plan)), ap.processing_reference(self.batch.accepted_id)
            )
            source.get_plan.assert_called_once()
            with self.assertRaisesRegex(hp.BlockedPacket, "ALREADY_STAGED"):
                proc(self.s, item(self.plan))
            publish.assert_called_once()

    def test_missing_plan(self):
        proc = ap.PersistentProcessor(
            sample(self.plan), cp.InMemoryPlanSource(()), self.s, SourceOrigin.SIMULATED
        )
        with self.assertRaisesRegex(hp.BlockedPacket, "UNAVAILABLE"):
            proc(self.s, item(self.plan))

    def test_foreign_origin(self):
        proc = ap.PersistentProcessor(sample(self.plan), Mock(), self.s, SourceOrigin.PHYSICAL_DEMO)
        with self.assertRaisesRegex(hp.BlockedPacket, "ORIGIN"):
            proc(self.s, item(self.plan))

    def test_pin_across_reconstruction(self):
        pin = ap.plan_digest(self.plan)
        source = ap.PinnedSource(cp.InMemoryPlanSource((scenario(),)), lambda session, key: pin)
        self.assertEqual(
            ap.identify(source.get_plan(self.s, self.plan.target.packet.packet_id)), self.plan
        )

    def test_missing_pin(self):
        source = ap.PinnedSource(Mock(), lambda session, key: None)
        with self.assertRaisesRegex(hp.BlockedPacket, "PIN_UNAVAILABLE"):
            source.get_plan(self.s, self.plan.target.packet.packet_id)

    def test_changed_context_same_delivery(self):
        snap = self.plan.snapshot
        changed = replace(self.plan, snapshot=replace(snap, accepted=snap.accepted[1:]))
        self.assertEqual(changed.delivery(), self.plan.delivery())
        source = ap.PinnedSource(
            cp.InMemoryPlanSource((changed,)), lambda session, key: ap.plan_digest(self.plan)
        )
        with self.assertRaisesRegex(hp.BlockedPacket, "PLAN_MISMATCH"):
            source.get_plan(self.s, self.plan.target.packet.packet_id)

    def test_file_reopen(self):
        demonstrate()


def demonstrate():
    plan = ap.identify(scenario())
    batch = batch_for(plan)
    with TemporaryDirectory() as root:
        path = Path(root) / "isolated.sqlite"
        s = Local(path)
        try:
            ref = ap.stage(s, plan, batch, s)
            assert s.count() == 2
            s.db.rollback()
            assert s.count() == 0
            s.db.execute("BEGIN")
            assert ap.stage(s, plan, batch, s) == ref
            s.db.commit()
        finally:
            s.db.close()
        other = Local(path)
        try:
            assert ap.stage(other, plan, batch, other) == ref and other.count() == 2
            print("SIMULATED predictor | SQLite rollback 0 | retry + reopen 2 | duplicate 2", ref)
        finally:
            other.db.close()
