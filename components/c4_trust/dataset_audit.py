"""Structural quality and provenance audit for C4 training datasets."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from components.c4_trust.behavioral_features import (
    FEATURE_SCHEMA_VERSION,
    MODE_INTERVALS_SECONDS,
    NUMERIC_FEATURES,
)
from components.c4_trust.dataset_loader import (
    VALID_LABELS,
    BehavioralRecord,
    DatasetError,
)
from shared.enums import SourceOrigin


def valid_identifier(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value == value.strip()
        and value.lower() not in {"none", "null", "nan", "unknown"}
    )


def audit_records(records: list[BehavioralRecord]) -> dict[str, Any]:
    """Audit records without silently changing or imputing their data."""
    issues: Counter = Counter()
    warnings: Counter = Counter()
    labels: Counter = Counter()
    origins: Counter = Counter()
    modes: Counter = Counter()

    devices = set()
    scenarios = set()
    packets = set()
    timestamps = []
    hashes = []

    valid_origins = {origin.value for origin in SourceOrigin}

    feature_stats = {
        name: {
            "present": 0,
            "missing": 0,
            "invalid": 0,
            "min": None,
            "max": None,
        }
        for name in NUMERIC_FEATURES
    }

    if not records:
        issues["EMPTY_DATASET"] += 1

    for record in records:
        if record.label in VALID_LABELS:
            labels[record.label] += 1
        else:
            issues["INVALID_LABEL"] += 1

        origin = record.source_origin

        if isinstance(origin, str):
            origins[origin] += 1

        if origin not in valid_origins:
            issues["INVALID_SOURCE_ORIGIN"] += 1

        if valid_identifier(record.device_id):
            devices.add(record.device_id)
        else:
            issues["INVALID_DEVICE_ID"] += 1

        if valid_identifier(record.scenario_id):
            scenarios.add(record.scenario_id)
        else:
            issues["INVALID_SCENARIO_ID"] += 1

        if not valid_identifier(record.packet_id):
            issues["MISSING_PACKET_ID"] += 1
        elif record.packet_id in packets:
            issues["DUPLICATE_PACKET_ID"] += 1
        else:
            packets.add(record.packet_id)

        if not valid_identifier(record.boot_id):
            warnings["MISSING_BOOT_ID"] += 1

        observed = record.observed_at

        if (
            not isinstance(observed, datetime)
            or observed.utcoffset() is None
        ):
            issues["INVALID_OBSERVED_AT"] += 1
        else:
            timestamps.append(observed.astimezone(UTC))

        features = record.features

        if not isinstance(features, dict):
            issues["INVALID_FEATURE_OBJECT"] += 1
            features = {}

        if features.get("schema_version") != FEATURE_SCHEMA_VERSION:
            issues["INVALID_FEATURE_SCHEMA"] += 1

        if (
            "device_id" in features
            and features["device_id"] != record.device_id
        ):
            issues["FEATURE_DEVICE_MISMATCH"] += 1

        if any(key in features for key in (
            "label", "trust_label", "routing_outcome", "reason_codes"
        )):
            issues["OUTCOME_FIELDS_IN_FEATURES"] += 1

        mode = features.get("operating_mode")

        if isinstance(mode, str) and mode in MODE_INTERVALS_SECONDS:
            modes[mode] += 1
        else:
            issues["INVALID_OPERATING_MODE"] += 1

        for name in NUMERIC_FEATURES:
            stats = feature_stats[name]

            if name not in features:
                issues[f"MISSING_FEATURE:{name}"] += 1

            value = features.get(name)

            if value is None:
                stats["missing"] += 1

                if name in {
                    "packet_size_bytes", "expected_interval_seconds"
                }:
                    issues[f"MISSING_REQUIRED_VALUE:{name}"] += 1

                continue

            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
            ):
                stats["invalid"] += 1
                issues[f"INVALID_NUMERIC:{name}"] += 1
                continue

            try:
                number = float(value)
            except (ValueError, OverflowError):
                number = float("nan")

            if not math.isfinite(number):
                stats["invalid"] += 1
                issues[f"INVALID_NUMERIC:{name}"] += 1
                continue

            if (
                name in {"packet_size_bytes", "expected_interval_seconds"}
                and number <= 0
            ):
                stats["invalid"] += 1
                issues[f"INVALID_RANGE:{name}"] += 1
                continue

            if (
                name == "gap_ratio" and not 0 <= number <= 1
                or name == "sensor_read_error" and number not in (0, 1)
            ):
                stats["invalid"] += 1
                issues[f"INVALID_RANGE:{name}"] += 1
                continue

            stats["present"] += 1

            if stats["min"] is None or number < stats["min"]:
                stats["min"] = number

            if stats["max"] is None or number > stats["max"]:
                stats["max"] = number

        payload = {
            "features": record.features,
            "label": record.label,
            "device_id": record.device_id,
            "scenario_id": record.scenario_id,
            "packet_id": record.packet_id,
            "boot_id": record.boot_id,
            "source_origin": record.source_origin,
            "observed_at": (
                observed.isoformat()
                if isinstance(observed, datetime)
                else observed
            ),
        }

        try:
            canonical = json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")

            hashes.append(hashlib.sha256(canonical).hexdigest())

        except (ValueError, TypeError):
            issues["NON_SERIALIZABLE_RECORD"] += 1

    if set(labels) != VALID_LABELS:
        issues["MISSING_BEHAVIORAL_CLASS"] += 1

    if len(origins) > 1:
        warnings["MIXED_PROVENANCE"] += 1

    count = len(records)

    for stats in feature_stats.values():
        stats["coverage_percent"] = (
            round(100 * stats["present"] / count, 2)
            if count
            else 0.0
        )

    functional_only = bool(origins) and set(origins) <= {
        "SYNTHETIC", "SIMULATED"
    }

    return {
        "audit_version": "c4-dataset-audit/1.0",
        "training_input_valid": not bool(issues),
        "record_count": count,
        "device_count": len(devices),
        "scenario_count": len(scenarios),
        "unique_packet_count": len(packets),
        "label_counts": dict(labels),
        "source_origin_counts": dict(origins),
        "operating_mode_counts": dict(modes),
        "observed_at_start": (
            min(timestamps).isoformat() if timestamps else None
        ),
        "observed_at_end": (
            max(timestamps).isoformat() if timestamps else None
        ),
        "feature_statistics": feature_stats,
        "issues": dict(issues),
        "warnings": dict(warnings),
        "dataset_sha256": (
            hashlib.sha256(
                "\n".join(sorted(hashes)).encode("utf-8")
            ).hexdigest()
            if count and len(hashes) == count
            else None
        ),
        "functional_only": functional_only,
        "external_provenance_review_required": True,
        "production_approved": False,
    }


def require_valid_dataset(report: dict[str, Any]) -> None:
    if not report.get("training_input_valid"):
        raise DatasetError(
            f"Dataset audit failed: {report.get('issues')}"
        )
