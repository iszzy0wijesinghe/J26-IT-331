"""Development-only matched ablation; no operational model or truth claims."""

import argparse
import hashlib
import json
import random
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    precision_recall_fscore_support,
)

SOURCE = "45c88dca4ff2c346b723ab3e895474edff2c4b70b8a18cabf90d544b8bef3d58"
SENSORS = [f"{i}_5TE_20cm_Moisture" for i in (1, 3, 4, 5, 6)]
FAMILIES = ("spike", "bias", "drift", "stuck", "noise", "quantization")


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def inject(frame, seed):
    rng = random.Random(seed)
    x = frame.copy()
    truth = []
    used = set()
    active = set()
    for s in frame.columns:
        for family in FAMILIES:
            for amp in (0.1, 0.5, 2.0):
                n = 1 if family == "spike" else rng.choice((4, 8, 16))
                candidates = list(range(48, len(frame) - n))
                rng.shuffle(candidates)
                for i in candidates:
                    guard = set(range(i - 48, i + n + 48))
                    a = frame[s].iloc[i : i + n].to_numpy()
                    if (
                        any((s, j) in used for j in guard)
                        or active.intersection(range(i, i + n))
                        or not np.isfinite(a).all()
                    ):
                        continue
                    sign = rng.choice((-1, 1))
                    if family in ("spike", "bias"):
                        b = a + sign * amp
                    elif family == "drift":
                        b = a + sign * np.linspace(0, amp, n)
                    elif family == "stuck":
                        b = np.full(n, a[0])
                    elif family == "noise":
                        b = a + np.array([rng.gauss(0, amp) for _ in a])
                    else:
                        b = np.round(a / amp) * amp
                    if np.any((b < 0) | (b > 100)) or np.array_equal(a, b):
                        continue
                    break
                else:
                    raise ValueError(f"No eligible window {s} {family}")
                used.update((s, j) for j in guard)
                active.update(range(i, i + n))
                x.loc[frame.index[i : i + n], s] = b
                eid = f"{seed}-{len(truth)}"
                for j in range(n):
                    truth.append(
                        dict(
                            time=frame.index[i + j],
                            sensor=s,
                            episode=eid,
                            family=family,
                            amplitude=amp,
                            changed=bool(a[j] != b[j]),
                            original=a[j],
                            corrupted=b[j],
                        )
                    )
    return x, pd.DataFrame(truth)


def features(x):
    result = []
    residuals = x - x.shift().rolling(12, min_periods=5).median()
    for s in x:
        v = x[s]
        h = v.shift()
        d = v.diff()
        f = pd.DataFrame({"value": v, "delta": d})
        for w in (12, 48):
            r = h.rolling(w, min_periods=5)
            med = r.median()
            mad = r.apply(lambda a: np.nanmedian(np.abs(a - np.nanmedian(a))), raw=True)
            f[f"resid{w}"] = v - med
            f[f"mad{w}"] = mad
            f[f"z{w}"] = (v - med) / mad.where(mad > 0)
            f[f"coverage{w}"] = r.count() / w
            f[f"trend{w}"] = h - h.shift(w - 1)
            f[f"variation{w}"] = d.shift().abs().rolling(w, min_periods=5).median()
        f["flat"] = d.eq(0).groupby(d.ne(0).cumsum()).cumsum()
        peers = residuals.drop(columns=s)
        count = peers.count(axis=1)
        consensus = peers.median(axis=1).where(count >= 2)
        f["peer_count"] = count
        f["peer_consensus"] = consensus
        f["peer_residual"] = residuals[s] - consensus
        f["peer_spread"] = peers.sub(consensus, axis=0).abs().median(axis=1)
        f["peer_persistence"] = f["peer_residual"].shift().rolling(12, min_periods=5).median()
        f["sensor"] = s
        f["time"] = x.index
        result.append(f.reset_index(drop=True))
    return pd.concat(result, ignore_index=True).replace([np.inf, -np.inf], np.nan)


def population(frame, seed, target=None):
    x, t = inject(frame, seed)
    f = features(x)
    f = f.merge(
        t.drop(columns=["original", "corrupted"]),
        on=["time", "sensor"],
        how="left",
        validate="one_to_one",
    )
    f = f[
        f.value.notna() & (f.episode.isna() | f.changed.eq(True)) & (f.time >= frame.index[48])
    ].copy()
    f["label"] = f.changed.eq(True).astype(int)
    if target:
        f = f[f.sensor == target].copy()
    return f, x, t


