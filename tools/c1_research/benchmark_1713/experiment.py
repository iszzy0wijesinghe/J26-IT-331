"""Development-only binary experimental corruption benchmark."""

import argparse
import csv
import hashlib
import json
import random
import statistics as st
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from tools.c1_research.real_fault_lab.fault_lab import FAMILIES, SOURCE_HASH, corrupt, digest

SENSORS = tuple(f"{i}_5TE_20cm_Moisture" for i in (1, 3, 4, 5, 6))
START = datetime.fromisoformat("2021-01-01T00:00:00+00:00")
END = datetime.fromisoformat("2021-07-01T00:00:00+00:00")
STEP = timedelta(minutes=30)
SEED = 1713


def read_source(path):
    if digest(path) != SOURCE_HASH:
        raise ValueError("source hash mismatch")
    rows = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            t = datetime.fromisoformat(r["datetime"])
            if not START <= t < END:
                continue
            if t != START + len(rows) * STEP or t.utcoffset() != timedelta(0):
                raise ValueError("invalid grid")
            v = [float(r[s]) * 100 if r[s].strip() else None for s in SENSORS]
            if any(x is not None and not 0 <= x <= 100 for x in v):
                raise ValueError("invalid reference")
            rows.append((t, v))
    if len(rows) != 8688:
        raise ValueError("unexpected population")
    return rows


def inject(values, seed, repeats=2):
    rng = random.Random(seed)
    result = [r[:] for r in values]
    truth = {}
    occupied = set()
    episodes = []
    for s in range(len(SENSORS)):
        for family in FAMILIES:
            for severity in (1, 2, 3):
                for _rep in range(repeats):
                    n = 1 if family == "spike" else (4, 8, 12)[severity - 1]
                    amp = (0.1, 1.0, 5.0)[severity - 1]
                    direction = rng.choice((-1, 1))
                    candidates = list(range(12, len(values) - n - 12, 36))
                    rng.shuffle(candidates)
                    for i in candidates:
                        guard = set(range(i - 12, i + n + 12))
                        if any((s, j) in occupied for j in guard):
                            continue
                        old = [values[j][s] for j in range(i, i + n)]
                        if any(x is None for x in old):
                            continue
                        if family == "stuck" and max(abs(x - old[0]) for x in old) < 0.02:
                            continue
                        try:
                            new = corrupt(
                                old,
                                family,
                                seed + rng.randrange(10000000),
                                direction,
                                amp,
                                amp / 5,
                                amp,
                            )
                        except ValueError:
                            continue
                        if old == new:
                            continue
                        break
                    else:
                        raise ValueError(f"no window: {s} {family} {severity}")
                    eid = f"{seed}-{len(episodes)}"
                    occupied.update((s, j) for j in guard)
                    episodes.append(
                        dict(
                            episode=eid,
                            sensor=SENSORS[s],
                            family=family,
                            severity=severity,
                            start=i,
                            length=n,
                            changed=sum(a != b for a, b in zip(old, new, strict=True)),
                        )
                    )
                    for j, a, b in zip(range(i, i + n), old, new, strict=True):
                        result[j][s] = b
                        truth[j, s] = (eid, family, severity, a, b, a != b)
    return result, truth, episodes


def features(values, i, s):
    def stats(k):
        h = [r[k] for r in values[max(0, i - 12) : i] if r[k] is not None]
        x = values[i][k]
        if len(h) < 5:
            return x, None, None, None, None, None
        m = st.mean(h)
        med = st.median(h)
        return (
            x,
            m,
            st.pstdev(h),
            med,
            st.median(abs(a - med) for a in h),
            None if x is None else x - m,
        )

    x, m, sd, med, mad, d = stats(s)
    prev = next(
        ((j, values[j][s]) for j in range(i - 1, max(-1, i - 13), -1) if values[j][s] is not None),
        None,
    )
    delta = None if x is None or prev is None else (x - prev[1]) / ((i - prev[0]) * 30)
    peers = [stats(k)[5] for k in range(len(SENSORS)) if k != s]
    peers = [v for v in peers if v is not None]
    c = st.median(peers) if len(peers) >= 2 else None
    return [
        x,
        delta,
        m,
        sd,
        d,
        med,
        mad,
        None if x is None or med is None else x - med,
        len(peers),
        c,
        None if c is None else st.median(abs(v - c) for v in peers),
        None if c is None or d is None else d - c,
    ]


