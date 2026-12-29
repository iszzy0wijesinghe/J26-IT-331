"""Composition test doubles only; existing C1 assembly is exercised without DB I/O."""

import json
import runpy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from components.c1_credibility import assessment_persistence as ap
from components.c1_credibility import context_provider as cp
from components.c1_credibility import downstream_eligibility as de
from components.c1_credibility import handoff_processor as hp
from components.c1_credibility import runtime_integration as ri
from shared.contracts.c4_trust import C4TrustAssessment
from shared.enums import C1CredibilityLabel, RecoveryProvenance, SourceOrigin

F = runpy.run_path(str(Path(__file__).with_name("test_c1_assessment_persistence.py")))


@pytest.fixture
def plan():
    return F["scenario"]()


def processor(plan, *, source=None, pin=None, service=None, manifest=None):
    return ri.RuntimeProcessor(
        service or F["sample"](plan),
        ap.PinnedSource(
            source or cp.InMemoryPlanSource((plan,)),
            pin or Mock(return_value=ap.plan_digest(plan)),
        ),
        Mock(),
        SourceOrigin.SIMULATED,
        "demo",
        manifest or plan.manifest_json,
    )


def test_composition_delegates_original_session_and_plan(plan):
    proc = processor(plan)
    session = Mock()
    item = F["item"](plan)
    with (
        patch.object(ri, "original_packet", return_value=plan.target.packet),
        patch.object(ri, "PersistentProcessor") as inner,
    ):
        inner.return_value.return_value = "ref"
        assert proc(session, item) == "ref"
        inner.return_value.assert_called_once_with(session, item)
        assert inner.call_args.args[1].get_plan(session, item.packet.packet_id) == plan
        assert inner.call_args.args[2] is proc.store


@pytest.mark.parametrize(
    "case,code",
    [
        ("transaction", "ACTIVE_TRANSACTION_REQUIRED"),
        ("scope", "DELIVERY_SCOPE_MISMATCH"),
        ("missing_pin", "RETRY_PIN_UNAVAILABLE"),
        ("changed_pin", "RETRY_PLAN_MISMATCH"),
        ("wrong_original", "C4_PROJECTION_MISMATCH"),
        ("wrong_accepted", "AUTHORITATIVE_PLAN_MISMATCH"),
        ("wrong_manifest", "PLAN_MANIFEST_MISMATCH"),
        ("non_target", "NO_MOISTURE_TARGET"),
    ],
)
def test_blocked_never_calls_persistence(plan, case, code):
    session = Mock()
    original = plan.target.packet
    item = F["item"](plan)
    kwargs = {}
    if case == "transaction":
        session.in_transaction.return_value = False
    elif case == "scope":
        item.packet = item.packet.model_copy(update={"test_run_id": "other"})
    elif case == "missing_pin":
        kwargs["pin"] = Mock(return_value=None)
    elif case == "changed_pin":
        kwargs["pin"] = Mock(return_value="different")
    elif case == "wrong_original":
        original = original.model_copy(update={"zone_id": "other"})
    elif case == "wrong_accepted":
        item.observation_id = "other"
    elif case == "wrong_manifest":
        m = json.loads(plan.manifest_json)
        m["extra"] = "different"
        kwargs["manifest"] = json.dumps(m)
    elif case == "non_target":
        original = original.model_copy(
            update={
                "measurements": [
                    m.model_copy(update={"sensor_type": "RAINFALL"}) for m in original.measurements
                ]
            }
        )
        item.packet = original
    proc = processor(plan, **kwargs)
    with (
        patch.object(ri, "original_packet", return_value=original),
        patch.object(ri, "PersistentProcessor") as inner,
        pytest.raises(ri.DeliveryBlocked, match=code) as err,
    ):
        proc(session, item)
    assert err.value.packet_id == original.packet_id
    inner.assert_not_called()
    proc.service.assess.assert_not_called()


def test_cold_start_returns_no_success(plan):
    cold = replace(plan, snapshot=replace(plan.snapshot, accepted=(), rain_spans=()))
    proc = processor(cold)
    item = F["item"](cold)
    with (
        patch.object(ri, "original_packet", return_value=cold.target.packet),
        patch.object(hp, "_persist") as persist,
        patch.object(hp, "_publish") as publish,
        pytest.raises(ri.DeliveryBlocked, match="RUNTIME_NOT_READY"),
    ):
        proc(Mock(), item)
    persist.assert_not_called()
    publish.assert_not_called()
    proc.store.add.assert_not_called()


