"""Research-only signed IoT simulation for behavioral dataset creation."""

from __future__ import annotations

import argparse
import json
import random
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from components.c4_trust.behavioral_features import (
    MODE_INTERVALS_SECONDS,
    BehavioralFeatureExtractor,
)
from components.c4_trust.behavioral_input import extract_verified_features
from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.dataset_audit import (
    audit_records,
    require_valid_dataset,
)
from components.c4_trust.dataset_loader import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    VALID_LABELS,
    BehavioralRecord,
    DatasetError,
)
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.signature_verifier import SignatureVerifier


def register_simulated_device(ca, registry, device_id, zone_id):
    ca.authorize_device(device_id)

    key = CertificateAuthority.generate_device_key()
    csr = CertificateAuthority.create_csr(key, device_id)
    certificate = ca.issue_device_certificate(csr, device_id).certificate

    registry.register_device(device_id, zone_id)
    registry.register_certificate(device_id, certificate)

    return DeviceSimulator(device_id, zone_id, key, certificate)


def collect_simulated_record(
    gate,
    extractor,
    raw,
    *,
    device_id,
    zone_id,
    received_at,
    operating_mode,
    label,
    scenario_id,
):
    if label not in VALID_LABELS:
        raise DatasetError("Invalid scenario label")

    result = gate.evaluate(
        raw,
        expected_device_id=device_id,
        expected_zone=zone_id,
        at_time=received_at,
    )

    if (
        not result.mandatory_security_pass
        or result.is_idempotent_duplicate
    ):
        return None

    features = extract_verified_features(
        result,
        extractor.extract,
        operating_mode=operating_mode,
        expected_interval_seconds=MODE_INTERVALS_SECONDS[operating_mode],
    )

    packet = result.signed_packet

    return BehavioralRecord(
        features=features,
        label=label,
        device_id=packet.device_id,
        scenario_id=scenario_id,
        boot_id=packet.boot_id,
        observed_at=packet.observed_at,
        source_origin="SIMULATED",
        packet_id=packet.packet_id,
    )


