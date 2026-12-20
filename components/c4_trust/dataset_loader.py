"""Dataset loading and synthetic fixture generation for C4 behavioral ML.

Data formats
------------

- JSONL: one JSON object per line::

    {"features": {...C4FS_BEHAVIORAL_V1 dict...},
     "label": "TRUSTED" | "SUSPICIOUS",
     "device_id": "...", "boot_id": "...", "scenario_id": "...",
     "observed_at": "ISO-8601", "source_origin": "SYNTHETIC"}

- CSV: same fields flattened (``features.*`` columns expanded); kept for
  compatibility with tabular exports.

Splitting
---------
``split_records`` performs GROUPED splitting: all records sharing a
``scenario_id`` (falling back to ``device_id`` when absent) stay in one
partition, preventing attack-template and device leakage. Within the
assignment, groups are distributed by a seeded hash so splits are
reproducible (~60/20/20 train/validation/test).

Synthetic fixture
-----------------
``generate_synthetic_records`` produces clearly-labeled SYNTHETIC data
for functional pipeline validation ONLY. It is NOT a research dataset
and no model performance claims may be derived from it.
"""

from __future__ import annotations

import csv
import hashlib
import json
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from components.c4_trust.behavioral_features import (
    CATEGORICAL_FEATURES,
    FEATURE_SCHEMA_VERSION,
    NUMERIC_FEATURES,
)

TRUSTED_LABEL = "TRUSTED"
SUSPICIOUS_LABEL = "SUSPICIOUS"
VALID_LABELS = {TRUSTED_LABEL, SUSPICIOUS_LABEL}


class DatasetError(ValueError):
    """Raised on dataset format/schema violations."""


@dataclass(frozen=True)
class BehavioralRecord:
    """One labeled behavioral training/evaluation record."""

    features: dict[str, Any]
    label: str
    device_id: str
    scenario_id: str
    boot_id: str | None = None
    observed_at: datetime | None = None
    source_origin: str = "SYNTHETIC"
    packet_id: str | None = None


@dataclass(frozen=True)
class DatasetSplit:
    train: list[BehavioralRecord] = field(default_factory=list)
    validation: list[BehavioralRecord] = field(default_factory=list)
    test: list[BehavioralRecord] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _record_from_dict(data: dict[str, Any], *, line: int = 0) -> BehavioralRecord:
    try:
        features = data["features"]
        label = data["label"]
        device_id = data["device_id"]
        scenario_id = data.get("scenario_id") or f"device:{device_id}"
    except KeyError as exc:
        raise DatasetError(f"record missing required key {exc} (line {line})") from exc

    if not isinstance(features, dict):
        raise DatasetError(f"features must be an object (line {line})")
    if features.get("schema_version") != FEATURE_SCHEMA_VERSION:
        raise DatasetError(
            f"unsupported feature schema {features.get('schema_version')!r} "
            f"(line {line})"
        )
    for name in NUMERIC_FEATURES + CATEGORICAL_FEATURES:
        if name not in features:
            raise DatasetError(f"missing feature {name!r} (line {line})")
    if label not in VALID_LABELS:
        raise DatasetError(f"invalid label {label!r} (line {line})")

    observed_raw = data.get("observed_at")
    observed_at = None
    if observed_raw:
        try:
            observed_at = datetime.fromisoformat(
                str(observed_raw).replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise DatasetError(f"invalid observed_at (line {line})") from exc

    return BehavioralRecord(
        features=features,
        label=label,
        device_id=str(device_id),
        scenario_id=str(scenario_id),
        boot_id=data.get("boot_id"),
        observed_at=observed_at,
        source_origin=str(data.get("source_origin") or "UNSPECIFIED"),
        packet_id=data.get("packet_id"),
    )


def load_jsonl(path: str | Path) -> list[BehavioralRecord]:
    records: list[BehavioralRecord] = []
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError as exc:
                raise DatasetError(f"invalid JSON on line {i}: {exc}") from exc
            records.append(_record_from_dict(data, line=i))
    return records


def load_csv(path: str | Path) -> list[BehavioralRecord]:
    records: list[BehavioralRecord] = []
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)

        required_columns = {
            "device_id",
            "label",
            *(f"features.{name}" for name in NUMERIC_FEATURES + CATEGORICAL_FEATURES),
        }

        missing_columns = required_columns - set(reader.fieldnames or [])

        if missing_columns:
            raise DatasetError(
                f"missing CSV columns: {sorted(missing_columns)}"
            )

        for i, row in enumerate(reader, 2):
            features = {
                name: _csv_value(row.get(f"features.{name}"))
                for name in NUMERIC_FEATURES + CATEGORICAL_FEATURES
            }
            features["schema_version"] = FEATURE_SCHEMA_VERSION
            data = {
                "features": features,
                "label": row.get("label"),
                "device_id": row.get("device_id"),
                "scenario_id": row.get("scenario_id"),
                "boot_id": row.get("boot_id") or None,
                "observed_at": row.get("observed_at") or None,
                "source_origin": row.get("source_origin"),
                "packet_id": row.get("packet_id") or None,
            }
            records.append(_record_from_dict(data, line=i))
    return records


