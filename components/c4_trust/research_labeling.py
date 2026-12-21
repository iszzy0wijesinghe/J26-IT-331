"""Plan-based labelling for controlled simulated research captures."""

import hashlib
import json
import math
from pathlib import Path
from typing import Any

from components.c4_trust.behavioral_features import MODE_INTERVALS_SECONDS
from components.c4_trust.research_capture_store import load_capture_batch


def label_simulated_capture(
    directory: str | Path,
    plan_path: str | Path,
    *,
    expected_capture_sha256: str,
    expected_plan_sha256: str,
) -> list[dict[str, Any]]:
    """Label a verified simulation using its predeclared experiment plan.

    This is not physical-device ground-truth verification.
    Original capture files are never modified.
    """

    directory = Path(directory)

    payload = (
        directory / "observations.jsonl"
    ).read_bytes()

    capture_digest = hashlib.sha256(payload).hexdigest()

    if capture_digest != expected_capture_sha256:
        raise ValueError("Unexpected capture SHA-256")

    plan_bytes = Path(plan_path).read_bytes()

    plan_digest = hashlib.sha256(plan_bytes).hexdigest()

    if plan_digest != expected_plan_sha256:
        raise ValueError("Unexpected plan SHA-256")

    records = load_capture_batch(directory)

    plan = json.loads(plan_bytes)

    if plan.get("source_origin") != "SIMULATED":
        raise ValueError("Only simulated experiment plans are supported")

    if (
        plan.get("physical_hardware_verified") is not False
        or plan.get("production_approved") is not False
    ):
        raise ValueError("Invalid research approval flags")

    if plan.get("label_basis") != (
        "Predeclared controlled simulation schedule"
    ):
        raise ValueError("Unsupported labelling basis")

    mode = plan.get("operating_mode")

    if mode not in MODE_INTERVALS_SECONDS:
        raise ValueError("Unsupported operating mode")

    interval = MODE_INTERVALS_SECONDS[mode]

    planned = {}

    for item in plan["observations"]:

        key = (
            item["device_id"],
            item["packet_id"],
        )

        if key in planned:
            raise ValueError("Duplicate observation in experiment plan")

        planned[key] = item

    captured = {
        (record["device_id"], record["packet_id"])
        for record in records
    }

    if captured != set(planned):
        raise ValueError("Capture and experiment membership disagree")

    labelled = []
    seen_devices = set()

    for record in records:

        if record["source_origin"] != "SIMULATED":
            raise ValueError("Physical capture labelling not supported")

        if record["collection_run_id"] != plan["collection_run_id"]:
            raise ValueError("Collection run mismatch")

        device_id = record["device_id"]

        key = (
            device_id,
            record["packet_id"],
        )

        item = planned[key]

        if record["scenario_id"] != item["scenario_id"]:
            raise ValueError("Scenario ID mismatch")

        label = item["expected_label"]

        if label == "TRUSTED":
            expected_scenario = f"{device_id}:NORMAL"
            expected_interval = interval

        elif label == "SUSPICIOUS":
            expected_scenario = f"{device_id}:BURST"
            expected_interval = interval * 0.2

        else:
            raise ValueError("Invalid planned label")

        if item["scenario_id"] != expected_scenario:
            raise ValueError("Label and scenario mismatch")

        if not math.isclose(
            item["planned_interval_seconds"],
            expected_interval,
            rel_tol=0.0,
            abs_tol=0.002,
        ):
            raise ValueError("Invalid planned interval")

        features = record["features"]

        if features["operating_mode"] != mode:
            raise ValueError("Operating mode mismatch")

        if features["expected_interval_seconds"] != interval:
            raise ValueError("Expected interval mismatch")

        actual = features["packet_interval_s"]

        if device_id not in seen_devices:

            if actual is not None or label != "TRUSTED":
                raise ValueError("Invalid first observation")

            seen_devices.add(device_id)

        elif (
            actual is None
            or not math.isclose(
                actual,
                expected_interval,
                rel_tol=0.0,
                abs_tol=0.002,
            )
        ):
            raise ValueError("Actual interval disagrees with plan")

        reviewed = dict(record)

        reviewed["label"] = label
        reviewed["label_status"] = "SCRIPTED_SIMULATION_REVIEWED"

        reviewed["label_basis"] = (
            "Predeclared controlled simulation schedule"
        )

        reviewed["label_evidence"] = {
            "capture_sha256": capture_digest,
            "plan_sha256": plan_digest,
            "scenario_id": item["scenario_id"],
        }

        labelled.append(reviewed)

    return labelled
