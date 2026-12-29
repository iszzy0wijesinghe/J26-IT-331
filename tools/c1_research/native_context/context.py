"""Exploratory cross-sensor context, not certified spatial topology."""

import argparse
import csv
import hashlib
import json
import math
import statistics as st
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

SOURCE = "45c88dca4ff2c346b723ab3e895474edff2c4b70b8a18cabf90d544b8bef3d58"
FEATURE = "0adab446bf182d9218a59af1de8abc5fefaae94795e63288e17388be968ac617"
TARGET = "5_5TE_20cm_Moisture"
PEERS = tuple(f"{i}_5TE_20cm_Moisture" for i in (1, 3, 4, 6))
START = datetime.fromisoformat("2021-01-01T00:00:00+00:00")
END = datetime.fromisoformat("2021-07-01T00:00:00+00:00")
STEP = timedelta(minutes=30)


def digest(p):
    with open(p, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def stamp(s):
    t = datetime.fromisoformat(s)
    if t.utcoffset() != timedelta(0) or (t - START) % STEP:
        raise ValueError("invalid UTC grid")
    return t


def number(s, reference=False):
    if not s.strip():
        return None
    v = float(s)
    if not math.isfinite(v) or (reference and not 0 <= v <= 1):
        raise ValueError("invalid numeric value")
    return v * 100 if reference else v


def read_peers(path):
    data = {}
    last = None
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if not set(("datetime", *PEERS)) <= set(reader.fieldnames or []):
            raise ValueError("missing peer columns")
        for r in reader:
            t = stamp(r["datetime"])
            if last is not None and t <= last:
                raise ValueError("unordered reference")
            last = t
            if START <= t < END:
                data[t] = {p: number(r[p], True) for p in PEERS}
    return data


def context(t, target, data):
    changes = []
    result = {}
    for p in PEERS:
        current = data.get(t, {}).get(p)
        hist = [data.get(t - i * STEP, {}).get(p) for i in range(1, 13)]
        valid = [v for v in hist if v is not None]
        change = current - st.mean(valid) if current is not None and len(valid) >= 5 else None
        result[p + "_status"] = (
            "ABSENT_ROW"
            if t not in data
            else "MISSING_VALUE"
            if current is None
            else "INSUFFICIENT_HISTORY"
            if change is None
            else "USABLE"
        )
        result[p + "_history_valid"] = len(valid)
        result[p + "_change"] = change
        if change is not None:
            changes.append(change)
    n = len(changes)
    med = st.median(changes) if n >= 2 else None
    result.update(
        peer_count=n,
        context_status="INSUFFICIENT" if n < 2 else "COMPLETE" if n == 4 else "PARTIAL",
        peer_consensus=med,
        peer_mad=st.median(abs(x - med) for x in changes) if med is not None else None,
        peer_std=st.pstdev(changes) if n >= 2 else None,
        target_minus_consensus=target - med if target is not None and med is not None else None,
        peer_rise_fraction=sum(x >= 1.5 for x in changes) / n if n >= 2 else None,
    )
    return result


def run(source, features, output):
    if digest(source) != SOURCE or digest(features) != FEATURE:
        raise ValueError("input hash mismatch")
    data = read_peers(source)
    rows = []
    last = None
    with open(features, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            t = stamp(r["observed_at"])
            rid = hashlib.sha256(f"{SOURCE}|{TARGET}|{r['observed_at']}".encode()).hexdigest()
            if (
                not START <= t < END
                or r["sensor_id"] != TARGET
                or r["record_id"] != rid
                or (last is not None and t - last != STEP)
            ):
                raise ValueError("invalid target identity/grid")
            last = t
            target = (
                number(r["value_minus_baseline"]) if r["history_sufficient"] == "True" else None
            )
            rows.append(
                dict(
                    record_id=rid,
                    sensor_id=TARGET,
                    observed_at=r["observed_at"],
                    **context(t, target, data),
                )
            )
    if len(rows) != 8688 or digest(source) != SOURCE or digest(features) != FEATURE:
        raise ValueError("unexpected population or changed input")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    dest = output / "context.csv"
    with dest.open("x", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    report = dict(
        rows=len(rows),
        source_sha256=SOURCE,
        features_sha256=FEATURE,
        context_sha256=digest(dest),
        classification="EXPLORATORY_CROSS_SENSOR_NOT_VERIFIED_TOPOLOGY",
        availability="ASSUMED_SIMULTANEOUS_EVENT_TIME",
        unit_status="PROVISIONAL",
        truth_read=False,
        original_target_used=False,
        context_counts=dict(Counter(r["context_status"] for r in rows)),
        peer_counts=dict(Counter(r["peer_count"] for r in rows)),
        peer_status={p: dict(Counter(r[p + "_status"] for r in rows)) for p in PEERS},
        peer_profiles={
            p: dict(
                count=len(v),
                missing=len(data) - len(v),
                minimum=min(v, default=None),
                maximum=max(v, default=None),
                median=st.median(v) if v else None,
            )
            for p in PEERS
            for v in [[r[p] for r in data.values() if r[p] is not None]]
        },
    )
    (output / "context_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--source", required=True)
    p.add_argument("--features", required=True)
    p.add_argument("--output", required=True)
    a = p.parse_args()
    print(json.dumps(run(a.source, a.features, a.output), indent=2))
