"""Profile external historical CSV files for GeoNex C3."""

import argparse
import csv
import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

PROFILER_VERSION = "1.0.0"

DEFAULT_MISSING_TOKENS = frozenset(
    {
        "",
        "na",
        "nan",
        "null",
        "none",
        "n/a",
    }
)


@dataclass(slots=True)
class ColumnProfile:
    """Streaming descriptive statistics for one CSV column."""

    name: str

    total_count: int = 0
    missing_count: int = 0
    numeric_count: int = 0
    text_count: int = 0
    non_finite_count: int = 0

    minimum: float | None = None
    maximum: float | None = None

    mean: float = 0.0
    m2: float = 0.0

    examples: list[str] = field(default_factory=list)

    def update(self, raw_value: str) -> None:

        self.total_count += 1

        value = raw_value.strip()

        if value.casefold() in DEFAULT_MISSING_TOKENS:
            self.missing_count += 1
            return

        if len(self.examples) < 5 and value not in self.examples:
            self.examples.append(value[:200])

        try:
            number = float(value)

        except ValueError:
            self.text_count += 1
            return

        if not math.isfinite(number):
            self.non_finite_count += 1
            return

        self.numeric_count += 1

        self.minimum = number if self.minimum is None else min(self.minimum, number)

        self.maximum = number if self.maximum is None else max(self.maximum, number)

        # Welford's online numerical statistics.

        delta = number - self.mean

        self.mean += delta / self.numeric_count

        delta2 = number - self.mean

        self.m2 += delta * delta2

    def summary(self) -> dict:

        valid_count = self.total_count - self.missing_count

        standard_deviation = (
            math.sqrt(
                max(
                    0.0,
                    self.m2 / self.numeric_count,
                )
            )
            if self.numeric_count
            else None
        )

        return {
            "column": self.name,
            "total_count": self.total_count,
            "missing_count": self.missing_count,
            "missing_fraction": (
                self.missing_count / self.total_count if self.total_count else None
            ),
            "non_missing_count": valid_count,
            "numeric_count": self.numeric_count,
            "text_count": self.text_count,
            "non_finite_count": self.non_finite_count,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "mean": (self.mean if self.numeric_count and math.isfinite(self.mean) else None),
            "standard_deviation": (
                standard_deviation
                if standard_deviation is not None and math.isfinite(standard_deviation)
                else None
            ),
            "example_values": self.examples,
        }


def file_sha256(path: Path) -> str:
    """Calculate file identity without loading it into memory."""

    digest = hashlib.sha256()

    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)

    return digest.hexdigest()


def profile_csv(
    path: str | Path,
    *,
    encoding: str = "utf-8-sig",
    delimiter: str = ",",
    maximum_rows: int | None = None,
) -> dict:
    """Inspect CSV structure and measurement distributions."""

    path = Path(path)

    if not path.is_file():
        raise FileNotFoundError(path)

    if len(delimiter) != 1:
        raise ValueError("Delimiter must be one character")

    if maximum_rows is not None and maximum_rows <= 0:
        raise ValueError("Maximum rows must be positive")

    source_hash = file_sha256(path)

    profiles = {}

    rows_read = 0
    valid_rows = 0
    malformed_rows = 0

    malformed_examples = []

    truncated = False

    first_record = None
    last_record = None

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

        columns = reader.fieldnames

        if not columns:
            raise ValueError("CSV header is missing")

        duplicates = [name for name, count in Counter(columns).items() if count > 1]

        if duplicates:
            raise ValueError(f"Duplicate CSV columns: {duplicates}")

        profiles = {name: ColumnProfile(name) for name in columns}

        for record_number, row in enumerate(
            reader,
            start=2,
        ):
            if maximum_rows is not None and rows_read >= maximum_rows:
                truncated = True
                break

            rows_read += 1

            if None in row or any(value is None for value in row.values()):
                malformed_rows += 1

                if len(malformed_examples) < 10:
                    malformed_examples.append(record_number)

                continue

            valid_rows += 1

            if first_record is None:
                first_record = dict(row)

            last_record = dict(row)

            for name, profile in profiles.items():
                profile.update(row[name])

    if file_sha256(path) != source_hash:
        raise ValueError("Source file changed during profiling")

    return {
        "profiler_version": PROFILER_VERSION,
        "filename": path.name,
        "file_size_bytes": path.stat().st_size,
        "source_file_sha256": source_hash,
        "encoding": encoding,
        "delimiter": delimiter,
        "rows_read": rows_read,
        "valid_rows": valid_rows,
        "malformed_rows": malformed_rows,
        "malformed_record_examples": (malformed_examples),
        "truncated": truncated,
        "column_count": len(profiles),
        "columns": [profile.summary() for profile in profiles.values()],
        "first_record": first_record,
        "last_record": last_record,
        "timestamp_semantics_verified": False,
        "measurement_units_verified": False,
        "production_approval": False,
    }


def main() -> None:

    parser = argparse.ArgumentParser(description=("GeoNex C3 external historical dataset profiler"))

    parser.add_argument(
        "--csv",
        required=True,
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
        "--maximum-rows",
        type=int,
        default=None,
    )

    parser.add_argument(
        "--output",
        default=None,
    )

    args = parser.parse_args()

    result = profile_csv(
        args.csv,
        encoding=args.encoding,
        delimiter=args.delimiter,
        maximum_rows=args.maximum_rows,
    )

    output = json.dumps(
        result,
        indent=4,
        ensure_ascii=False,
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

        print("Profile saved:", path)

    print(output)


if __name__ == "__main__":
    main()
