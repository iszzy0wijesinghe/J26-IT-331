"""C4 pipeline performance measurement — stage-level latency.

Measures packet parsing, cryptographic gate evaluation (which internally
covers certificate validation, signature verification, freshness and
replay), behavioral feature extraction, model inference, telemetry
adaptation, and full assessment. Evidence publication is measured with an
in-memory stub (DB latency is deployment-dependent and reported
separately).

Run:
    .venv/Scripts/python.exe experiments/c4/run_performance.py [N]

Output: JSON with per-stage and total latency stats (ms).
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.freshness import FreshnessChecker, FreshnessPolicy
from components.c4_trust.packet_envelope import parse_envelope
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.replay_guard import ReplayGuard
from components.c4_trust.service import C4TrustService
from components.c4_trust.signature_verifier import SignatureVerifier
from components.c4_trust.telemetry_adapter import signed_packet_to_telemetry
from shared.enums import SourceOrigin

N = int(sys.argv[1]) if len(sys.argv) > 1 else 300


class StubModel:
    model_version = "perf-stub/1.0"

    def predict_proba_suspicious(self, vector):
        return 0.1

    def predict(self, vector, *, threshold=0.5):
        return "TRUSTED"


def pct(values, p):
    s = sorted(values)
    return s[min(len(s) - 1, int(p * len(s)))]


def stats(values):
    return {
        "n": len(values),
        "mean_ms": round(statistics.fmean(values), 4),
        "p50_ms": round(pct(values, 0.50), 4),
        "p95_ms": round(pct(values, 0.95), 4),
        "p99_ms": round(pct(values, 0.99), 4),
        "max_ms": round(max(values), 4),
    }


def main() -> None:
    ca = CertificateAuthority.generate()
    ca.authorize_device("DEV-PERF")
    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, "DEV-PERF")
    cert = ca.issue_device_certificate(csr, "DEV-PERF").certificate
    registry = DeviceRegistry()
    registry.register_device("DEV-PERF", "Z01")
    registry.register_certificate("DEV-PERF", cert)
    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    replay = ReplayGuard()
    gate = CryptographicGate(
        verifier,
        freshness_checker=FreshnessChecker(FreshnessPolicy()),
        replay_guard=replay,
    )
    extractor = BehavioralFeatureExtractor()
    f = extractor.extract(device_id="DEV-PERF", observed_at=datetime.now(UTC),
                          boot_id="b", packet_size_bytes=200)
    prep = FeaturePreprocessor().fit([f])
    model = StubModel()
    service = C4TrustService(gate, extractor, model=model,
                             model_preprocessor=prep)
    sim = DeviceSimulator("DEV-PERF", "Z01", key, cert)

    now = datetime.now(UTC)
    # Pre-generate packets: unique packet_ids so replay doesn't interfere.
    packets = []
    for i in range(N):
        env = sim.sign_telemetry(
            packet_id=f"PERF-{i:05d}", sequence_no=i + 1,
            observed_at=now - timedelta(seconds=5),
            measurements=[{"sensor_instance_id": "m1", "sensor_type": "t",
                           "value": float(i % 100)}],
        ).envelope
        packets.append(json.dumps(env).encode())

    timings = {k: [] for k in (
        "parse", "gate", "features", "inference", "adapter",
        "assess_total", "publish_stub")}

    for raw_bytes in packets:
        t0 = time.perf_counter()
        signed = parse_envelope(raw_bytes)
        t1 = time.perf_counter()
        gate_res = gate.evaluate(
            raw_bytes, expected_device_id="DEV-PERF", expected_zone="Z01",
            at_time=now)
        t2 = time.perf_counter()
        gateway = signed.gateway
        health = signed.fields.get("device_health", {})
        feats = extractor.extract(
            device_id="DEV-PERF", observed_at=now, boot_id=signed.boot_id,
            packet_size_bytes=len(signed.canonical_bytes),
            operating_mode="IDLE", expected_interval_seconds=None,
            rssi_dbm=gateway.rssi_dbm if gateway else None,
            snr_db=gateway.snr_db if gateway else None,
            retry_count=gateway.retry_count if gateway else None,
            device_health=health)
        t3 = time.perf_counter()
        vec = prep.transform(feats)
        model.predict_proba_suspicious(vec)
        t4 = time.perf_counter()
        tp = signed_packet_to_telemetry(
            signed, received_at=now, source_origin=SourceOrigin.SIMULATED,
            expected_device_id="DEV-PERF", expected_zone="Z01")
        t5 = time.perf_counter()
        assessment = service.assess_packet(
            raw_bytes, expected_device_id="DEV-PERF", expected_zone="Z01",
            at_time=now, packet=tp)
        t6 = time.perf_counter()
        # Evidence publication stub (in-memory; real DB latency excluded).
        tp0 = time.perf_counter()
        _ = (assessment.assessment_id, len(tp.packet_id))
        t7 = time.perf_counter()

        timings["parse"].append((t1 - t0) * 1000)
        timings["gate"].append((t2 - t1) * 1000)
        timings["features"].append((t3 - t2) * 1000)
        timings["inference"].append((t4 - t3) * 1000)
        timings["adapter"].append((t5 - t4) * 1000)
        timings["assess_total"].append((t6 - t0) * 1000)
        timings["publish_stub"].append((t7 - tp0) * 1000)
        assert gate_res.mandatory_security_pass

    out = {k: stats(v) for k, v in timings.items()}
    out["packets"] = N
    out["model_version"] = model.model_version
    out["note"] = ("Host CPU timings, Python implementation, stub publisher. "
                   "DB publication latency is deployment-dependent and NOT "
                   "included. Not ESP32 measurements.")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
