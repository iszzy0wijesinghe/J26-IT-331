"""Read-only C1 bridge: test doubles, no claims of DB execution."""

import runpy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from components.c1_credibility import core_handover as ch
from shared.enums import C1CredibilityLabel, SourceOrigin

U = runpy.run_path(str(Path(__file__).with_name("test_c1_runtime_integration.py")))


@pytest.fixture
def history():
    p = U["F"]["scenario"]().target
    packet = p.packet
    record = SimpleNamespace(
        observation_id=p.accepted_id,
        c4_assessment_id=p.c4_assessment_id,
        c4_outcome="ACCEPT",
        packet_id=packet.packet_id,
        device_id=packet.device_id,
        zone_id=packet.zone_id,
        received_at=packet.received_at,
        source_origin=packet.source_origin,
        telemetry_data={
            key: packet.model_dump(mode="json")[key]
            for key in (
                "observed_at",
                "boot_id",
                "sequence_no",
                "measurements",
                "device_health",
                "correlation_id",
                "test_run_id",
            )
        },
        # Deliberately later; created_at is not authoritative availability.
        created_at=p.available_at + timedelta(days=1),
    )
    ref = ch.AcceptedReference(
        packet.packet_id, p.accepted_id, p.c4_assessment_id, p.accepted_at, p.available_at
    )
    scope = dict(
        zone_id=packet.zone_id,
        origin=packet.source_origin,
        test_run_id=packet.test_run_id,
        as_of=p.available_at,
        observed_through=packet.observed_at,
    )
    return record, packet, ref, scope


def test_accepted_history_preserves_full_packet(history):
    record, packet, ref, scope = history
    result = ch.validate_accepted(record, packet, ref, **scope)
    assert result.packet == packet
    assert result.available_at == ref.available_at


@pytest.mark.parametrize(
    "case",
    [
        "accepted",
        "c4",
        "packet",
        "zone",
        "run",
        "origin",
        "device",
        "reject",
        "late",
        "future",
        "naive",
        "bad_chronology",
        "changed_value",
        "missing_field",
        "extra_field",
    ],
)
def test_reject_untrusted_or_invisible_history(history, case):
    record, packet, ref, scope = history
    if case == "accepted":
        ref = replace(ref, accepted_id="other")
    elif case == "c4":
        ref = replace(ref, c4_assessment_id="other")
    elif case == "packet":
        ref = replace(ref, packet_id="other")
    elif case == "zone":
        scope["zone_id"] = "other"
    elif case == "run":
        scope["test_run_id"] = "other"
    elif case == "origin":
        scope["origin"] = SourceOrigin.PHYSICAL_DEMO
    elif case == "device":
        record.device_id = "other"
    elif case == "reject":
        record.c4_outcome = "REJECT"
    elif case == "late":
        scope["as_of"] -= timedelta(seconds=1)
    elif case == "future":
        scope["observed_through"] -= timedelta(seconds=1)
    elif case == "naive":
        scope["as_of"] = scope["as_of"].replace(tzinfo=None)
    elif case == "bad_chronology":
        ref = replace(ref, available_at=ref.accepted_at - timedelta(seconds=1))
    elif case == "changed_value":
        record.telemetry_data["measurements"][0]["value"] = 99
    elif case == "missing_field":
        del record.telemetry_data["device_health"]
    else:
        record.telemetry_data["unexpected"] = 1
    with pytest.raises(ch.BlockedPacket):
        ch.validate_accepted(record, packet, ref, **scope)


@pytest.mark.parametrize("label", list(C1CredibilityLabel))
def test_handover_reads_existing_document_only(label):
    d, o, gate, kwargs = U["candidate"](U["F"]["scenario"](), label)
    store = Mock()
    store.find.return_value = d
    session = Mock()
    session.get.return_value = o
    result = ch.read_handover(session, store, o.observation_id, gate, **kwargs)
    assert result.document is d
    assert result.observation == o
    assert result.assessment.credibility_label == label
    assert result.eligibility.golden_candidate == (label != C1CredibilityLabel.ANOMALY)
    store.add.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.flush.assert_not_called()


@pytest.mark.parametrize(
    "case", ["missing_document", "missing_row", "future", "no_tx", "wrong_id", "wrong_gate"]
)
def test_handover_fail_closed(case):
    d, o, gate, kwargs = U["candidate"](U["F"]["scenario"](), C1CredibilityLabel.CLEAN)
    store = Mock()
    store.find.return_value = d
    session = Mock()
    session.get.return_value = o
    oid = o.observation_id
    if case == "missing_document":
        store.find.return_value = None
    elif case == "missing_row":
        session.get.return_value = None
    elif case == "future":
        kwargs["as_of"] -= timedelta(seconds=1)
    elif case == "no_tx":
        session.in_transaction.return_value = False
    elif case == "wrong_id":
        oid = "other"
    else:
        gate = gate.model_copy(update={"assessment_id": "other"})
    with pytest.raises(ch.BlockedPacket):
        ch.read_handover(session, store, oid, gate, **kwargs)
    store.add.assert_not_called()
    session.commit.assert_not_called()
    session.rollback.assert_not_called()


@pytest.mark.parametrize("case", ["read", "missing", "no_tx"])
def test_read_accepted_repository_binding(history, monkeypatch, case):
    import sys

    record, packet, ref, scope = history
    store = Mock()
    store.get_by_packet_id.return_value = None if case == "missing" else record
    constructor = Mock(return_value=store)
    monkeypatch.setitem(
        sys.modules,
        "components.c4_trust.postgres_accepted",
        SimpleNamespace(PostgresAcceptedTelemetryStore=constructor),
    )
    original = Mock(return_value=packet)
    monkeypatch.setattr(ch, "original_packet", original)
    session = Mock()
    if case == "no_tx":
        session.in_transaction.return_value = False
    if case == "read":
        assert ch.read_accepted(session, ref, **scope).packet == packet
        original.assert_called_once_with(session, ref.packet_id)
    else:
        with pytest.raises(ch.BlockedPacket):
            ch.read_accepted(session, ref, **scope)
        original.assert_not_called()
    if case == "no_tx":
        constructor.assert_not_called()
    else:
        constructor.assert_called_once_with(session)
        store.get_by_packet_id.assert_called_once_with(ref.packet_id)
    session.commit.assert_not_called()
    session.rollback.assert_not_called()
    session.flush.assert_not_called()
