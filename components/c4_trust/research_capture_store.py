"""Persistent storage for unreviewed C4 research captures."""

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from components.c4_trust.behavioral_features import (
    CATEGORICAL_FEATURES,
    FEATURE_SCHEMA_VERSION,
    NUMERIC_FEATURES,
)
from components.c4_trust.research_capture import (
    ALLOWED_ORIGINS,
    CAPTURE_SCHEMA_VERSION,
)

BATCH_SCHEMA_VERSION = "c4-research-capture-batch/1.0"


def validate_capture_batch(
    records: list[dict[str, Any]],
) -> dict[str, Any]:

    if not records:
        raise ValueError("Capture batch must not be empty")

    origins = set()
    run_ids = set()
    packet_keys = set()

    for record in records:
        if record.get("capture_schema_version") != CAPTURE_SCHEMA_VERSION:
            raise ValueError("Unsupported capture schema")

        origin = record.get("source_origin")

        if origin not in {item.value for item in ALLOWED_ORIGINS}:
            raise ValueError("Unsupported capture origin")

        if (
            "label" not in record
            or record["label"] is not None
            or record.get("label_status") != "UNREVIEWED"
            or record.get("label_basis") is not None
        ):
            raise ValueError("Only unreviewed captures are allowed")

        if record.get("mandatory_security_pass") is not True:
            raise ValueError("Security-verified observation required")

        if record.get("production_approved") is not False:
            raise ValueError("Production approval is not permitted")

        if record.get("physical_hardware_verified") is not False:
            raise ValueError("Hardware verification is not established")

        if record.get("external_provenance_review_required") is not True:
            raise ValueError("External provenance review required")

        for field in (
            "collection_run_id",
            "scenario_id",
            "packet_id",
            "device_id",
            "boot_id",
            "observed_at",
            "received_at",
        ):
            value = record.get(field)

            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Missing or invalid {field}")

        digest = record.get("payload_sha256", "")

        if (
            not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        ):
            raise ValueError("Invalid payload fingerprint")

        features = record.get("features")

        if not isinstance(features, dict):
            raise ValueError("Behavioral features required")

        if features.get("schema_version") != FEATURE_SCHEMA_VERSION:
            raise ValueError("Incorrect behavioral feature schema")

        for feature in NUMERIC_FEATURES + CATEGORICAL_FEATURES:
            if feature not in features:
                raise ValueError(f"Missing feature: {feature}")

        key = (
            record["device_id"],
            record["packet_id"],
        )

        if key in packet_keys:
            raise ValueError("Duplicate capture observation")

        packet_keys.add(key)
        origins.add(origin)
        run_ids.add(record["collection_run_id"])

    if len(origins) != 1:
        raise ValueError("Mixed source origins are not permitted")

    if len(run_ids) != 1:
        raise ValueError("Mixed collection runs are not permitted")

    return {
        "batch_schema_version": BATCH_SCHEMA_VERSION,
        "capture_schema_version": CAPTURE_SCHEMA_VERSION,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "collection_run_id": next(iter(run_ids)),
        "source_origin": next(iter(origins)),
        "record_count": len(records),
        "label_status": "UNREVIEWED",
        "training_ready": False,
        "physical_hardware_verified": False,
        "external_provenance_review_required": True,
        "production_approved": False,
    }


def save_capture_batch(
    records: list[dict[str, Any]],
    output: str | Path,
) -> dict[str, Any]:

    manifest = validate_capture_batch(records)

    payload = "".join(
        json.dumps(
            record,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ) + "\n"
        for record in records
    ).encode("utf-8")

    manifest["capture_file_sha256"] = hashlib.sha256(
        payload
    ).hexdigest()

    directory = Path(output)
    directory.mkdir(parents=True, exist_ok=False)

    with (directory / "observations.jsonl").open("xb") as file:
        file.write(payload)

    with (directory / "manifest.json").open(
        "x", encoding="utf-8"
    ) as file:
        json.dump(manifest, file, indent=2)

    return manifest


def load_capture_batch(
    directory: str | Path,
) -> list[dict[str, Any]]:

    directory = Path(directory)

    manifest = json.loads(
        (directory / "manifest.json").read_text(
            encoding="utf-8"
        )
    )

    payload = (
        directory / "observations.jsonl"
    ).read_bytes()

    actual_digest = hashlib.sha256(payload).hexdigest()

    if actual_digest != manifest.get("capture_file_sha256"):
        raise ValueError("Capture file integrity check failed")

    records = [
        json.loads(line)
        for line in payload.decode("utf-8").splitlines()
        if line.strip()
    ]

    expected = validate_capture_batch(records)
    expected["capture_file_sha256"] = actual_digest

    if manifest != expected:
        raise ValueError("Capture manifest does not match records")

    return records