@pytest.mark.parametrize(
    "reason,status",
    [
        ("NO_MOISTURE_TARGET", "NON_TARGET"),
        ("RUNTIME_NOT_READY", "BLOCKED"),
    ],
)
def test_poll_stops_after_refusal(plan, reason, status):
    worker = Mock()
    worker.process_next.side_effect = ri.DeliveryBlocked(F["item"](plan), reason)
    result = ri.Runtime(worker).poll_once()
    assert result.status == status and result.receipt is None
    assert result.code == reason
    worker.process_next.assert_called_once_with()


@pytest.mark.parametrize("expected", ["DELIVERED", "CONTEXT_ONLY"])
def test_idle_and_receipt(plan, expected):
    worker = Mock()
    receipt = SimpleNamespace(
        packet_id=plan.target.packet.packet_id,
        observation_id=plan.target.accepted_id,
        processing_reference=(
            ap.processing_reference(plan.target.accepted_id)
            if expected == "DELIVERED"
            else "c1-context-rain-v1:" + "a" * 64
        ),
    )
    worker.process_next.side_effect = [None, receipt]
    runtime = ri.Runtime(worker)
    assert runtime.poll_once().status == "IDLE"
    result = runtime.poll_once()
    assert result.status == expected and result.receipt is receipt
    assert result.packet_id == receipt.packet_id
    assert result.accepted_id == receipt.observation_id


def test_unknown_failure_propagates():
    worker = Mock()
    worker.process_next.side_effect = RuntimeError("commit failed")
    with pytest.raises(RuntimeError, match="commit failed"):
        ri.Runtime(worker).poll_once()


def test_simulated_requires_run(plan):
    with pytest.raises(ValueError, match="run required"):
        replace(processor(plan), test_run_id=None)


def gate_for(plan, outcome):
    o = outcome.trace.observation
    return C4TrustAssessment(
        schema_version="1.0",
        assessment_id=plan.target.c4_assessment_id,
        packet_id=o.packet_id,
        device_id=o.device_id,
        trust_label="TRUSTED",
        mandatory_security_pass=True,
        routing_outcome="ACCEPT",
        generated_at=plan.target.accepted_at,
        correlation_id=o.correlation_id,
        test_run_id=o.test_run_id,
    )


def candidate(plan, label):
    plan = ap.identify(plan)
    batch = F["batch_for"](plan)
    result = batch.results[0]
    a = result.assessment.model_copy(
        update={
            "credibility_label": label,
            "confidence": 0.8,
            "class_probabilities": {k: 0.8 if k == label else 0.1 for k in C1CredibilityLabel},
        }
    )
    result = replace(result, assessment=a, evidence=de.from_c1(a, result.trace.observation))
    batch = replace(batch, results=(result, *batch.results[1:]))
    document = ap.documents(plan, batch)[0]
    visible = a.generated_at + timedelta(seconds=1)
    return (
        document,
        result.trace.observation,
        gate_for(plan, result),
        dict(
            origin=SourceOrigin.SIMULATED,
            test_run_id="demo",
            provenance=RecoveryProvenance.DIRECT,
            c1_visible_at=visible,
            as_of=visible,
        ),
    )


@pytest.mark.parametrize("label", list(C1CredibilityLabel))
def test_direct_candidate(plan, label):
    d, o, trust, kwargs = candidate(plan, label)
    r = de.review_direct(d, o, trust, **kwargs)
    assert r.diagnostic_context
    assert r.golden_candidate is (label != C1CredibilityLabel.ANOMALY)


@pytest.mark.parametrize(
    "case",
    [
        "reject",
        "no_gate",
        "other_c4",
        "other_run",
        "other_origin",
        "future",
        "recovered",
        "bad_doc",
        "different_observation",
        "wrong_correlation",
    ],
)
def test_direct_refusal(plan, case):
    d, o, trust, kwargs = candidate(plan, C1CredibilityLabel.CLEAN)
    if case == "reject":
        trust = trust.model_copy(update={"routing_outcome": de.C4RoutingOutcome.REJECT})
    elif case == "no_gate":
        trust = trust.model_copy(update={"mandatory_security_pass": False})
    elif case == "other_c4":
        trust = trust.model_copy(update={"assessment_id": "other"})
    elif case == "other_run":
        kwargs["test_run_id"] = "different"
    elif case == "other_origin":
        kwargs["origin"] = SourceOrigin.PHYSICAL_DEMO
    elif case == "future":
        kwargs["as_of"] -= timedelta(seconds=1)
    elif case == "recovered":
        kwargs["provenance"] = RecoveryProvenance.BACKUP
    elif case == "bad_doc":
        d = replace(d, body="{}")
    elif case == "different_observation":
        o = o.model_copy(update={"value": o.value + 1})
    elif case == "wrong_correlation":
        trust = trust.model_copy(update={"correlation_id": "other"})
    r = de.review_direct(d, o, trust, **kwargs)
    assert not r.diagnostic_context and not r.golden_candidate
