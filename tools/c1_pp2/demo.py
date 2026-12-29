"""Inside the isolated PP2 container only."""

import json
import os
import runpy
import sys
from dataclasses import asdict, replace
from pathlib import Path

from binding import Approval, require, shadow, vwc_percent


def main():
    root = Path("/input")
    os.chdir(root / "combined")
    sys.path.insert(0, os.getcwd())
    from components.c1_credibility import assessment_persistence as ap
    from components.c1_credibility.feature_schema import FEATURE_NAMES
    from components.c1_credibility.inference_adapter import (
        C1InferenceAdapter,
        verify_artifacts,
    )

    model = C1InferenceAdapter(root)
    identity = asdict(verify_artifacts(root))
    manifest = (root / "c1_xgboost_v2_realistic_manifest.json").read_text()
    require(
        tuple(json.loads(manifest)["features"]) == FEATURE_NAMES
        and len(FEATURE_NAMES) == 17,
        "schema",
    )
    f = runpy.run_path(str(Path("tests/unit/test_c1_context_provider.py").resolve()))
    plan, reading = f["fixture"]()
    plan = replace(plan, manifest_json=manifest)
    t, step = f["T"], f["STEP"]
    profile = Approval(
        reference="SIMULATED-ONLY",
        known_at=t,
        origin="SIMULATED",
        run_id="demo",
        zone="A",
        device="node",
        sensor="A1",
        calibration="v1",
        quantity="VWC",
        percent_range=(5, 85),
        voltage_range=(2800, 4400),
        voltage_unit="mV",
        model_voltage_unit="V",
        mapping_reference="SIMULATED-FIXTURE-ONLY",
        topology_reference="fixture-registry",
        expected_peer_interval_s=300,
        rain_quantity="INTERVAL_DEPTH_MM",
        gauge=("gauge", "RG", "v1"),
        peers=(("node", "A2", "v1"), ("other", "A3", "v1")),
    )
    rows = []

    def target(*, health=None, **changes):
        p = plan.target.packet
        p.measurements[0] = p.measurements[0].model_copy(update=changes)
        if health:
            p = p.model_copy(
                update={"device_health": p.device_health.model_copy(update=health)}
            )
        return replace(
            plan, target=replace(plan.target, packet_json=p.model_dump_json())
        )

    def scenario(name, q, expected=None, config=profile, pin=None):
        oid = reading.observation.observation_id
        rec = dict(
            case=name,
            origin="SIMULATED",
            packet=q.target.packet.packet_id,
            observation=oid,
            input=q.target.packet.measurements[0].model_dump(mode="json"),
            registry=config.reference,
            as_of=q.as_of.isoformat(),
            ready=False,
        )
        rows.append(rec)
        try:
            runtime, pred = shadow(
                config, q, oid, ap.plan_digest(q) if pin is None else pin, model
            )
        except ValueError as exc:
            require(expected and str(exc) == expected, f"{name}: {exc}")
            rec.update(status="REFUSED", reasons=[str(exc)])
            return
        rec.update(
            status=runtime.context_status.value,
            reasons=list(runtime.reason_codes),
            missing=list(runtime.missing),
            features=runtime.diagnostics(),
            ready=runtime.ready,
        )
        if expected:
            require(pred is None and expected in runtime.reason_codes, name)
            return
        require(runtime.ready and pred is not None, name)
        scores = {k.value: float(v) for k, v in pred.class_probabilities.items()}
        require(
            set(scores) == {"CLEAN", "ANOMALY", "VALID_EVENT"}
            and all(0 <= v <= 1 for v in scores.values())
            and abs(sum(scores.values()) - 1) < 1e-6
            and pred.confidence == max(scores.values())
            and scores[pred.credibility_label.value] == pred.confidence,
            "probabilities",
        )
        rec.update(
            label=pred.credibility_label.value,
            confidence=pred.confidence,
            probabilities=scores,
            diagnostic_non_anomaly_mass=1 - scores["ANOMALY"],
        )
        return runtime.model_vector()

    base = scenario("reference", plan)
    require(base == f["FIX"]["EXPECTED"], "17-feature parity")
    pct = vwc_percent(
        0.44, "fraction", quantity="VWC", calibration="v1", approved_version="v1"
    )
    require(
        pct == 44
        and scenario("normalized before acceptance", target(value=pct)) == base,
        "conversion",
    )
    route = plan.routes[0]
    volts = replace(route.voltage_mapping, packet_unit="V")
    v = replace(
        target(health={"battery_voltage": 3.6}),
        routes=(replace(route, voltage_mapping=volts),),
    )
    require(
        scenario(
            "volts",
            v,
            config=replace(profile, voltage_unit="V", voltage_range=(2.8, 4.4)),
        )
        == base,
        "V",
    )
    for value in (12, 40, 80):
        require(scenario(f"stress {value}", target(value=value))[0] == value, "clipped")
    # Stress a coherent rise while retaining the original peer histories and measured spans.
    high = target(value=80)
    high = f["remove"](
        high,
        lambda p: (
            p.measurements[0].sensor_instance_id in ("A2", "A3") and p.observed_at == t
        ),
    )
    high = f["add"](
        high, f["reading_packet"](f["B"], t, 78), f["reading_packet"](f["C"], t, 79)
    )
    rise = scenario("coherent rise under simulated rain", high)
    require(rise[0] == 80 and rise[6:9] == (3, 12, 36) and rise[11] == 38.5, "rise")
    scenario("raw only", target(value=None), "MISSING_OR_INVALID_VALUE")
    scenario(
        "unconverted",
        target(value=0.44, unit="fraction"),
        "NEEDS_UPSTREAM_NORMALIZATION",
    )
    scenario(
        "unknown calibration", target(calibration_version="v2"), "CALIBRATION_MISMATCH"
    )
    scenario("read failure", target(health={"sensor_read_error": True}), "READ_ERROR")
    scenario(
        "battery missing", target(health={"battery_voltage": None}), "BATTERY_RANGE"
    )
    scenario("outside study envelope", target(value=92), "OUTSIDE_APPROVED_RANGE")
    scenario("invalid moisture", target(value=-1), "OUTSIDE_VWC_DOMAIN")
    scenario("unsupported", target(sensor_type="TILT"), "UNSUPPORTED_TARGET")
    scenario("changed pin", plan, "PLAN_PIN", pin="wrong")
    snap = plan.snapshot
    scenario(
        "cold",
        replace(plan, snapshot=replace(snap, accepted=(), rain_spans=())),
        "HISTORY_TOO_SHORT",
    )
    scenario(
        "rain gap",
        replace(plan, snapshot=replace(snap, rain_spans=snap.rain_spans[1:])),
        "RAIN_3H_INCOMPLETE",
    )
    stale = f["remove"](
        plan,
        lambda p: (
            p.measurements[0].sensor_instance_id == "A3"
            and p.observed_at >= t - 2 * step
        ),
    )
    scenario("stale peer", stale, "STALE_NEIGHBOURS")
    late = f["reading_packet"](f["A"], t - step, 99, suffix="-late", accepted=t + step)
    require(
        scenario("late record excluded", f["add"](plan, late)) == base, "late leakage"
    )
    require(
        scenario("repeated history", f["add"](plan, snap.accepted[0])) == base,
        "duplicate",
    )
    print(
        "PP2_JSON "
        + json.dumps(
            dict(model=identity, profile=asdict(profile), cases=rows),
            allow_nan=False,
            default=str,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
