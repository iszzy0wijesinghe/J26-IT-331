"""Exploratory Hollin Hill corruption pilot; no production dependencies."""

import argparse
import csv
import hashlib
import json
import math
import random
import statistics
from datetime import datetime, timedelta
from pathlib import Path

SOURCE_HASH = "45c88dca4ff2c346b723ab3e895474edff2c4b70b8a18cabf90d544b8bef3d58"
START = "2021-01-01T00:00:00+00:00"
END = "2021-07-01T00:00:00+00:00"
SENSOR = "5_5TE_20cm_Moisture"
FAMILIES = ("spike", "bias", "drift", "stuck", "noise", "quantization", "dropout", "out_of_range")
INTERVAL = 1800


def digest(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read_series(source, expected=SOURCE_HASH, sensor=SENSOR):
    if digest(source) != expected:
        raise ValueError("source hash mismatch")
    lo, hi = map(datetime.fromisoformat, (START, END))
    rows = []
    last = None
    with open(source, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            raw = row["datetime"]
            t = datetime.fromisoformat(raw)
            if t.utcoffset() != timedelta(0):
                raise ValueError("expected explicit UTC offset")
            if last is not None and t <= last:
                raise ValueError("unordered timestamp")
            last = t
            if not lo <= t < hi:
                continue
            s = row[sensor].strip()
            v = float(s) if s else None
            if v is not None and (not math.isfinite(v) or not 0 <= v <= 1):
                raise ValueError("invalid reference fraction")
            rid = hashlib.sha256(f"{expected}|{sensor}|{raw}".encode()).hexdigest()
            rows.append((rid, raw, t, v))
    if not rows:
        raise ValueError("empty development window")
    if digest(source) != expected:
        raise ValueError("source changed")
    return rows


def inspect(rows):
    vals = [r[3] for r in rows if r[3] is not None]
    diffs = []
    flat = 0
    longest = 0
    run = 0
    gaps = 0
    for a, b in zip(rows, rows[1:], strict=False):
        contiguous = (b[2] - a[2]).total_seconds() == INTERVAL
        gaps += not contiguous
        if contiguous and a[3] is not None and b[3] is not None:
            d = abs(b[3] - a[3])
            diffs.append(d)
            run = run + 1 if d == 0 else 0
            flat += d == 0
            longest = max(longest, run + 1)
        else:
            run = 0
    return dict(
        rows=len(rows),
        missing=len(rows) - len(vals),
        min=min(vals) if vals else None,
        max=max(vals) if vals else None,
        median=statistics.median(vals) if vals else None,
        median_absolute_step=statistics.median(diffs) if diffs else None,
        maximum_absolute_step=max(diffs, default=None),
        equal_adjacent_pairs=flat,
        longest_exact_flat_run=longest,
        non_native_intervals=gaps,
        valid_adjacent_pairs=len(diffs),
    )


def corrupt(values, family, seed=1710, direction=1, amplitude=5.0, noise_sd=1.0, quant_step=1.0):
    # All numeric inputs here use provisional percentage-point scale.
    if (
        family not in FAMILIES
        or direction not in (-1, 1)
        or not values
        or any(not math.isfinite(v) or not 0 <= v <= 100 for v in values)
    ):
        raise ValueError("invalid reference/config")
    if any(not math.isfinite(x) or x <= 0 for x in (amplitude, noise_sd, quant_step)):
        raise ValueError("invalid magnitude")
    if family == "drift" and len(values) < 2:
        raise ValueError("drift needs two samples")
    rng = random.Random(seed)
    out = []
    for i, v in enumerate(values):
        if family == "spike":
            x = v + direction * amplitude if i == 0 else v
        elif family == "bias":
            x = v + direction * amplitude
        elif family == "drift":
            x = v + direction * amplitude * i / (len(values) - 1)
        elif family == "stuck":
            x = values[0]
        elif family == "noise":
            x = v + rng.gauss(0, noise_sd)
        elif family == "quantization":
            x = round(v / quant_step) * quant_step
        elif family == "dropout":
            x = None
        else:
            x = 100 + amplitude if direction == 1 else -amplitude
        if x is not None and (
            not math.isfinite(x) or (family != "out_of_range" and not 0 <= x <= 100)
        ):
            raise ValueError("accidental out-of-range")
        out.append(x)
    return out


def write_csv(path, header, rows):
    with path.open("x", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def run(source, output, expected=SOURCE_HASH, seed=1710):
    rows = read_series(source, expected)
    output = Path(output)
    rng = random.Random(seed)
    used = set()
    truth = []
    changes = {}
    episodes = []
    for k, family in enumerate(FAMILIES):
        length = 1 if family == "spike" else 4
        direction = -1 if family in ("bias", "out_of_range") else 1
        candidates = list(range(len(rows) - length + 1))
        rng.shuffle(candidates)
        for i in candidates:
            ids = list(range(i, i + length))
            block = rows[i : i + length]
            if any(j in used for j in ids) or any(r[3] is None for r in block):
                continue
            if any(
                (b[2] - a[2]).total_seconds() != INTERVAL
                for a, b in zip(block, block[1:], strict=False)
            ):
                continue
            vals = [r[3] * 100 for r in block]
            if family == "stuck" and max(abs(v - vals[0]) for v in vals) < 0.08:
                continue
            try:
                new = corrupt(vals, family, seed + k, direction)
            except ValueError:
                continue
            changed = sum(a != b for a, b in zip(vals, new, strict=False))
            if not changed:
                continue
            break
        else:
            raise ValueError("no suitable window: " + family)
        used.update(ids)
        eid = f"R1-{seed}-{k + 1}"
        episodes.append(
            dict(
                episode_id=eid,
                family=family,
                direction=direction
                if family in ("spike", "bias", "drift", "out_of_range")
                else None,
                start=block[0][1],
                last_sample=block[-1][1],
                window_rows=length,
                targeted_rows=length,
                changed_rows=changed,
                seed=seed + k,
            )
        )
        for j, old, newv in zip(ids, vals, new, strict=False):
            changes[j] = newv
            truth.append(
                [
                    rows[j][0],
                    SENSOR,
                    rows[j][1],
                    eid,
                    family,
                    rows[j][3],
                    old,
                    newv,
                    True,
                    old != newv,
                ]
            )
    if digest(source) != expected:
        raise ValueError("source changed")
    output.mkdir(parents=True, exist_ok=False)
    write_csv(
        output / "observations.csv",
        ["record_id", "sensor_id", "observed_at", "value_provisional_pct"],
        (
            (r[0], SENSOR, r[1], changes.get(i, None if r[3] is None else r[3] * 100))
            for i, r in enumerate(rows)
        ),
    )
    write_csv(
        output / "truth.csv",
        [
            "record_id",
            "sensor_id",
            "observed_at",
            "episode_id",
            "fault_type",
            "reference_source_value",
            "reference_provisional_pct",
            "experimental_provisional_pct",
            "targeted",
            "changed",
        ],
        truth,
    )
    report = dict(
        source_sha256=expected,
        source_doi="10.5281/zenodo.13118624",
        source_license="CC-BY-4.0",
        sensor=SENSOR,
        start=START,
        end_exclusive=END,
        interval_seconds=INTERVAL,
        seed=seed,
        unit_status="PROVISIONAL_FRACTION_ASSUMPTION_NOT_CERTIFIED_VWC",
        classification="EXPERIMENTAL_REFERENCE_CORRUPTION_NOT_PHYSICAL_FAULT_TRUTH",
        amplitude_pp=5,
        noise_sd_pp=1,
        quantization_step_pp=1,
        rows=len(rows),
        window_rows=len(truth),
        targeted_rows=len(truth),
        changed_rows=sum(r[-1] for r in truth),
        episodes=episodes,
        files={n: digest(output / n) for n in ("observations.csv", "truth.csv")},
    )
    (output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["inspect", "pilot"])
    p.add_argument("source", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--accept-provisional-units", action="store_true")
    a = p.parse_args()
    if a.mode == "inspect":
        result = dict(
            source_sha256=SOURCE_HASH,
            sensor=SENSOR,
            start=START,
            end_exclusive=END,
            statistics=inspect(read_series(a.source)),
        )
    else:
        if not a.accept_provisional_units or a.output is None:
            p.error(
                "pilot requires explicit provisional-unit acknowledgement and new output directory"
            )
        result = run(a.source, a.output)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
