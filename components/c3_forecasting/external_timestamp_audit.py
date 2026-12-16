"""Historical CSV timestamp auditing for GeoNex C3."""

import argparse
import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path

TIMESTAMP_AUDIT_VERSION = "1.0.0"


def audit_timestamps(
    path: str | Path,
    *,
    timestamp_column: str,
    expected_interval_seconds: int | None = None,
    encoding: str = "utf-8-sig",
    delimiter: str = ",",
) -> dict:
    """Audit original timestamps without modifying source data."""

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError(path)

    if expected_interval_seconds is not None and (
        type(expected_interval_seconds) is not int or expected_interval_seconds <= 0
    ):
        raise ValueError("Expected interval must be a positive integer")

    timestamps = []

    total_rows = 0
    invalid_timestamps = 0

    aware_count = 0
    naive_count = 0

    invalid_examples = []
    timezone_offsets = Counter()

    with path.open(
        "r",
        encoding=encoding,
        newline="",
    ) as file:
        reader = csv.DictReader(
            file,
            delimiter=delimiter,
            strict=True,
        )

        if not reader.fieldnames or timestamp_column not in reader.fieldnames:
            raise ValueError(f"Timestamp column not found: {timestamp_column}")

        if len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise ValueError("Duplicate CSV headers")

        for row in reader:
            total_rows += 1

            raw = row.get(timestamp_column)

            try:
                if raw is None or not raw.strip():
                    raise ValueError("Missing timestamp")

                timestamp = datetime.fromisoformat(raw.strip())

            except ValueError:
                invalid_timestamps += 1

                if len(invalid_examples) < 10:
                    invalid_examples.append(
                        {
                            "record_number": total_rows + 1,
                            "value": raw,
                        }
                    )

                continue

            offset = timestamp.utcoffset()

            if offset is None:
                naive_count += 1

            else:
                aware_count += 1

                timezone_offsets[str(offset.total_seconds())] += 1

            timestamps.append(timestamp)

    if aware_count and naive_count:
        raise ValueError(
            "Mixed timezone-aware and naive timestamps. Resolve timezone semantics before analysis."
        )

    out_of_order = sum(
        current < previous
        for previous, current in zip(
            timestamps,
            timestamps[1:],
            strict=False,
        )
    )

    unique = sorted(set(timestamps))

    duplicates = len(timestamps) - len(unique)

    intervals = Counter()

    for previous, current in zip(
        unique,
        unique[1:],
        strict=False,
    ):
        interval = (current - previous).total_seconds()

        intervals[interval] += 1

    dominant_interval = None

    if intervals:
        dominant_interval = min(
            intervals,
            key=lambda interval: (
                -intervals[interval],
                interval,
            ),
        )

    expected = (
        expected_interval_seconds if expected_interval_seconds is not None else dominant_interval
    )

    gaps = []

    implied_missing_slots = 0

    irregular_intervals = 0

    off_grid_gap_count = 0

    if expected is not None:
        for previous, current in zip(
            unique,
            unique[1:],
            strict=False,
        ):
            interval = (current - previous).total_seconds()

            if interval != expected:
                irregular_intervals += 1

            if interval > expected:
                missing_slots = None

                if interval % expected == 0:
                    missing_slots = int(interval / expected) - 1

                    implied_missing_slots += missing_slots

                else:
                    off_grid_gap_count += 1

                gaps.append(
                    {
                        "previous_at": previous.isoformat(),
                        "next_at": current.isoformat(),
                        "gap_seconds": interval,
                        "implied_missing_slots": missing_slots,
                    }
                )

    gaps.sort(
        key=lambda gap: gap["gap_seconds"],
        reverse=True,
    )

    span_seconds = (unique[-1] - unique[0]).total_seconds() if len(unique) >= 2 else 0.0

    return {
        "audit_version": TIMESTAMP_AUDIT_VERSION,
        "filename": path.name,
        "timestamp_column": timestamp_column,
        "total_rows": total_rows,
        "valid_timestamps": len(timestamps),
        "invalid_timestamps": invalid_timestamps,
        "invalid_examples": invalid_examples,
        "unique_timestamps": len(unique),
        "duplicate_timestamps": duplicates,
        "out_of_order_transitions": out_of_order,
        "timezone_aware_count": aware_count,
        "timezone_naive_count": naive_count,
        "timezone_offsets_seconds": dict(timezone_offsets),
        "earliest_timestamp": (unique[0].isoformat() if unique else None),
        "latest_timestamp": (unique[-1].isoformat() if unique else None),
        "span_seconds": span_seconds,
        "span_days": (span_seconds / 86400),
        "dominant_interval_seconds": (dominant_interval),
        "expected_interval_seconds": expected,
        "interval_reference": (
            "USER_SPECIFIED"
            if expected_interval_seconds is not None
            else "INFERRED_DOMINANT_INTERVAL"
        ),
        "top_intervals": [
            {
                "interval_seconds": interval,
                "count": count,
            }
            for interval, count in intervals.most_common(10)
        ],
        "irregular_interval_count": (irregular_intervals),
        "gap_count": len(gaps),
        "implied_missing_slots": (implied_missing_slots),
        "off_grid_gap_count": off_grid_gap_count,
        "largest_gaps": gaps[:10],
        "timestamp_semantics_verified": False,
        "production_approval": False,
    }


def main() -> None:

    parser = argparse.ArgumentParser(description="GeoNex historical timestamp audit")

    parser.add_argument(
        "--csv",
        required=True,
    )

    parser.add_argument(
        "--timestamp-column",
        required=True,
    )

    parser.add_argument(
        "--expected-interval",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--encoding",
        default="utf-8-sig",
    )

    parser.add_argument(
        "--delimiter",
        default=",",
    )

    parser.add_argument(
        "--output",
        default=None,
    )

    args = parser.parse_args()

    result = audit_timestamps(
        args.csv,
        timestamp_column=args.timestamp_column,
        expected_interval_seconds=args.expected_interval,
        encoding=args.encoding,
        delimiter=args.delimiter,
    )

    output = json.dumps(
        result,
        indent=4,
        allow_nan=False,
    )

    if args.output is not None:
        path = Path(args.output)

        path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        path.write_text(
            output + "\n",
            encoding="utf-8",
        )

        print("Timestamp audit saved:", path)

    print(output)


if __name__ == "__main__":
    main()
