"""Export validated simulated C4 research captures."""

import csv
import hashlib
import io
import json
from pathlib import Path
from typing import Any

from components.c4_trust.behavioral_features import (
    CATEGORICAL_FEATURES,
    NUMERIC_FEATURES,
)
from components.c4_trust.dataset_audit import audit_records
from components.c4_trust.dataset_loader import load_dataset
from components.c4_trust.research_labeling import (
    label_simulated_capture,
)

FEATURE_COLUMNS = tuple(
    NUMERIC_FEATURES + CATEGORICAL_FEATURES
)

METADATA_COLUMNS = (
    "device_id",
    "packet_id",
    "boot_id",
    "scenario_id",
    "observed_at",
    "received_at",
    "source_origin",
    "collection_run_id",
    "label",
    "label_basis",
    "label_status",
)


def export_simulated_capture(
    directory: str | Path,
    plan_path: str | Path,
    output: str | Path,
    *,
    expected_capture_sha256: str,
    expected_plan_sha256: str,
) -> dict[str, Any]:

    records = label_simulated_capture(
        directory,
        plan_path,
        expected_capture_sha256=expected_capture_sha256,
        expected_plan_sha256=expected_plan_sha256,
    )

    jsonl_bytes = "".join(
        json.dumps(
            record,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        ) + "\n"
        for record in records
    ).encode("utf-8")

    buffer = io.StringIO(newline="")

    columns = [
        *METADATA_COLUMNS,
        "capture_sha256",
        "plan_sha256",
        *(f"features.{name}" for name in FEATURE_COLUMNS),
    ]

    writer = csv.DictWriter(
        buffer,
        fieldnames=columns,
    )

    writer.writeheader()

    for record in records:

        row = {
            name: record[name]
            for name in METADATA_COLUMNS
        }

        row["capture_sha256"] = expected_capture_sha256
        row["plan_sha256"] = expected_plan_sha256

        for name in FEATURE_COLUMNS:
            row[f"features.{name}"] = record["features"][name]

        writer.writerow(row)

    csv_bytes = buffer.getvalue().encode("utf-8")

    output = Path(output)

    output.mkdir(parents=True, exist_ok=False)

    jsonl_path = output / "behavioral_records.jsonl"
    csv_path = output / "behavioral_records.csv"

    with jsonl_path.open("xb") as file:
        file.write(jsonl_bytes)

    with csv_path.open("xb") as file:
        file.write(csv_bytes)

    jsonl_records = load_dataset(jsonl_path)
    csv_records = load_dataset(csv_path)

    if len(jsonl_records) != len(csv_records):
        raise ValueError("JSONL and CSV record counts disagree")

    for left, right in zip(
        jsonl_records,
        csv_records,
        strict=True,
    ):

        for name in (
            "packet_id",
            "device_id",
            "boot_id",
            "scenario_id",
            "observed_at",
            "source_origin",
            "label",
        ):
            if getattr(left, name) != getattr(right, name):
                raise ValueError(
                    f"Export metadata mismatch: {name}"
                )

        for name in FEATURE_COLUMNS:

            if left.features[name] != right.features[name]:
                raise ValueError(
                    f"Export feature mismatch: {name}"
                )

    jsonl_audit = audit_records(jsonl_records)
    csv_audit = audit_records(csv_records)

    manifest = {
        "export_version": "c4-research-export/1.0",
        "source_origin": "SIMULATED",
        "record_count": len(records),
        "label_basis": (
            "Predeclared controlled simulation schedule"
        ),
        "source_capture_sha256": expected_capture_sha256,
        "source_plan_sha256": expected_plan_sha256,
        "jsonl_sha256": hashlib.sha256(
            jsonl_bytes
        ).hexdigest(),
        "csv_sha256": hashlib.sha256(
            csv_bytes
        ).hexdigest(),
        "format_parity_verified": True,
        "jsonl_audit": jsonl_audit,
        "csv_audit": csv_audit,
        "functional_only": True,
        "training_ready": False,
        "external_provenance_review_required": True,
        "physical_hardware_verified": False,
        "production_approved": False,
    }

    with (output / "manifest.json").open(
        "x", encoding="utf-8"
    ) as file:
        json.dump(manifest, file, indent=2)

    return manifest