def generate_runtime_records(
    *,
    seed: int = 42,
    n_devices: int = 24,
    packets_per_device: int = 60,
    device_offset: int = 0,
) -> list[BehavioralRecord]:
    """Generate controlled scenarios; no field-performance claims."""

    if n_devices < 3 or packets_per_device < 12:
        raise DatasetError("At least 3 devices and 12 packets required")

    if type(device_offset) is not int or device_offset < 0:
        raise DatasetError("Invalid simulated device offset")

    rng = random.Random(seed)

    ca = CertificateAuthority.generate()
    registry = DeviceRegistry()

    validator = CertificateValidator(ca.certificate, registry)
    verifier = SignatureVerifier(validator, registry)
    gate = CryptographicGate(verifier)

    extractor = BehavioralFeatureExtractor(window_size=20)

    start = datetime.now(UTC).replace(microsecond=0)
    modes = tuple(MODE_INTERVALS_SECONDS)

    records = []

    for d in range(n_devices):
        serial = d + device_offset
        device_id = (
            f"D{serial}"
            if d % 3 == 0
            else (
                f"EDGE-C4-{serial:06d}"
                if d % 3 == 1
                else f"GEONEX-SIMULATED-HUB-{serial:06d}"
            )
        )
        steady_reporting = d % 4 == 0
        zone_id = "Z01" if d % 2 == 0 else "Z02"

        sim = register_simulated_device(
            ca, registry, device_id, zone_id
        )

        observed = start
        battery = 4.0 + rng.uniform(0.0, 0.2)
        restart_count = 0

        onset = packets_per_device // 3
        onset += rng.randrange(max(1, packets_per_device // 5))

        duration = max(2, packets_per_device // 5)
        scenario = "BURST" if d % 2 == 0 else "ERRATIC"

        for index in range(packets_per_device):
            mode_index = index // max(1, packets_per_device // 5)
            mode = modes[(mode_index + d) % len(modes)]
            expected = MODE_INTERVALS_SECONDS[mode]

            suspicious = onset <= index < onset + duration

            if suspicious and scenario == "BURST":
                factor = rng.uniform(0.15, 0.45)
            elif suspicious:
                factor = rng.choice([
                    rng.uniform(0.3, 0.6),
                    rng.uniform(1.8, 3.0),
                ])
            else:
                factor = (
                    1.0
                    if steady_reporting
                    else rng.uniform(0.85, 1.15)
                )

                # Legitimate reporting disruptions also exist.
                if not steady_reporting and rng.random() < 0.08:
                    factor *= rng.uniform(1.4, 2.6)

            observed += timedelta(seconds=expected * factor)

            if index == packets_per_device // 2:
                sim.reboot(f"boot-{device_id}-{index}")
                restart_count += 1

            # Radio conditions are not used as ground-truth labels.
            adverse_radio = rng.random() < 0.15

            if adverse_radio:
                rssi = rng.uniform(-100, -85)
                snr = rng.uniform(-3, 4)
                retries = rng.randint(1, 5)
            else:
                rssi = rng.uniform(-78, -62)
                snr = rng.uniform(5, 12)
                retries = rng.randint(0, 1)

            battery = max(3.3, battery - rng.uniform(0.0001, 0.001))

            envelope = sim.sign_telemetry(
                packet_id=rng.choice([
                    f"P{serial}-{index}",
                    f"{device_id}-P-{index:05d}",
                    f"GEONEX-TELEMETRY-{serial}-PACKET-{index:06d}",
                ]),
                observed_at=observed,
                measurements=[
                    {
                        "sensor_instance_id": rng.choice([
                            "rain-1",
                            f"rain-{serial}",
                            f"rainfall-monitor-{serial}",
                        ]),
                        "sensor_type": "RAINGAUGE",
                        "value": round(rng.uniform(0, 5), 2),
                        "unit": "mm",
                    }
                ],
                device_health={
                    "battery_voltage": round(battery, 4),
                    "restart_count": restart_count,
                    "sensor_read_error": rng.random() < 0.03,
                },
            ).envelope

            received_at = observed + timedelta(milliseconds=250)

            # Simulated receiver observations, not signed device fields.
            envelope["gateway"] = {
                "received_at": received_at.isoformat(),
                "rssi_dbm": rssi,
                "snr_db": snr,
                "retry_count": retries,
                "gateway_id": "SIM-GATEWAY",
            }

            record = collect_simulated_record(
                gate,
                extractor,
                json.dumps(envelope).encode(),
                device_id=device_id,
                zone_id=zone_id,
                received_at=received_at,
                operating_mode=mode,
                label=SUSPICIOUS_LABEL if suspicious else TRUSTED_LABEL,
                scenario_id=(
                    f"{device_id}:{scenario}"
                    if suspicious
                    else f"{device_id}:NORMAL"
                ),
            )

            if record is None:
                raise DatasetError(
                    f"Generated packet failed mandatory checks: {device_id}"
                )

            records.append(record)

    return records


def save_runtime_dataset(records, directory, *, seed, device_offset=0):
    report = audit_records(records)
    require_valid_dataset(report)

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=False)

    dataset_path = directory / "behavioral_records.jsonl"

    with dataset_path.open("w", encoding="utf-8") as output:
        for record in records:
            payload = asdict(record)
            payload["observed_at"] = record.observed_at.isoformat()

            output.write(
                json.dumps(payload, allow_nan=False) + "\n"
            )

    manifest = {
        "generator_version": "c4-runtime-simulation/2.0",
        "seed": seed,
        "device_offset": device_offset,
        "feature_window_size": 20,
        "source_origin": "SIMULATED",
        "production_approved": False,
        "label_basis": "Scripted controlled behavioral episodes",
        "dataset_improvements": [
            "Variable device identifier lengths",
            "Variable packet identifier lengths",
            "Variable sensor identifier lengths",
            "Legitimate steady reporting",
            "Jittered normal reporting",
            "Controlled suspicious timing episodes",
        ],
        "audit": report,
    }

    (directory / "manifest.json").write_text(
        json.dumps(manifest, indent=2),
        encoding="utf-8",
    )

    return report


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--output", required=True)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--devices", type=int, default=24)
    parser.add_argument("--packets", type=int, default=60)
    parser.add_argument("--device-offset", type=int, default=0)

    args = parser.parse_args()

    records = generate_runtime_records(
        seed=args.seed,
        n_devices=args.devices,
        packets_per_device=args.packets,
        device_offset=args.device_offset,
    )

    report = save_runtime_dataset(
        records,
        args.output,
        seed=args.seed,
        device_offset=args.device_offset,
    )

    print(json.dumps({
        "record_count": report["record_count"],
        "device_count": report["device_count"],
        "label_counts": report["label_counts"],
        "source_origin_counts": report["source_origin_counts"],
        "operating_mode_counts": report["operating_mode_counts"],
        "training_input_valid": report["training_input_valid"],
        "dataset_sha256": report["dataset_sha256"],
        "production_approved": False,
    }, indent=2))


if __name__ == "__main__":
    main()
