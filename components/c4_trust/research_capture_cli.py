"""Offline, file-based signed telemetry research collection."""

import argparse
import base64
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from cryptography import x509

from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.research_capture_runner import (
    CaptureInput,
    run_signed_capture,
)
from components.c4_trust.research_capture_store import save_capture_batch
from shared.enums import SourceOrigin

CONFIG_VERSION = "c4-research-collection/1.0"

MAX_CONFIG_BYTES = 2 * 1024 * 1024
MAX_CAPTURE_BYTES = 64 * 1024 * 1024
MAX_CAPTURE_RECORDS = 10000
MAX_ENVELOPE_BYTES = 64 * 1024


def read_verified_file(
    path: str | Path,
    *,
    expected_sha256: str,
    maximum_bytes: int,
) -> bytes:

    with Path(path).open("rb") as file:
        payload = file.read(maximum_bytes + 1)

    if len(payload) > maximum_bytes:
        raise ValueError("Research input exceeds permitted size")

    if hashlib.sha256(payload).hexdigest() != expected_sha256:
        raise ValueError("Research input SHA-256 mismatch")

    return payload


def unique_json_object(pairs):

    result = {}

    for key, value in pairs:

        if key in result:
            raise ValueError("Duplicate JSON key")

        result[key] = value

    return result


def parse_json_object(payload):

    result = json.loads(
        payload,
        object_pairs_hook=unique_json_object,
    )

    if not isinstance(result, dict):
        raise ValueError("JSON object required")

    return result


def required_text(value: Any, name: str) -> str:

    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Invalid {name}")

    return value


def process_capture_files(
    config_path: str | Path,
    capture_path: str | Path,
    output: str | Path,
    *,
    config_sha256: str,
    capture_sha256: str,
) -> dict[str, Any]:

    output = Path(output)

    if output.exists():
        raise FileExistsError("Capture output already exists")

    config_bytes = read_verified_file(
        config_path,
        expected_sha256=config_sha256,
        maximum_bytes=MAX_CONFIG_BYTES,
    )

    capture_bytes = read_verified_file(
        capture_path,
        expected_sha256=capture_sha256,
        maximum_bytes=MAX_CAPTURE_BYTES,
    )

    config = parse_json_object(config_bytes)

    if config.get("schema_version") != CONFIG_VERSION:
        raise ValueError("Unsupported collection configuration")

    origin = SourceOrigin(config["source_origin"])

    if origin not in (
        SourceOrigin.SIMULATED,
        SourceOrigin.PHYSICAL_DEMO,
    ):
        raise ValueError("Unsupported capture origin")

    run_id = required_text(
        config["collection_run_id"],
        "collection run ID",
    )

    trusted_root = x509.load_pem_x509_certificate(
        config["trusted_root_pem"].encode("utf-8")
    )

    registry = DeviceRegistry()

    bindings = {}

    registered_devices = set()

    for binding in config["bindings"]:

        binding_id = required_text(
            binding["binding_id"],
            "binding ID",
        )

        device_id = required_text(
            binding["device_id"],
            "device ID",
        )

        zone_id = required_text(
            binding["zone_id"],
            "zone ID",
        )

        if (
            binding_id in bindings
            or device_id in registered_devices
        ):
            raise ValueError("Duplicate trusted device binding")

        certificate = x509.load_pem_x509_certificate(
            binding["device_certificate_pem"].encode("utf-8")
        )

        registry.register_device(
            device_id,
            zone_id,
        )

        registry.register_certificate(
            device_id,
            certificate,
        )

        bindings[binding_id] = (
            device_id,
            zone_id,
        )

        registered_devices.add(device_id)

    if not bindings:
        raise ValueError("At least one trusted device binding required")

    inputs = []

    for line in capture_bytes.splitlines():

        if not line.strip():
            continue

        if len(inputs) >= MAX_CAPTURE_RECORDS:
            raise ValueError("Too many capture observations")

        item = parse_json_object(line)

        binding_id = required_text(
            item["binding_id"],
            "binding ID",
        )

        if binding_id not in bindings:
            raise ValueError("Unknown collection binding")

        device_id, zone_id = bindings[binding_id]

        raw = base64.b64decode(
            item["raw_envelope_base64"],
            validate=True,
        )

        if not raw or len(raw) > MAX_ENVELOPE_BYTES:
            raise ValueError("Invalid signed envelope size")

        interval = item.get("expected_interval_seconds")

        if interval is not None and (
            type(interval) not in (int, float)
        ):
            raise ValueError("Invalid expected reporting interval")

        inputs.append(CaptureInput(
            raw_envelope=raw,
            received_at=datetime.fromisoformat(
                item["received_at"]
            ),
            expected_device_id=device_id,
            expected_zone=zone_id,
            operating_mode=required_text(
                item["operating_mode"],
                "operating mode",
            ),
            scenario_id=required_text(
                item["scenario_id"],
                "scenario ID",
            ),
            expected_interval_seconds=interval,
        ))

    result = run_signed_capture(
        inputs,
        trusted_root=trusted_root,
        registry=registry,
        source_origin=origin,
        collection_run_id=run_id,
    )

    manifest = None

    if result.records:

        manifest = save_capture_batch(
            result.records,
            output,
        )

    else:

        output.mkdir(
            parents=True,
            exist_ok=False,
        )

    report = {
        "collection_run_id": run_id,
        "source_origin": origin.value,
        "registered_devices": len(bindings),
        "submitted": result.submitted,
        "collected": result.collected,
        "rejected": result.rejected,
        "duplicates": result.duplicates,
        "config_sha256": config_sha256,
        "input_capture_sha256": capture_sha256,
        "capture_saved": manifest is not None,
        "observations_sha256": (
            manifest["capture_file_sha256"]
            if manifest else None
        ),
        "external_provenance_review_required": True,
        "physical_hardware_verified": False,
        "training_ready": False,
        "production_approved": False,
    }

    with (output / "runner_report.json").open(
        "x", encoding="utf-8"
    ) as file:
        json.dump(report, file, indent=2)

    return report


def main() -> int:

    parser = argparse.ArgumentParser(
        description="Collect offline signed C4 research telemetry"
    )

    parser.add_argument("--config", required=True)
    parser.add_argument("--capture", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--config-sha256", required=True)
    parser.add_argument("--capture-sha256", required=True)

    args = parser.parse_args()

    try:

        report = process_capture_files(
            args.config,
            args.capture,
            args.output,
            config_sha256=args.config_sha256,
            capture_sha256=args.capture_sha256,
        )

    except (ValueError, OSError, TypeError, KeyError) as error:

        print(
            f"Capture failed: {type(error).__name__}",
            file=sys.stderr,
        )

        return 2

    print(json.dumps(report, indent=2))

    return 0 if report["collected"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
