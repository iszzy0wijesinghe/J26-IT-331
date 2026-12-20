"""C4 staged-ingest demo — temporary table -> security gate + ML -> C1.

Demonstrates the requested flow end-to-end using REAL C4 code and REAL
evidence persistence:

    IoT device -> signed envelope -> STAGING (temporary inbox)
      -> ingest_signed_packet (5 mandatory checks + behavioral ML
         + evidence, one DB transaction per packet)
      -> ACCEPT only -> c4_accepted_telemetry (C1 credibility queue)
      -> ALL outcomes -> component_evidence_events (event log)

The "temporary table" here is an in-memory list standing in for the
proposed ``c4_ingest_inbox`` DB table (Core-owned, pending migration
approval — see STAGED_INGEST_PROPOSAL.md). Everything downstream of the
staging row is production-real: real CA, real ECDSA signatures, real
gate, real model, real evidence rows in TimescaleDB.

Usage (repo root, venv python, DB running):

    .venv\\Scripts\\python.exe experiments\\c4\\demo_staged_ingest.py
    .venv\\Scripts\\python.exe experiments\\c4\\demo_staged_ingest.py --model fixed --fixed-prob 0.9
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from demo_publish_assessments import build_model, build_security_stack

from components.c4_trust.accepted_telemetry import (
    AcceptedTelemetrySink,
    InMemoryAcceptedTelemetryStore,
    SqliteAcceptedTelemetryStore,
)
from components.c4_trust.inbox import InboxRecord, SqliteInboxStore
from components.c4_trust.inbox_worker import InboxWorker
from components.c4_trust.ingest import ingest_signed_packet
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.service import C4TrustService
from database.session import (
    create_database_engine,
    create_session_factory,
    session_scope,
)
from shared.enums import SourceOrigin


@dataclass
class StagedPacket:
    """One row of the temporary inbox table.

    ``raw_envelope`` is the untouched wire bytes. ``expected_*`` are the
    SERVER-side identity/zone resolved at ingest time (authenticated
    context / device registry) — never taken from the packet itself.
    """

    staging_id: str
    raw_envelope: bytes
    expected_device_id: str
    expected_zone: str
    received_at: datetime
    source_origin: SourceOrigin


def produce_staging(sims, run_id: str, now: datetime) -> list[StagedPacket]:
    """Simulate devices/gateway enqueueing raw signed packets."""
    inbox: list[StagedPacket] = []

    def stage(sim: DeviceSimulator, raw: bytes, offset: int) -> None:
        inbox.append(StagedPacket(
            staging_id=f"{run_id}-STG-{len(inbox):03d}",
            raw_envelope=raw,
            expected_device_id=sim.device_id,
            expected_zone=sim.zone_id,
            received_at=now + timedelta(milliseconds=offset),
            source_origin=SourceOrigin.SIMULATED,
        ))

    # 4 valid telemetry packets across 2 devices.
    for i in range(4):
        sim = sims[i % len(sims)]
        env = sim.sign_telemetry(
            observed_at=now - timedelta(seconds=10 + i * 3),
            measurements=[
                {"sensor_instance_id": f"{sim.device_id}-RAIN",
                 "sensor_type": "RAINGAUGE", "value": 1.2 + i,
                 "unit": "mm"},
            ],
        ).envelope
        stage(sim, json.dumps(env).encode(), offset=i)

    # 1 tampered packet (measurement changed after signing) -> REJECT.
    sim = sims[0]
    env = sim.sign_telemetry(
        observed_at=now - timedelta(seconds=30),
        packet_id=f"{run_id}-TAMPER",
        sequence_no=50_000,
    ).envelope
    env["signed_fields"]["measurements"] = [
        {"sensor_instance_id": "x", "sensor_type": "RAINGAUGE",
         "value": 999.0, "unit": "mm"}
    ]
    stage(sim, json.dumps(env).encode(), offset=10)

    # 1 stale packet (observed 2h ago) -> REJECT.
    sim = sims[1]
    env = sim.sign_telemetry(
        observed_at=now - timedelta(hours=2),
        packet_id=f"{run_id}-STALE",
        sequence_no=60_000,
    ).envelope
    stage(sim, json.dumps(env).encode(), offset=11)

    # 1 byte-identical retransmission of the first packet -> idempotent
    # ACCEPT, but must NOT be delivered to C1 a second time.
    inbox.append(StagedPacket(
        staging_id=f"{run_id}-STG-DUP",
        raw_envelope=inbox[0].raw_envelope,
        expected_device_id=inbox[0].expected_device_id,
        expected_zone=inbox[0].expected_zone,
        received_at=now + timedelta(milliseconds=20),
        source_origin=SourceOrigin.SIMULATED,
    ))
    return inbox


def drain_inbox(inbox: list[StagedPacket], service: C4TrustService,
                factory, c1: AcceptedTelemetrySink,
                run_id: str) -> list[dict]:
    """Process every staged row through the real C4 pipeline.

    One DB transaction per packet: assessment + replay state + evidence +
    (for ACCEPT) the C1 handoff commit or roll back together.
    """
    results: list[dict] = []
    for row in inbox:
        with session_scope(factory) as session:
            assessment = ingest_signed_packet(
                service, row.raw_envelope,
                session=session,
                received_at=row.received_at,
                source_origin=row.source_origin,
                expected_device_id=row.expected_device_id,
                expected_zone=row.expected_zone,
                at_time=row.received_at,
                correlation_id=run_id,
                test_run_id=run_id,
                downstream=c1,
                # publisher=None -> Core's append_evidence -> event log
            )
        results.append({
            "staging_id": row.staging_id,
            "packet_id": assessment.packet_id,
            "routing": assessment.routing_outcome.value,
            "label": assessment.trust_label.value,
            "reasons": list(assessment.reason_codes),
        })
    return results


def run_via_inbox_table(inbox, service, factory, c1, run_id, db_path):
    """Stage into a real SQLite c4_ingest_inbox table and drain with the
    production InboxWorker (claim -> assess -> route -> status update)."""
    store = SqliteInboxStore(db_path)
    for row in inbox:
        store.enqueue(InboxRecord(
            staging_id=row.staging_id,
            raw_envelope=row.raw_envelope,
            received_at=row.received_at,
            expected_device_id=row.expected_device_id,
            expected_zone=row.expected_zone,
            source_origin=row.source_origin,
            correlation_id=run_id,
        ))
    worker = InboxWorker(service, store, factory, downstream=c1,
                         replay_guard=service.replay_guard)
    assessments = worker.drain()
    by_packet = {}
    for a in assessments:
        by_packet.setdefault(a.packet_id, a)  # first assessment wins
    results = []
    for row in inbox:
        rec = store.get(row.staging_id)
        a = by_packet.get(rec.packet_id) if rec.packet_id else None
        results.append({
            "staging_id": row.staging_id,
            "packet_id": rec.packet_id,
            "routing": rec.routing_outcome or rec.status.value,
            "label": a.trust_label.value if a else "N/A",
            "reasons": list(a.reason_codes) if a else
                       ([rec.error_code] if rec.error_code else []),
            "inbox_status": rec.status.value,
        })
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--devices", type=int, default=2)
    ap.add_argument("--model", choices=["trained", "fixed", "none"],
                    default="fixed")
    ap.add_argument("--fixed-prob", type=float, default=0.1,
                    help="suspicion probability for --model fixed "
                         "(0.9 = everything quarantined)")
    ap.add_argument("--inbox-db", type=str, default=None,
                    help="path to a SQLite file: stage packets in the real "
                         "c4_ingest_inbox table and drain via InboxWorker "
                         "(production stand-in until the Postgres "
                         "migration is approved)")
    ap.add_argument("--accepted-db", type=str, default=None,
                    help="path to a SQLite file for the c4_accepted_telemetry "
                         "table (default: in-memory)")
    args = ap.parse_args()

    run_id = f"c4stg-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now = datetime.now(UTC)

    _, _, gate, sims = build_security_stack(args.devices, 1)
    model, preprocessor, extractor = build_model(args.model, args.fixed_prob)
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=preprocessor)

    inbox = produce_staging(sims, run_id, now)
    print(f"run_id={run_id}")
    print(f"staged {len(inbox)} raw packets in temporary inbox\n")

    engine = create_database_engine()
    factory = create_session_factory(engine)
    acc_store = (SqliteAcceptedTelemetryStore(args.accepted_db)
                 if args.accepted_db else InMemoryAcceptedTelemetryStore())
    c1 = AcceptedTelemetrySink(acc_store)  # writes c4_accepted_telemetry
    try:
        if args.inbox_db:
            results = run_via_inbox_table(inbox, service, factory, c1,
                                          run_id, args.inbox_db)
        else:
            results = drain_inbox(inbox, service, factory, c1, run_id)
    finally:
        engine.dispose()

    counts: dict[str, int] = {}
    for r in results:
        counts[r["routing"]] = counts.get(r["routing"], 0) + 1
        dup = " (retransmission)" if "DUPLICATE_RETRANSMISSION" in r["reasons"] else ""
        print(f"{r['staging_id']}: {r['packet_id']} -> "
              f"{r['routing']}/{r['label']}{dup}")
        if r["reasons"] and r["routing"] != "ACCEPT":
            print(f"    reasons: {', '.join(r['reasons'])}")

    print(f"\nRouting totals: {counts}")
    accepted_rows = acc_store.list_records()
    print(f"c4_accepted_telemetry rows (C1 queue): {len(accepted_rows)}")
    for rec in accepted_rows:
        print(f"    -> C1: {rec.packet_id} zone={rec.zone_id} "
              f"device={rec.device_id} origin={rec.source_origin.value} "
              f"assessment={rec.c4_assessment_id}")
    print(f"\nEvent log: all {len(results)} assessments (including "
          f"REJECT/QUARANTINE) are in component_evidence_events "
          f"with reason_codes — query the C4 dashboard "
          f"(Data origin = 'Simulated') to inspect them.")
    print("source_origin=SIMULATED — not physical device data.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
