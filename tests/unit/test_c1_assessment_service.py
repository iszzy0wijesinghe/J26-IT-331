"""Controlled predictor fixtures only. No model, database, or receipt writes."""

import runpy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from components.c1_credibility import assessment_service as svc
from components.c1_credibility.inference_adapter import InferenceError, ModelIdentity
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.common import ProcessingError
from shared.contracts.evidence import EvidenceEvent
from shared.enums import AssessmentContext, C1ContextStatus, C1CredibilityLabel, ProcessingStatus

F = runpy.run_path(str(Path(__file__).with_name("test_c1_inference_adapter.py")))
DATA = F["FIX"]
T = DATA["T"]
LATER = T + timedelta(seconds=3)


def request(**changes):
    data = DATA["example"]()
    data.update(
        assessment_id="c1-obs-1",
        c4_assessment_id="accepted-c4-1",
        assessment_context=AssessmentContext.RUNTIME,
    )
    data.update(changes)
    return svc.AssessmentRequest(**data)


def simulated(req, scores=(0.15, 0.75, 0.10)):
    adapter, backend = F["fake"](scores)
    with patch.object(svc, "C1InferenceAdapter", return_value=adapter):
        result = svc.AssessmentService(Path("."), clock=lambda: LATER).assess(req)
    return result, backend


