"""C4 packet-failure inspector — shows WHY each packet was accepted or rejected.

Runs the REAL pipeline (``components.c4_trust.ingest.ingest_signed_packet``)
against a freshly generated demo CA/registry/model and prints, per scenario,
the per-check gate results, reason codes, routing outcome and whether the
packet reached the downstream (C1) sink.

This is a diagnostic/demo tool. All identities are SIMULATED — generated
per run, never persisted, never real devices.

Usage (repo root, venv python):

    .venv\\Scripts\\python.exe experiments\\c4\\inspect_packet.py
    .venv\\Scripts\\python.exe experiments\\c4\\inspect_packet.py --json
    .venv\\Scripts\\python.exe experiments\\c4\\inspect_packet.py --suspicious
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from demo_publish_assessments import FixedProbModel, build_security_stack

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.ingest import DownstreamSink, ingest_signed_packet
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.service import C4TrustService
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import TelemetryPacket
from shared.enums import SourceOrigin

NOW = datetime.now(UTC) + timedelta(minutes=1)
RECEIVED = NOW
DEVICE = "SIM-DEV-01"
ZONE = "Z01"


class RecordingDownstream(DownstreamSink):
    """Stands in for C1: records every packet C4 routes as ACCEPT."""

    def __init__(self) -> None:
        self.accepted: list[tuple[TelemetryPacket, C4TrustAssessment]] = []

    def accept(self, packet, assessment, session=None) -> None:
        self.accepted.append((packet, assessment))


def make_service(gate, suspicious_prob: float | None):
    from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
    from components.c4_trust.preprocessing import FeaturePreprocessor

    extractor = BehavioralFeatureExtractor()
    model = preprocessor = None
    if suspicious_prob is not None:
        model = FixedProbModel(suspicious_prob)
        f = extractor.extract(device_id=DEVICE, observed_at=NOW,
                              boot_id="b", packet_size_bytes=100)
        preprocessor = FeaturePreprocessor().fit([f])
    return C4TrustService(gate, extractor, model=model,
                          model_preprocessor=preprocessor)


def run_one(service, sim, downstream, events, label, raw, **kw):
    """Ingest one packet; return a report dict including the per-check
    gate detail from THIS packet's evidence event. Never raises for gate
    rejections — adapter/parse errors are reported as BLOCKED."""
    before = len(downstream.accepted)
    call_events: list = []
    call_kw = {
        "session": "inspect-session",
        "received_at": RECEIVED,
        "source_origin": SourceOrigin.SIMULATED,
        "expected_device_id": DEVICE,
        "expected_zone": ZONE,
        "at_time": NOW,
        "downstream": downstream,
        "publisher": lambda e, p, s: (events.append(e), call_events.append(e)),
    }
    call_kw.update(kw)
    try:
        assessment = ingest_signed_packet(service, raw, **call_kw)
        return {
            "scenario": label,
            "packet_id": assessment.packet_id,
            "trust_label": assessment.trust_label.value,
            "routing": assessment.routing_outcome.value,
            "reasons": list(assessment.reason_codes),
            "downstream_called": len(downstream.accepted) > before,
            "checks": call_events[0].payload.get("security_checks", [])
            if call_events else [],
            "error": None,
        }
    except Exception as exc:  # adapter/parse errors are also "fail" records
        return {
            "scenario": label,
            "packet_id": None,
            "trust_label": "N/A",
            "routing": "BLOCKED",
            "reasons": [f"{type(exc).__name__}: {exc}"],
            "downstream_called": False,
            "checks": [],
            "error": type(exc).__name__,
        }


def envelope(sim, **kw) -> bytes:
    return json.dumps(sim.sign_telemetry(**kw).envelope).encode()


def validate_reports(
    reports: list[dict],
    expected_valid_routing: str,
) -> list[str]:
    """Validate simulated diagnostic outcomes."""

    expected = {
        "valid": (
            expected_valid_routing,
            expected_valid_routing == "ACCEPT",
        ),
        "tampered-payload": ("REJECT", False),
        "stale": ("REJECT", False),
        "replay-duplicate": (expected_valid_routing, False),
        "backwards-sequence": ("REJECT", False),
        "unknown-device": ("BLOCKED", False),
        "disabled-device": ("REJECT", False),
        "wrong-zone": ("BLOCKED", False),
    }

    blocked_reasons = {
        "unknown-device": "TelemetryAdapterError: device_id mismatch:",
        "wrong-zone": "TelemetryAdapterError: zone_id mismatch:",
    }

    errors = []
    seen = set()

    for report in reports:
        scenario = report.get("scenario")

        if scenario not in expected:
            errors.append(f"Unexpected scenario: {scenario}")
            continue

        if scenario in seen:
            errors.append(f"Repeated scenario: {scenario}")

        seen.add(scenario)

        routing, forwarded = expected[scenario]

        if report.get("routing") != routing:
            errors.append(f"{scenario}: incorrect routing")

        if report.get("downstream_called") is not forwarded:
            errors.append(f"{scenario}: incorrect downstream delivery")

        if scenario in blocked_reasons:
            if report.get("error") != "TelemetryAdapterError":
                errors.append(f"{scenario}: incorrect block error")

            if not any(
                reason.startswith(blocked_reasons[scenario])
                for reason in report.get("reasons", [])
            ):
                errors.append(f"{scenario}: incorrect block reason")

        elif report.get("error") is not None:
            errors.append(f"{scenario}: unexpected processing error")

        if scenario == "replay-duplicate":
            if "DUPLICATE_RETRANSMISSION" not in report.get(
                "reasons", []
            ):
                errors.append("Duplicate reason code missing")

    for scenario in sorted(set(expected) - seen):
        errors.append(f"Missing scenario: {scenario}")

    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true",
                    help="emit machine-readable JSON instead of a table")
    ap.add_argument("--suspicious", action="store_true",
                    help="use a model that scores every packet suspicious "
                         "(demonstrates behavioral QUARANTINE)")
    ap.add_argument("--no-model", action="store_true",
                    help="run without a behavioral model "
                         "(demonstrates MODEL_UNAVAILABLE QUARANTINE)")
    args = ap.parse_args()

    ca, registry, gate, sims = build_security_stack(devices=1,
                                                    packets_per_device=1)
    sim = sims[0]
    prob = None if args.no_model else (0.9 if args.suspicious else 0.1)
    service = make_service(gate, prob)
    downstream = RecordingDownstream()
    events: list = []
    reports: list[dict] = []

    # 1. Valid signed packet -> behavioral routing.
    valid_raw = envelope(sim, observed_at=NOW - timedelta(seconds=5))
    reports.append(run_one(service, sim, downstream, events,
                           "valid", valid_raw))

    # 2. Tampered payload (measurement changed after signing) -> REJECT.
    tampered = json.loads(valid_raw)
    tampered["signed_fields"]["measurements"] = [
        {"sensor_instance_id": "s1", "sensor_type": "soil_moisture",
         "value": 99.9, "unit": "pct"}
    ]
    reports.append(run_one(service, sim, downstream, events,
                           "tampered-payload",
                           json.dumps(tampered).encode()))

    # 3. Stale timestamp -> REJECT (FRESHNESS).
    reports.append(run_one(service, sim, downstream, events, "stale",
                           envelope(sim, observed_at=NOW - timedelta(hours=2))))

    # 4. Exact retransmission -> preserve routing, no redelivery.
    reports.append(run_one(service, sim, downstream, events,
                           "replay-duplicate", valid_raw))

    # 5. Backwards sequence -> REJECT (REPLAY).
    reports.append(run_one(service, sim, downstream, events,
                           "backwards-sequence",
                           envelope(sim, observed_at=NOW - timedelta(seconds=4),
                                    sequence_no=0)))

    # 6. Unknown device (valid cert, never registered) -> REJECT.
    ca.authorize_device("GHOST-1")
    ghost_key = CertificateAuthority.generate_device_key()
    ghost_cert = ca.issue_device_certificate(
        CertificateAuthority.create_csr(ghost_key, "GHOST-1"),
        "GHOST-1").certificate
    ghost = DeviceSimulator("GHOST-1", ZONE, ghost_key, ghost_cert)
    reports.append(run_one(service, ghost, downstream, events, "unknown-device",
                           envelope(ghost, observed_at=NOW -
                                    timedelta(seconds=4))))

    # 7. Disabled device -> REJECT (IDENTITY).
    registry.disable_device(DEVICE)
    reports.append(run_one(service, sim, downstream, events, "disabled-device",
                           envelope(sim, observed_at=NOW -
                                    timedelta(seconds=4))))
    registry.enable_device(DEVICE)

    # 8. Wrong zone binding (server expects Z02) -> adapter blocks.
    reports.append(run_one(service, sim, downstream, events, "wrong-zone",
                           envelope(sim, observed_at=NOW -
                                    timedelta(seconds=4)),
                           expected_zone="Z02"))

    expected_valid_routing = (
        "QUARANTINE"
        if args.no_model or args.suspicious
        else "ACCEPT"
    )

    validation_errors = validate_reports(
        reports,
        expected_valid_routing,
    )

    for error in validation_errors:
        print(f"VALIDATION FAILED: {error}", file=sys.stderr)

    if args.json:
        print(json.dumps(reports, indent=2))
        return 1 if validation_errors else 0

    model_label = ("none" if args.no_model
                   else "suspicious" if args.suspicious else "normal")
    print(f"C4 packet inspection — {len(reports)} scenarios, "
          f"model={model_label}, all identities SIMULATED\n")
    for r in reports:
        print(f"[{r['scenario']}] packet={r['packet_id']}")
        print(f"    trust={r['trust_label']}  routing={r['routing']}  "
              f"downstream(C1)={'YES' if r['downstream_called'] else 'no'}")
        if r["reasons"]:
            print(f"    reason_codes: {', '.join(r['reasons'])}")
        for c in r.get("checks", []):
            mark = {"PASS": "ok", "FAIL": "XX", "SKIPPED": "--"}[c["status"]]
            detail = ",".join(c["reason_codes"]) or "-"
            print(f"    check {c['name']:<14} {mark}  {detail}")
        print()

    n_accept = sum(1 for r in reports if r["downstream_called"])
    print(f"Summary: {n_accept}/{len(reports)} packets reached downstream; "
          f"{len(events)} evidence events recorded for audit.")
    if validation_errors:
        print("Diagnostic validation FAILED.")
        return 1

    print("Diagnostic validation PASSED.")
    print("Blocked and rejected packets did not reach the test sink.")
    print("Quarantined packets did not reach the test sink.")
    print("Duplicate packets were not delivered twice.")
    print("Actual C1 integration not verified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
