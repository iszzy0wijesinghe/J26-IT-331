"""Development-only causal replay of the accepted Hollin Hill R1 pilot."""

import argparse
import csv
import hashlib
import json
import math
import statistics as st
from datetime import datetime, timedelta
from pathlib import Path

PIN = "0e830a2726e5691bf58a14ebe36178eda604c22c30f4966f9f8675ca2b5c331f"
SOURCE = "45c88dca4ff2c346b723ab3e895474edff2c4b70b8a18cabf90d544b8bef3d58"
SENSOR = "5_5TE_20cm_Moisture"
START = datetime.fromisoformat("2021-01-01T00:00:00+00:00")
END = datetime.fromisoformat("2021-07-01T00:00:00+00:00")
STEP = 1800
WINDOW = 21600
HEADER = ["record_id", "sensor_id", "observed_at", "value_provisional_pct"]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_rows(path):
    rows = []
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != HEADER:
            raise ValueError("Unexpected observation schema; truth prohibited")
        for r in reader:
            raw = r["observed_at"]
            t = datetime.fromisoformat(raw)
            if t.utcoffset() != timedelta(0) or not START <= t < END:
                raise ValueError("Outside approved UTC development window")
            if (t - START).total_seconds() % STEP:
                raise ValueError("Off native grid")
            if rows and t <= rows[-1][1]:
                raise ValueError("Duplicate or unordered timestamp")
            rid = hashlib.sha256(f"{SOURCE}|{SENSOR}|{raw}".encode()).hexdigest()
            if r["sensor_id"] != SENSOR or r["record_id"] != rid or None in r:
                raise ValueError("Invalid identity or row")
            v = float(r[HEADER[3]]) if r[HEADER[3]].strip() else None
            if v is not None and not math.isfinite(v):
                raise ValueError("Nonfinite measurement")
            rows.append((r, t, v))
    if not rows:
        raise ValueError("Empty input")
    return rows


def reconstruct(rows):
    result = []
    history = []
    previous = None
    last = None
    run = 0
    for r, t, v in rows:
        history = [(s, x) for s, x in history if (t - s).total_seconds() <= WINDOW]
        vals = [x for _, x in history if x is not None]
        expected = min(12, int((t - START).total_seconds() // STEP))
        mean = st.mean(vals) if len(vals) >= 3 else None
        std = st.pstdev(vals) if len(vals) >= 3 else None
        median = st.median(vals) if len(vals) >= 3 else None
        mad = st.median(abs(x - median) for x in vals) if median is not None else None
        gap = last is not None and (t - last[0]).total_seconds() != STEP
        run = (run + 1 if last and not gap and last[1] == v else 1) if v is not None else 0
        elapsed = (t - previous[0]).total_seconds() if previous else None
        prev = previous[1] if previous else None
        result.append(
            dict(
                r,
                previous_usable_value=prev,
                elapsed_seconds=elapsed,
                delta_pp_per_min=(v - prev) / (elapsed / 60)
                if v is not None and prev is not None
                else None,
                baseline_mean=mean,
                baseline_std=std,
                baseline_median=median,
                baseline_mad=mad,
                value_minus_baseline=v - mean if v is not None and mean is not None else None,
                value_minus_median=v - median if v is not None and median is not None else None,
                equal_run_count=run,
                persistence_seconds=max(0, run - 1) * STEP,
                history_rows=len(history),
                history_valid=len(vals),
                history_expected_slots=expected,
                history_absent_slots=expected - len(history),
                history_missing_values=len(history) - len(vals),
                history_coverage=len(vals) / expected if expected else None,
                gap_since_previous_row=gap,
                target_missing=v is None,
                history_sufficient=v is not None and previous is not None and len(vals) >= 5,
            )
        )
        history.append((t, v))
        if v is not None:
            previous = (t, v)
        last = (t, v)
    return result


def distribution(values):
    vals = sorted(float(v) for v in values if v is not None and v != "")

    def q(p):
        i = (len(vals) - 1) * p
        lo = int(i)
        return vals[lo] + (vals[min(lo + 1, len(vals) - 1)] - vals[lo]) * (i - lo)

    return dict(
        count=len(vals),
        missing=len(values) - len(vals),
        quantiles={str(p): q(p) for p in (0, 0.01, 0.25, 0.5, 0.75, 0.99, 1)} if vals else {},
    )


def run(path, output):
    if digest(path) != PIN:
        raise ValueError("Accepted observation SHA256 mismatch")
    rows = read_rows(path)
    if (
        len(rows) != 8688
        or sum(v is None for _, _, v in rows) != 4
        or any((b[1] - a[1]).total_seconds() != STEP for a, b in zip(rows, rows[1:], strict=False))
    ):
        raise ValueError("Unexpected pilot shape")
    features = reconstruct(rows)
    if digest(path) != PIN:
        raise ValueError("Input changed")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    dest = output / "features.csv"
    with dest.open("x", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(features[0]))
        writer.writeheader()
        writer.writerows(features)
    report = dict(
        rows=len(features),
        missing_targets=sum(r["target_missing"] for r in features),
        history_sufficient_rows=sum(r["history_sufficient"] for r in features),
        gap_rows=sum(r["gap_since_previous_row"] for r in features),
        absent_slot_rows=sum(r["history_absent_slots"] > 0 for r in features),
        step_seconds=STEP,
        interval_seconds=STEP,
        window_seconds=WINDOW,
        truth_read=False,
        experimental_input_sha256=PIN,
        features_sha256=digest(dest),
        source_sha256=SOURCE,
        sensor=SENSOR,
        unit_status="PROVISIONAL_FRACTION_ASSUMPTION_NOT_CERTIFIED_VWC",
        classification="EXPERIMENTAL_REFERENCE_CORRUPTION_NOT_PHYSICAL_FAULT_TRUTH",
        availability="ASSUMED_IN_ORDER_EVENT_TIME_REPLAY",
        distributions={
            k: distribution([r[k] for r in features])
            for k in features[0]
            if k not in HEADER[:3] and not isinstance(features[0][k], bool)
        },
    )
    (output / "feature_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--observations", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.observations, args.output), indent=2))