def _csv_value(raw: str | None) -> Any:
    if raw is None or raw == "":
        return None
    if raw in ("True", "true"):
        return True
    if raw in ("False", "false"):
        return False
    try:
        if "." in raw or "e" in raw.lower():
            return float(raw)
        return int(raw)
    except ValueError:
        return raw


def load_dataset(path: str | Path) -> list[BehavioralRecord]:
    """Load a dataset by extension (.jsonl or .csv)."""
    p = Path(path)
    if p.suffix.lower() == ".jsonl":
        return load_jsonl(p)
    if p.suffix.lower() == ".csv":
        return load_csv(p)
    raise DatasetError(f"unsupported dataset extension: {p.suffix}")


# ---------------------------------------------------------------------------
# Grouped splitting
# ---------------------------------------------------------------------------


def split_records(
    records: list[BehavioralRecord],
    *,
    seed: int = 42,
    train_fraction: float = 0.6,
    validation_fraction: float = 0.2,
) -> DatasetSplit:
    """Keep connected device/scenario groups in one partition.

    Every partition must contain both behavioral classes.
    Target proportions are approximate because groups are indivisible.
    """
    if not records:
        raise DatasetError("Cannot split an empty dataset")

    if not (
        0 < train_fraction < 1
        and 0 < validation_fraction < 1
        and train_fraction + validation_fraction < 1
    ):
        raise DatasetError("Invalid split fractions")

    fractions = (
        train_fraction,
        validation_fraction,
        1 - train_fraction - validation_fraction,
    )

    parents = list(range(len(records)))

    def find(index):
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    def union(left, right):
        left_root = find(left)
        right_root = find(right)

        if left_root != right_root:
            parents[right_root] = left_root

    seen = {}

    for index, record in enumerate(records):
        if record.label not in VALID_LABELS:
            raise DatasetError("Invalid behavioral class")

        if (
            not isinstance(record.device_id, str)
            or not record.device_id.strip()
        ):
            raise DatasetError("A valid device_id is required")

        keys = [("device", record.device_id)]

        if record.scenario_id:
            keys.append(("scenario", record.scenario_id))

        for key in keys:
            previous = seen.setdefault(key, index)
            union(index, previous)

    connected = {}

    for index, record in enumerate(records):
        connected.setdefault(find(index), []).append(record)

    groups = []

    for members in connected.values():
        trusted = sum(r.label == TRUSTED_LABEL for r in members)
        suspicious = len(members) - trusted

        group_key = min(
            (r.device_id, r.scenario_id or "")
            for r in members
        )

        digest = hashlib.sha256(
            f"{seed}:{group_key}".encode()
        ).hexdigest()

        groups.append((members, (trusted, suspicious), digest))

    groups.sort(key=lambda group: (len(group[0]), group[2]))

    mixed = [
        group for group in groups
        if all(group[1])
    ]

    trusted_only = [
        group for group in groups
        if group[1][0] and not group[1][1]
    ]

    suspicious_only = [
        group for group in groups
        if group[1][1] and not group[1][0]
    ]

    if (
        len(mixed) + len(trusted_only) < 3
        or len(mixed) + len(suspicious_only) < 3
    ):
        raise DatasetError(
            "Insufficient independent groups containing both classes "
            "for train, validation and test partitions"
        )

    partitions = [[], [], []]
    counts = [[0, 0], [0, 0], [0, 0]]

    totals = [
        sum(group[1][label] for group in groups)
        for label in range(2)
    ]

    def add(partition, group):
        members, label_counts, _ = group

        partitions[partition].extend(members)

        for label in range(2):
            counts[partition][label] += label_counts[label]

    # Reserve both classes in every partition before balancing sizes.
    order = sorted(range(3), key=lambda index: fractions[index])

    for partition in order:
        if mixed:
            add(partition, mixed.pop(0))
        else:
            add(partition, trusted_only.pop(0))
            add(partition, suspicious_only.pop(0))

    remaining = mixed + trusted_only + suspicious_only

    remaining.sort(
        key=lambda group: (-len(group[0]), group[2])
    )

    def allocation_cost(partition, group):
        cost = 0.0

        for label in range(2):
            target = fractions[partition] * totals[label]

            before = (
                counts[partition][label] - target
            ) / totals[label]

            after = (
                counts[partition][label]
                + group[1][label]
                - target
            ) / totals[label]

            cost += after ** 2 - before ** 2

        return cost

    for group in remaining:
        partition = min(
            range(3),
            key=lambda index: allocation_cost(index, group),
        )
        add(partition, group)

    return DatasetSplit(
        train=partitions[0],
        validation=partitions[1],
        test=partitions[2],
    )


