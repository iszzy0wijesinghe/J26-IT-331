"""Research dataset and experiment identities for GeoNex C3."""

import hashlib
import json
from dataclasses import asdict
from datetime import UTC, datetime
from enum import Enum

from components.c3_forecasting.research_splitter import (
    ResearchDatasetSplit,
    validate_research_split,
)

RESEARCH_IDENTITY_VERSION = "1.0.0"


def canonical_value(value):
    """Convert supported values into deterministic JSON data."""

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timezone-aware timestamp required")

        return value.astimezone(UTC).isoformat()

    if isinstance(value, Enum):
        return canonical_value(value.value)

    if isinstance(value, dict):
        return {str(key): canonical_value(item) for key, item in value.items()}

    if isinstance(value, (tuple, list)):
        return [canonical_value(item) for item in value]

    return value


def canonical_bytes(value) -> bytes:
    """Encode structured data deterministically."""

    return json.dumps(
        canonical_value(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def fingerprint(value) -> str:
    """Calculate a SHA-256 content fingerprint."""

    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def example_identity(example) -> tuple:
    """Return the chronological identity of an example."""

    return (
        example.forecast_origin,
        example.zone_id,
        example.sensor_instance_id,
        example.requested_horizon_seconds,
    )


def examples_fingerprint(examples) -> str:
    """Fingerprint ordered research examples incrementally."""

    digest = hashlib.sha256()

    digest.update(RESEARCH_IDENTITY_VERSION.encode("utf-8"))

    for example in sorted(
        examples,
        key=example_identity,
    ):
        payload = canonical_bytes(asdict(example))

        digest.update(len(payload).to_bytes(8, "big"))

        digest.update(payload)

    return digest.hexdigest()


def research_split_fingerprint(
    split: ResearchDatasetSplit,
) -> str:
    """Identify one complete research evaluation split."""

    validate_research_split(split)

    dataset = split.dataset

    metadata = {
        "identity_version": (RESEARCH_IDENTITY_VERSION),
        "dataset_version": dataset.dataset_version,
        "source_origin": dataset.source_origin.value,
        "assessment_context": (dataset.assessment_context),
        "label_cutoff": dataset.label_cutoff,
        "dataset_ids": sorted(dataset.dataset_ids),
        "source_file_hashes": sorted(dataset.source_file_hashes),
        "replay_policy_sha256": (dataset.replay_policy_sha256),
        "feature_config_sha256": (dataset.feature_config_sha256),
        "registry_sha256": dataset.registry_sha256,
        "skipped_reasons": dataset.skipped_reasons,
        "split_version": split.split_version,
        "validation_start": split.validation_start,
        "test_start": split.test_start,
        "embargo_seconds": split.embargo_seconds,
        "train_sha256": examples_fingerprint(split.train.examples),
        "validation_sha256": examples_fingerprint(split.validation.examples),
        "test_sha256": examples_fingerprint(split.test.examples),
        "purged_sha256": examples_fingerprint(item.example for item in split.purged),
        "purge_audit": [
            {
                "identity": example_identity(item.example),
                "reason": item.reason,
            }
            for item in sorted(
                split.purged,
                key=lambda item: example_identity(item.example),
            )
        ],
    }

    return fingerprint(metadata)
