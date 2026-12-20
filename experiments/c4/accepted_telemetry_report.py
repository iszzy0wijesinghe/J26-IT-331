"""C4 accepted-telemetry report — Phase-7 dashboard metrics from real stores.

Reads the ACTUAL c4_ingest_inbox + c4_accepted_telemetry SQLite tables
(production: the Postgres equivalents once migrations are approved) and
prints the same metrics the dashboard section will show:

    received / ACCEPTED / REJECTED / QUARANTINED / FAILED inbox rows,
    duplicate retransmissions suppressed, c4_accepted_telemetry count,
    C1 deliveries, source-origin breakdown, and a record listing.

Usage:
    .venv\\Scripts\\python.exe experiments\\c4\\accepted_telemetry_report.py ^
        --inbox-db experiments\\c4\\inbox_demo.db ^
        --accepted-db experiments\\c4\\accepted_demo.db
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from components.c4_trust.accepted_telemetry import (
    InMemoryAcceptedTelemetryStore,
    SqliteAcceptedTelemetryStore,
)
from components.c4_trust.inbox import InMemoryInboxStore, SqliteInboxStore
from shared.enums import SourceOrigin


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--inbox-db", default=None,
                    help="SQLite inbox file (omit = empty)")
    ap.add_argument("--accepted-db", default=None,
                    help="SQLite accepted-telemetry file (omit = empty)")
    args = ap.parse_args()

    inbox = (SqliteInboxStore(args.inbox_db) if args.inbox_db
             else InMemoryInboxStore())
    acc = (SqliteAcceptedTelemetryStore(args.accepted_db)
           if args.accepted_db else InMemoryAcceptedTelemetryStore())

    counts = inbox.counts_by_status()
    received = sum(counts.values())
    accepted = counts.get("ACCEPTED", 0)
    rejected = counts.get("REJECTED", 0)
    quarantined = counts.get("QUARANTINED", 0)
    failed = counts.get("FAILED", 0)
    pending = counts.get("PENDING", 0) + counts.get("PROCESSING", 0)

    rows = acc.list_records(limit=10000)

    print("== C4 telemetry flow report (real store records) ==")
    print(f"Inbox received (all outcomes):      {received}")
    print(f"  ACCEPTED:                          {accepted}")
    print(f"  REJECTED:                          {rejected}")
    print(f"  QUARANTINED:                       {quarantined}")
    print(f"  FAILED (unparseable/transient):    {failed}")
    print(f"  still PENDING/PROCESSING:          {pending}")
    print(f"c4_accepted_telemetry rows (C1 queue): {acc.count()}")
    print(f"Delivered to C1 (accepted, non-dup):  {len(rows)}")
    for origin in SourceOrigin:
        n = len(acc.list_records(source_origin=origin, limit=10000))
        if n:
            print(f"  source_origin={origin.value:<16} {n}")

    print("\n== c4_accepted_telemetry records ==")
    for r in rows[:50]:
        print(f"  {r.packet_id}  zone={r.zone_id} device={r.device_id} "
              f"origin={r.source_origin.value} "
              f"assessment={r.c4_assessment_id} recv={r.received_at}")
    if len(rows) > 50:
        print(f"  ... {len(rows) - 50} more")
    return 0


if __name__ == "__main__":
    sys.exit(main())
