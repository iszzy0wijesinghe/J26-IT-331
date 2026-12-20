"""C4 demo evidence publisher — populates the local dashboard with REAL
C4 assessments produced by the actual service pipeline.

What it does (honestly):
- Generates a throwaway CA + device certificates in memory (dev only).
- Signs real c4pkt/1 telemetry envelopes with ECDSA P-256 (DeviceSimulator —
  Python stand-in for firmware, NOT hardware).
- Runs the real CryptographicGate + behavioral model + C4TrustService.
- Publishes evidence through Core's official adapter
  (``assess_and_publish`` -> ``apps.observability.publish.from_c4`` ->
  ``write.append_evidence``) inside one DB transaction.
- Marks every record ``source_origin=SIMULATED`` — these are NOT physical
  device measurements and must never be presented as such.

What it does NOT do:
- No fake rows, no direct INSERTs, no bypassing the gate or publisher.
- No private keys written anywhere (in-memory only).
- Does not create trusted sensor observations — that is Core's ingest
  path (awaiting approval). Evidence-only demo.

Prereqs: Postgres up (docker compose), migrations applied, .env configured.

Run:
    .venv/Scripts/python.exe experiments/c4/demo_publish_assessments.py \
        --devices 4 --packets 8
    # all-quarantine demo (fixed suspicious score):
    .venv/Scripts/python.exe experiments/c4/demo_publish_assessments.py \
        --devices 2 --packets 4 --fixed-prob 0.9
    # model-unavailable demo (fail-closed quarantine):
    .venv/Scripts/python.exe experiments/c4/demo_publish_assessments.py \
        --devices 2 --packets 4 --no-model
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.dataset_loader import generate_synthetic_records
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.signature_verifier import SignatureVerifier
from components.c4_trust.telemetry_adapter import signed_packet_to_telemetry
from components.c4_trust.train import train_pipeline
from database.session import (
    create_database_engine,
    create_session_factory,
    session_scope,
)
from shared.enums import SourceOrigin

ZONES = ("Z01", "Z02")


class FixedProbModel:
    """Deterministic model stand-in for demos (constant suspicious prob)."""

    model_version = "demo-fixed/1.0"

    def __init__(self, prob: float) -> None:
        self._prob = prob

    def predict_proba_suspicious(self, vector):
        return self._prob

    def predict(self, vector, *, threshold=0.5):
        return "SUSPICIOUS" if self._prob >= threshold else "TRUSTED"


def build_security_stack(devices: int, packets_per_device: int):
    """CA + registry + certs + sims + trained-or-fixed behavioral model."""
    ca = CertificateAuthority.generate()
    registry = DeviceRegistry()
    sims = []
    for i in range(devices):
        device_id = f"SIM-DEV-{i + 1:02d}"
        zone_id = ZONES[i % len(ZONES)]
        ca.authorize_device(device_id)
        key = CertificateAuthority.generate_device_key()
        csr = CertificateAuthority.create_csr(key, device_id)
        cert = ca.issue_device_certificate(csr, device_id).certificate
        registry.register_device(device_id, zone_id)
        registry.register_certificate(device_id, cert)
        sims.append(DeviceSimulator(device_id, zone_id, key, cert))

    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    gate = CryptographicGate(
        verifier,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=ReplayGuard(),
    )
    return ca, registry, gate, sims


def build_model(mode: str, fixed_prob: float):
    """Return (model, preprocessor, extractor) per --model choice."""
    extractor = BehavioralFeatureExtractor()
    if mode == "none":
        return None, None, extractor
    if mode == "fixed":
        # Preprocessor still needed for the vector path; fit on one vector.
        f = extractor.extract(device_id="SIM-DEV-01",
                              observed_at=datetime.now(UTC), boot_id="b",
                              packet_size_bytes=100)
        return (FixedProbModel(fixed_prob),
                FeaturePreprocessor().fit([f]), extractor)
    # mode == "trained": quick synthetic train (functional demo model).
    records = generate_synthetic_records(seed=42, n_devices=24,
                                         packets_per_device=40)
    result = train_pipeline(records, seed=7, threshold=0.5)
    print(f"trained demo model: champion={result.champion.name} "
          f"test_macro_f1={result.test_metrics['metrics']['macro_f1']:.3f} "
          f"(synthetic — NOT a real-world quality claim)")
    return result.champion.model, result.preprocessor, extractor


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--devices", type=int, default=4)
    parser.add_argument("--packets", type=int, default=6,
                        help="packets per device")
    parser.add_argument("--model", choices=["trained", "fixed", "none"],
                        default="trained")
    parser.add_argument("--fixed-prob", type=float, default=0.9)
    parser.add_argument("--include-rejects", action="store_true",
                        help="also publish a few tampered packets (REJECT)")
    args = parser.parse_args()

    run_id = f"c4demo-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    now = datetime.now(UTC)

    _, registry, gate, sims = build_security_stack(args.devices, args.packets)
    model, preprocessor, extractor = build_model(args.model, args.fixed_prob)
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=preprocessor)

    engine = create_database_engine()
    factory = create_session_factory(engine)
    counts = {"ACCEPT": 0, "QUARANTINE": 0, "REJECT": 0}
    try:
        with session_scope(factory) as session:
            seq = 0
            for sim in sims:
                for i in range(args.packets):
                    seq += 1
                    observed = now - timedelta(seconds=seq * 3)
                    env = sim.sign_telemetry(
                        observed_at=observed,
                        measurements=[
                            {"sensor_instance_id": f"{sim.device_id}-RAIN",
                             "sensor_type": "RAINGAUGE",
                             "value": 1.5 + (i % 7), "unit": "mm"},
                            {"sensor_instance_id": f"{sim.device_id}-TILT",
                             "sensor_type": "TILT",
                             "value": -0.1 * i, "unit": "deg"},
                        ],
                        device_health={"battery_voltage": 3.9 - 0.01 * i},
                    ).envelope
                    raw = json.dumps(env).encode()
                    signed = parse_envelope(raw)
                    packet = signed_packet_to_telemetry(
                        signed, received_at=now,
                        source_origin=SourceOrigin.SIMULATED,
                        expected_device_id=sim.device_id,
                        expected_zone=sim.zone_id,
                        correlation_id=run_id,
                        test_run_id=run_id,
                    )
                    assessment = service.assess_and_publish(
                        raw, packet=packet, session=session,
                        expected_device_id=sim.device_id,
                        expected_zone=sim.zone_id,
                        at_time=now,
                        correlation_id=run_id,
                        test_run_id=run_id,
                    )
                    counts[assessment.routing_outcome.value] += 1

            # Optional: a few honestly-tampered packets -> REJECT evidence.
            if args.include_rejects:
                sim = sims[0]
                for j in range(3):
                    env = sim.sign_telemetry(
                        observed_at=now - timedelta(seconds=10 + j),
                        packet_id=f"{run_id}-TAMPER-{j}",
                        sequence_no=10_000 + j,
                    ).envelope
                    env["signed_fields"]["zone_id"] = "Z99"  # post-sign tamper
                    raw = json.dumps(env).encode()
                    signed = parse_envelope(raw)
                    packet = signed_packet_to_telemetry(
                        signed, received_at=now,
                        source_origin=SourceOrigin.SIMULATED,
                        correlation_id=run_id, test_run_id=run_id,
                    )
                    assessment = service.assess_and_publish(
                        raw, packet=packet, session=session,
                        expected_device_id=sim.device_id,
                        expected_zone=sim.zone_id,
                        at_time=now,
                        correlation_id=run_id, test_run_id=run_id,
                    )
                    counts[assessment.routing_outcome.value] += 1
        # session_scope commits here — evidence + nothing else, atomically.
    finally:
        engine.dispose()

    print(f"run_id={run_id}")
    print(f"published assessments: {counts} "
          f"(source_origin=SIMULATED — not physical device data)")
    print("Dashboard: select Data origin = 'Simulated' or 'All origins'.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