# ---------------------------------------------------------------------------
# Synthetic functional fixture (NOT a research dataset)
# ---------------------------------------------------------------------------


def generate_synthetic_records(
    *,
    seed: int = 7,
    n_devices: int = 4,
    packets_per_device: int = 60,
    suspicious_fraction: float = 0.25,
    start: datetime | None = None,
) -> list[BehavioralRecord]:
    """Generate clearly-labeled SYNTHETIC records for pipeline testing.

    Normal devices produce steady intervals, stable RSSI/SNR and normal
    battery. Suspicious scenarios introduce interval anomalies, RSSI
    swings, retry bursts, restarts and sensor errors — simple,
    separable patterns sufficient to exercise train/evaluate mechanics.
    """
    rng = random.Random(seed)
    start = start or datetime(2026, 11, 1, tzinfo=UTC)
    records: list[BehavioralRecord] = []

    for d in range(n_devices):
        device_id = f"SYN-DEV-{d:02d}"
        suspicious = rng.random() < suspicious_fraction
        scenario_id = f"scenario-{device_id}-{'attack' if suspicious else 'normal'}"
        boot_id = f"boot-{device_id}-0"
        t = start
        battery = 4.0 + rng.random() * 0.3
        restarts = 0

        for i in range(packets_per_device):
            t += timedelta(seconds=295 + rng.uniform(-15, 15))
            if suspicious and rng.random() < 0.3:
                # Attack-like behavior: bursty/erratic reporting.
                interval_jitter = rng.uniform(5, 900)
                rssi = -95.0 + rng.uniform(-15, 5)
                retries = rng.choice([0, 0, 3, 8])
                if rng.random() < 0.1:
                    restarts += 1
                sensor_err = rng.random() < 0.3
            else:
                interval_jitter = 0.0
                rssi = -70.0 + rng.uniform(-6, 6)
                retries = rng.choice([0, 0, 0, 1])
                sensor_err = rng.random() < 0.02

            interval = 300.0 + interval_jitter
            features = {
                "schema_version": FEATURE_SCHEMA_VERSION,
                "device_id": device_id,
                "observed_at": t.isoformat(),
                "operating_mode": "IDLE",
                "packet_interval_s": interval if i > 0 else None,
                "interval_deviation_s": (
                    interval - 300.0 if i > 0 else None
                ),
                "interval_dev_ratio": (
                    (interval - 300.0) / 300.0 if i > 0 else None
                ),
                "rolling_interval_mean_s": 300.0 if i > 0 else None,
                "rolling_interval_std_s": 10.0 if i > 0 else None,
                "gap_ratio": 0.05 if i > 0 else None,
                "rssi_dbm": rssi,
                "rssi_rolling_mean_dbm": -70.0,
                "rssi_deviation_dbm": rssi + 70.0,
                "snr_db": 8.0 + rng.uniform(-2, 2),
                "snr_deviation_db": rng.uniform(-1, 1),
                "retry_count": float(retries),
                "packet_size_bytes": 180.0,
                "battery_voltage": battery,
                "battery_voltage_delta": -0.001 * i,
                "supply_current": 0.05,
                "restart_count_delta": 1.0 if (suspicious and rng.random() < 0.1) else 0.0,
                "sensor_read_error": 1.0 if sensor_err else 0.0,
                "expected_interval_seconds": 300.0,
            }
            battery = max(3.3, battery - 0.0005)
            records.append(
                BehavioralRecord(
                    features=features,
                    label=SUSPICIOUS_LABEL if suspicious else TRUSTED_LABEL,
                    device_id=device_id,
                    scenario_id=scenario_id,
                    boot_id=boot_id,
                    observed_at=t,
                    source_origin="SYNTHETIC",
                    packet_id=f"{device_id}-{i:04d}",
                )
            )
    return records