def run(source, out):
    import numpy as np
    import sklearn
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.metrics import classification_report, confusion_matrix

    rows = read_source(source)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    sets = {}
    reports = {}
    all_episodes = []
    # Global chronological partitions; no history crosses a boundary.
    for name, a, b, seed in [("train", 0, 4344, SEED), ("validation", 4344, 8688, SEED + 1)]:
        times = [t for t, v in rows[a:b]]
        original = [v for t, v in rows[a:b]]
        obs, truth, episodes = inject(original, seed, repeats=1)
        all_episodes.extend(
            dict(e, partition=name, start_time=times[e["start"]].isoformat()) for e in episodes
        )
        X = []
        y = []
        ids = []
        groups = []
        with (
            (out / f"{name}_observations.csv").open("x", newline="") as fo,
            (out / f"{name}_truth.csv").open("x", newline="") as ft,
            (out / f"{name}_features.csv").open("x", newline="") as ff,
        ):
            wo, wt, wf = map(csv.writer, (fo, ft, ff))
            wo.writerow(["record_id", "sensor", "time", "value"])
            wt.writerow(
                [
                    "record_id",
                    "episode",
                    "family",
                    "severity",
                    "original",
                    "experimental",
                    "changed",
                ]
            )
            wf.writerow(["record_id", *FEATURE_NAMES])
            for i, t in enumerate(times):
                for s, sensor in enumerate(SENSORS):
                    rid = hashlib.sha256(
                        f"{SOURCE_HASH}|{sensor}|{t.isoformat()}".encode()
                    ).hexdigest()
                    wo.writerow([rid, sensor, t.isoformat(), obs[i][s]])
                    f = features(obs, i, s)
                    wf.writerow([rid, *f])
                    z = truth.get((i, s))
                    if z:
                        wt.writerow([rid, *z])
                    # Exclude unchanged targeted rows and naturally missing background.
                    if i < 12 or (z and not z[-1]) or (not z and obs[i][s] is None):
                        continue
                    X.append(f)
                    y.append(int(z is not None))
                    ids.append(rid)
                    groups.append(z[0] if z else None)
        sets[name] = (np.array(X, dtype=float), np.array(y), groups)
        reports[name] = {
            "rows": len(y),
            "labels": dict(Counter(y)),
            "episodes": len(episodes),
            "changed": sum(e["changed"] for e in episodes),
        }
    metrics = {}
    for name, cols in {
        "value": [0],
        "temporal": [0, 1, 2, 3, 4],
        "robust": [0, 1, 5, 6, 7],
        "combined": list(range(8)),
        "context": list(range(12)),
    }.items():
        x, y, _ = sets["train"]
        v, z, g = sets["validation"]
        model = HistGradientBoostingClassifier(
            max_iter=80, max_leaf_nodes=15, random_state=SEED, early_stopping=False
        )
        model.fit(x[:, cols], y)
        pred = model.predict(v[:, cols])
        detected = {e for e, p in zip(g, pred, strict=True) if e and p}
        total = {e for e in g if e}
        metrics[name] = {
            "confusion": confusion_matrix(z, pred, labels=[0, 1]).tolist(),
            "classification": classification_report(
                z, pred, labels=[0, 1], output_dict=True, zero_division=0
            ),
            "episode_detected": len(detected),
            "episode_total": len(total),
        }
    if digest(source) != SOURCE_HASH:
        raise ValueError("source changed")
    report = {
        "scope": "EXPLORATORY_BINARY_INJECTED_CHANGE_VS_UNVERIFIED_BACKGROUND",
        "source_sha256": SOURCE_HASH,
        "seed": SEED,
        "sklearn": sklearn.__version__,
        "numpy": np.__version__,
        "partitions": reports,
        "metrics": metrics,
        "episodes": all_episodes,
        "files": {p.name: digest(p) for p in out.iterdir()},
    }
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


FEATURE_NAMES = [
    "value",
    "delta",
    "mean",
    "std",
    "residual",
    "median",
    "mad",
    "robust_residual",
    "peer_count",
    "consensus",
    "peer_mad",
    "target_minus_consensus",
]
if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--source", required=True)
    p.add_argument("--output", required=True)
    p.add_argument("--accept-provisional-units", action="store_true")
    a = p.parse_args()
    if not a.accept_provisional_units:
        p.error("explicit acknowledgement required")
    r = run(a.source, a.output)
    print(json.dumps({k: v for k, v in r.items() if k != "episodes"}, indent=2))