class TestAssessment(TestCase):
    def test_classes_and_probabilities(self):
        for i, label in enumerate(("CLEAN", "ANOMALY", "VALID_EVENT")):
            scores = [0.1] * 3
            scores[i] = 0.8
            r = svc.require_assessed(simulated(request(), scores)[0])
            a = r.assessment
            self.assertIs(a.credibility_label, C1CredibilityLabel(label))
            self.assertEqual(a.confidence, 0.8)
            self.assertEqual(a.class_probabilities[a.credibility_label], a.confidence)
            self.assertAlmostEqual(sum(a.class_probabilities.values()), 1.0)
            self.assertIs(a.processing_status, ProcessingStatus.OK)
            self.assertEqual(C1CredibilityAssessment.model_validate_json(a.model_dump_json()), a)

    def test_identity_timing_and_provenance(self):
        q = request()
        r = simulated(q)[0]
        a = r.assessment
        self.assertEqual(a.generated_at, LATER)
        self.assertEqual(a.observation_id, "sensor-reading-1")
        self.assertEqual(a.test_run_id, "demo")
        self.assertEqual(a.correlation_id, "trace")
        self.assertEqual(r.trace.c4_assessment_id, "accepted-c4-1")
        self.assertEqual(r.trace.packet_id, "p1")
        self.assertEqual(r.trace.observation.received_at, T)
        self.assertEqual(r.trace.observation.observed_at, T)
        self.assertEqual(r.trace.available_at, T)
        self.assertEqual(r.trace.as_of, T)
        self.assertEqual(r.trace.voltage_reference, "SIMULATED-FIXTURE-ONLY")
        self.assertEqual(r.model, ModelIdentity())
        self.assertEqual(a.model_version, r.model.model_version)

    def test_unchanged_and_detached(self):
        q = request()
        original = q.observation.model_dump_json()
        r = simulated(q)[0]
        self.assertEqual(q.observation.model_dump_json(), original)
        q.observation.value = 10
        self.assertEqual(r.trace.observation.value, 44)

    def test_real_core_projection(self):
        q = request(assessment_context=AssessmentContext.RETROSPECTIVE)
        r = simulated(q)[0]
        e = EvidenceEvent.model_validate_json(r.evidence.model_dump_json())
        self.assertEqual(e.event_id, "C1:c1-obs-1")
        self.assertEqual(e.event_type, "ASSESSMENT")
        self.assertEqual(e.component, "C1")
        self.assertEqual(e.occurred_at, LATER)
        self.assertEqual(e.packet_id, "p1")
        self.assertEqual(e.source_origin, q.packet.source_origin)
        self.assertEqual(e.payload["assessment_context"], "RETROSPECTIVE")
        self.assertEqual(e.payload["observation_observed_at"], T.isoformat())
        self.assertNotIn("c4_assessment_id", e.payload)

    def test_retry_identity(self):
        q = request()
        self.assertEqual(simulated(q)[0].evidence.event_id, simulated(q)[0].evidence.event_id)

    def test_partial_context_success_is_ok(self):
        q = request()
        top = replace(q.topology, neighbours=(*q.topology.neighbours, DATA["D"]))
        r = simulated(replace(q, topology=top))[0]
        self.assertIs(r.assessment.context_status, C1ContextStatus.PARTIAL)
        self.assertIs(r.assessment.processing_status, ProcessingStatus.OK)
        self.assertIn("NEIGHBOURS_UNAVAILABLE", r.assessment.reason_codes)

    def test_lazy_reuse(self):
        adapter, backend = F["fake"]([0, 1, 0])
        with patch.object(svc, "C1InferenceAdapter", return_value=adapter) as factory:
            service = svc.AssessmentService(Path("."), clock=lambda: LATER)
            service.assess(request())
            service.assess(request())
        self.assertEqual(factory.call_count, 1)
        self.assertEqual(backend.call_count, 2)

    def failure(self, q, code):
        with (
            patch.object(svc, "C1InferenceAdapter") as loader,
            patch.object(svc, "from_c1") as publish,
        ):
            r = svc.AssessmentService(Path("."), clock=lambda: LATER).assess(q)
        loader.assert_not_called()
        publish.assert_not_called()
        self.assertIsInstance(r, svc.AssessmentFailure)
        self.assertEqual(r.error.error_code, code)
        self.assertIsInstance(r.error, ProcessingError)
        self.assertFalse(hasattr(r, "assessment"))
        self.assertFalse(hasattr(r, "evidence"))
        with self.assertRaises(svc.AssessmentBlocked) as caught:
            svc.require_assessed(r)
        self.assertIs(caught.exception.failure, r)
        return r

    def test_missing_observation(self):
        r = self.failure(request(observation=None), "OBSERVATION_UNAVAILABLE")
        self.assertIsNone(r.trace.observation)
        self.assertIs(r.error.status, ProcessingStatus.INSUFFICIENT_DATA)

    def test_missing_measurement(self):
        q = request()
        q.packet.measurements.clear()
        self.failure(q, "MEASUREMENT_UNAVAILABLE")

    def test_missing_voltage(self):
        r = self.failure(request(voltage_mapping=None), "RUNTIME_NOT_READY")
        self.assertIn("VOLTAGE_MAPPING_UNCONFIRMED", r.reason_codes)
        self.assertIn("device_voltage", r.missing_features)

    def test_raw_only(self):
        q = request()
        q.observation.value = None
        q.packet.measurements[0].value = None
        r = self.failure(q, "RUNTIME_NOT_READY")
        self.assertIn("TARGET_VALUE_UNAVAILABLE", r.reason_codes)

    def test_insufficient_context(self):
        for field in ("moisture_history", "current_neighbours", "rainfall_history"):
            with self.subTest(field=field):
                r = self.failure(request(**{field: []}), "RUNTIME_NOT_READY")
                self.assertIs(r.trace.context_status, C1ContextStatus.INSUFFICIENT_CONTEXT)

    def test_stale(self):
        q = request(
            current_neighbours=[DATA["slot"](DATA["B"], 43), DATA["slot"](DATA["C"], 40, 3)]
        )
        r = self.failure(q, "RUNTIME_NOT_READY")
        self.assertIs(r.trace.context_status, C1ContextStatus.STALE_CONTEXT)

    def test_invalid_manifest(self):
        self.failure(request(manifest={}), "INVALID_ASSEMBLY_INPUT")

    def test_cross_packet(self):
        q = request()
        q.observation.packet_id = "other"
        self.failure(q, "INVALID_ASSEMBLY_INPUT")

    def test_invalid_envelope(self):
        for change in (
            dict(assessment_id=" "),
            dict(assessment_id="x" * 126),
            dict(c4_assessment_id=""),
            dict(as_of=T - timedelta(seconds=1)),
            dict(as_of=T.replace(tzinfo=None)),
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                simulated(request(**change))

    def test_no_backdating(self):
        with self.assertRaises(ValueError):
            simulated(request(as_of=LATER + timedelta(seconds=1)))

    def test_missing_artifact(self):
        with TemporaryDirectory() as d:
            r = svc.AssessmentService(Path(d), clock=lambda: LATER).assess(request())
        self.assertIs(r.error.status, ProcessingStatus.MODEL_UNAVAILABLE)
        self.assertEqual(r.error.error_code, "MODEL_MISSING")

    def test_invalid_artifact(self):
        with TemporaryDirectory() as d:
            (Path(d) / f"{ModelIdentity().model_version}.json").write_bytes(b"bad")
            r = svc.AssessmentService(Path(d), clock=lambda: LATER).assess(request())
        self.assertIs(r.error.status, ProcessingStatus.INVALID_SCHEMA)
        self.assertFalse(r.error.retryable)

    def test_dependency_retry_without_caching_failure(self):
        error = InferenceError(ProcessingStatus.DEPENDENCY_UNAVAILABLE, "XGBOOST_IMPORT_FAILED")
        with patch.object(svc, "C1InferenceAdapter", side_effect=[error, F["fake"]([1, 0, 0])[0]]):
            service = svc.AssessmentService(Path("."), clock=lambda: LATER)
            first = service.assess(request())
            self.assertTrue(first.error.retryable)
            self.assertIsInstance(service.assess(request()), svc.Assessed)

    def test_bad_backend_scores(self):
        r = simulated(request(), [0, 0, 0])[0]
        self.assertEqual(r.error.error_code, "INVALID_PROBABILITIES")
        self.assertIs(r.error.status, ProcessingStatus.PROCESSING_ERROR)

    def test_prediction_exception(self):
        adapter, backend = F["fake"](None)
        backend.side_effect = RuntimeError("PRIVATE")
        with patch.object(svc, "C1InferenceAdapter", return_value=adapter):
            r = svc.AssessmentService(Path("."), clock=lambda: LATER).assess(request())
        self.assertEqual(r.error.error_code, "XGBOOST_PREDICT_FAILED")
        self.assertNotIn("PRIVATE", repr(r))

    def test_reject_wrong_prediction(self):
        base = F["fake"]([0.1, 0.8, 0.1])[0].predict(DATA["build"]())
        for change in (
            dict(observation_id="other"),
            dict(confidence=float("nan")),
            dict(confidence=0.7),
            dict(class_probabilities={}),
            dict(credibility_label=C1CredibilityLabel.CLEAN),
            dict(model=replace(base.model, best_iteration=97)),
            dict(voltage_reference="other"),
            dict(test_run_id="other"),
        ):
            with self.subTest(change=change), patch.object(svc, "C1InferenceAdapter") as loader:
                loader.return_value.predict.return_value = replace(base, **change)
                r = svc.AssessmentService(Path("."), clock=lambda: LATER).assess(request())
                self.assertEqual(r.error.error_code, "INVALID_PREDICTION")

    def test_evidence_error_propagates(self):
        with (
            patch.object(svc, "from_c1", side_effect=RuntimeError("publisher")),
            self.assertRaisesRegex(RuntimeError, "publisher"),
        ):
            simulated(request())

    def test_guard_stops_acknowledgement(self):
        receipt = Mock()

        def callback():
            result = simulated(request(voltage_mapping=None))[0]
            svc.require_assessed(result)
            receipt()

        with self.assertRaises(svc.AssessmentBlocked):
            callback()
        receipt.assert_not_called()


def demonstrate():
    print("SIMULATED PREDICTORS ONLY - no database or native execution")
    for label, scores in [
        ("CLEAN", [0.8, 0.1, 0.1]),
        ("ANOMALY", [0.15, 0.75, 0.10]),
        ("VALID_EVENT", [0.05, 0.05, 0.90]),
    ]:
        r = svc.require_assessed(simulated(request(assessment_id="demo-" + label), scores)[0])
        print(
            r.assessment.credibility_label.value,
            r.assessment.confidence,
            r.assessment.processing_status.value,
            r.evidence.event_id,
        )
    for q in (
        request(voltage_mapping=None),
        request(observation=None),
        request(rainfall_history=[]),
    ):
        failure, backend = simulated(q)
        print(failure.error.status.value, failure.reason_codes, "calls", backend.call_count)
