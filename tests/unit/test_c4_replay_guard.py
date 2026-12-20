"""Unit tests for C4 replay protection (Part 4)."""

import json
from concurrent.futures import ThreadPoolExecutor

from components.c4_trust.replay_guard import ReplayGuard, ReplayStatus


def ev(guard, *, device="DEV-1", boot="b1", seq=1, pid="P1", h="a" * 64):
    return guard.evaluate(
        device_id=device, boot_id=boot, sequence_no=seq,
        packet_id=pid, payload_sha256=h,
    )


def test_new_packet_accepted() -> None:
    g = ReplayGuard()
    d = ev(g)
    assert d.status is ReplayStatus.ACCEPT_NEW
    assert d.accepted


def test_sequence_gap_accepted_with_info() -> None:
    g = ReplayGuard()
    ev(g, seq=1, pid="P1")
    d = ev(g, seq=5, pid="P2", h="b" * 64)
    assert d.status is ReplayStatus.ACCEPT_NEW
    assert "SEQUENCE_GAP" in d.reason_codes


def test_duplicate_identical_retransmission() -> None:
    g = ReplayGuard()
    ev(g, seq=1, pid="P1", h="a" * 64)
    d = ev(g, seq=1, pid="P1", h="a" * 64)
    assert d.status is ReplayStatus.DUPLICATE_IDEMPOTENT
    assert d.is_idempotent_duplicate
    # Duplicate does not advance state.
    d2 = ev(g, seq=2, pid="P2", h="b" * 64)
    assert d2.status is ReplayStatus.ACCEPT_NEW


def test_same_packet_id_different_content_conflicts() -> None:
    g = ReplayGuard()
    ev(g, seq=1, pid="P1", h="a" * 64)
    d = ev(g, seq=2, pid="P1", h="b" * 64)
    assert d.status is ReplayStatus.REJECT_REPLAY
    assert "REPLAY_PACKET_ID_CONFLICT" in d.reason_codes


def test_sequence_reuse_rejected() -> None:
    g = ReplayGuard()
    ev(g, seq=10, pid="P1", h="a" * 64)
    d = ev(g, seq=5, pid="P2", h="b" * 64)
    assert d.status is ReplayStatus.REJECT_REPLAY
    assert "REPLAY_SEQUENCE_REUSE" in d.reason_codes


def test_replayed_old_packet_with_new_id_rejected() -> None:
    """Attacker resends old signed payload under a new packet_id: the
    sequence is already consumed, so it is rejected."""
    g = ReplayGuard()
    ev(g, seq=3, pid="P1", h="a" * 64)
    d = ev(g, seq=3, pid="P-EVIL", h="a" * 64)
    assert d.status is ReplayStatus.REJECT_REPLAY


def test_session_reset_allows_sequence_restart() -> None:
    g = ReplayGuard()
    ev(g, boot="b1", seq=100, pid="P1", h="a" * 64)
    d = ev(g, boot="b2", seq=1, pid="P2", h="b" * 64)
    assert d.status is ReplayStatus.ACCEPT_NEW
    assert "SESSION_RESET" in d.reason_codes
    # Packet-id memory persists across the reset.
    d2 = ev(g, boot="b2", seq=2, pid="P1", h="a" * 64)
    assert d2.status is ReplayStatus.DUPLICATE_IDEMPOTENT


def test_conflicting_packet_id_across_sessions() -> None:
    g = ReplayGuard()
    ev(g, boot="b1", seq=1, pid="P1", h="a" * 64)
    d = ev(g, boot="b2", seq=1, pid="P1", h="b" * 64)
    assert d.status is ReplayStatus.REJECT_REPLAY
    assert "REPLAY_PACKET_ID_CONFLICT" in d.reason_codes


def test_devices_are_independent() -> None:
    g = ReplayGuard()
    ev(g, device="DEV-1", seq=5, pid="P1", h="a" * 64)
    d = ev(g, device="DEV-2", seq=1, pid="P1", h="a" * 64)
    assert d.status is ReplayStatus.ACCEPT_NEW


def test_invalid_input_rejected_without_state() -> None:
    g = ReplayGuard()
    for kwargs in [
        dict(seq=-1), dict(seq="x"), dict(pid=""), dict(h=""),
        dict(boot=""), dict(device=""),
    ]:
        d = ev(g, **kwargs)
        assert d.status is ReplayStatus.REJECT_REPLAY
    # State untouched: valid packet still accepted.
    assert ev(g, seq=1, pid="OK", h="c" * 64).status is ReplayStatus.ACCEPT_NEW


def test_concurrent_duplicate_only_one_advances() -> None:
    g = ReplayGuard()
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(
            lambda i: ev(g, seq=1, pid="P1", h="a" * 64), range(16)
        ))
    statuses = [r.status for r in results]
    assert statuses.count(ReplayStatus.ACCEPT_NEW) == 1
    assert all(
        s in (ReplayStatus.ACCEPT_NEW, ReplayStatus.DUPLICATE_IDEMPOTENT)
        for s in statuses
    )


def test_export_import_roundtrip() -> None:
    g1 = ReplayGuard()
    ev(g1, seq=1, pid="P1", h="a" * 64)
    ev(g1, seq=2, pid="P2", h="b" * 64)
    state = g1.export_state()
    json.dumps(state)  # must be JSON-serializable

    g2 = ReplayGuard()
    g2.import_state(state)
    assert ev(g2, seq=2, pid="P2", h="b" * 64).status is ReplayStatus.DUPLICATE_IDEMPOTENT
    assert ev(g2, seq=1, pid="P1", h="a" * 64).status is ReplayStatus.DUPLICATE_IDEMPOTENT
    assert ev(g2, seq=2, pid="P3", h="c" * 64).status is ReplayStatus.REJECT_REPLAY
    assert ev(g2, seq=3, pid="P3", h="c" * 64).status is ReplayStatus.ACCEPT_NEW