def metrics(y, p, threshold):
    pred = p >= threshold
    cm = confusion_matrix(y, pred, labels=[0, 1])
    pr, re, f, _ = precision_recall_fscore_support(y, pred, labels=[0, 1], zero_division=0)
    return dict(
        matrix=cm.tolist(),
        precision=pr.tolist(),
        recall=re.tolist(),
        f1=f.tolist(),
        macro_f1=float(f.mean()),
        average_precision=float(average_precision_score(y, p)),
        brier=float(brier_score_loss(y, p)),
        threshold=float(threshold),
    )


def run(source, out):
    if digest(source) != SOURCE:
        raise ValueError("source hash mismatch")
    raw = pd.read_csv(source)
    raw["datetime"] = pd.to_datetime(raw.datetime, utc=True)
    raw = raw.set_index("datetime").loc["2021-01-01":"2021-06-30", SENSORS] * 100
    expected = pd.date_range("2021-01-01", "2021-07-01", freq="30min", inclusive="left", tz="UTC")
    if not raw.index.equals(expected) or ((raw < 0) | (raw > 100)).any().any():
        raise ValueError("invalid grid or values")
    out.mkdir(parents=True, exist_ok=False)
    report = []
    for seed in (17160, 17170, 17180):
        for transfer in (False, True):
            cols = SENSORS[:-1] if transfer else SENSORS
            parts = []
            for k, (start, end) in enumerate(
                (
                    ("2021-01-01", "2021-02-28"),
                    ("2021-03-01", "2021-04-30"),
                    ("2021-05-01", "2021-06-30"),
                )
            ):
                frame = raw.loc[start:end, cols if k < 2 else SENSORS]
                f, x, t = population(frame, seed + k, SENSORS[-1] if transfer and k == 2 else None)
                prefix = out / f"{seed}_{transfer}_{k}"
                x.to_csv(str(prefix) + "_observations.csv")
                t.to_csv(str(prefix) + "_truth.csv", index=False)
                parts.append(f)
            train, val, test = parts
            numeric = [
                c
                for c in train
                if c not in ("sensor", "time", "episode", "family", "amplitude", "changed", "label")
            ]
            temporal = [c for c in numeric if not c.startswith("peer_")]
            groups = {
                "value": ["value"],
                "short": ["value", "delta", "resid12", "mad12", "z12", "coverage12", "flat"],
                "persistent": temporal,
                "context": numeric,
            }
            for name, columns in groups.items():
                model = HistGradientBoostingClassifier(
                    max_iter=100, max_leaf_nodes=15, random_state=seed
                )
                weights = np.where(train.label == 1, 5.0, 1.0)
                model.fit(train[columns], train.label, sample_weight=weights)
                pv = model.predict_proba(val[columns])[:, 1]
                threshold = max(
                    np.linspace(0.05, 0.95, 19), key=lambda t: metrics(val.label, pv, t)["f1"][1]
                )
                p = model.predict_proba(test[columns])[:, 1]
                r = metrics(test.label, p, threshold)
                r.update(
                    seed=seed,
                    transfer=transfer,
                    group=name,
                    columns=columns,
                    validation=metrics(val.label, pv, threshold),
                )
                pred = test[["time", "sensor", "episode", "family", "amplitude", "label"]].copy()
                pred["probability"] = p
                pred["alert"] = p >= threshold
                pred.to_csv(out / f"{seed}_{transfer}_{name}_predictions.csv", index=False)
                faults = pred[pred.label == 1]
                r["family"] = {
                    str(k): {"rows": len(g), "recall": float(g.alert.mean())}
                    for k, g in faults.groupby("family")
                }
                r["severity"] = {
                    str(k): {"rows": len(g), "recall": float(g.alert.mean())}
                    for k, g in faults.groupby("amplitude")
                }
                r["episodes"] = len(faults.episode.unique())
                r["detected_episodes"] = int(faults.groupby("episode").alert.any().sum())
                r["delay_minutes_from_first_changed"] = [
                    float((g.loc[g.alert, "time"].min() - g.time.min()).total_seconds() / 60)
                    for _, g in faults.groupby("episode")
                    if g.alert.any()
                ]
                report.append(r)
    (out / "report.json").write_text(
        json.dumps(
            {
                "source_sha256": SOURCE,
                "status": "DEVELOPMENT_ONLY",
                "units": "provisional fraction x100",
                "rainfall": "unavailable",
                "voltage": "unavailable",
                "exposure": (
                    "Jan-Jun 2021 all sensors previously exposed; no independent test claimed"
                ),
                "results": report,
            },
            indent=2,
        ),
        encoding="utf8",
    )
    (out / "SHA256SUMS.txt").write_text(
        "".join(f"{digest(p)}  {p.name}\n" for p in sorted(out.iterdir()) if p.is_file()),
        encoding="utf8",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    run(args.source, args.out)
