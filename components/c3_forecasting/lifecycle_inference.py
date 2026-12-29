"""Lifecycle-aware development inference for GeoNex C3."""

from __future__ import annotations

import argparse
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from components.c3_forecasting.landslide_forecast_ledger import (
    record_inference_report,
)
from components.c3_forecasting.landslide_forecast_ledger import (
    verify_inference_report as verify_landslide_report,
)
from components.c3_forecasting.landslide_live_inference import (
    build_landslide_inference_report,
    load_landslide_inference_config,
)
from components.c3_forecasting.model_lifecycle_manager import (
    DEFAULT_REGISTRY_DIRECTORY,
    DEFAULT_STATE_PATH,
    canonical_sha256,
    collect_landslide_candidates,
    discover_environmental_candidates,
    empty_state,
    identity_matches,
    load_json,
    parse_time,
    read_state,
    write_report,
)
from components.c3_forecasting.operational_forecast_ledger import (
    record_forecasts,
)
from components.c3_forecasting.operational_forecast_timeline import (
    build_operational_forecast_timeline,
)
from components.c3_forecasting.operational_ml_inference import (
    build_operational_inference_report,
)
from components.c3_forecasting.operational_model_compatibility import (
    validate_snapshot,
)

LIFECYCLE_INFERENCE_VERSION = "lifecycle-inference-1.0.0"

DEFAULT_CONFIG_PATH = Path(__file__).with_name("lifecycle_inference_config.json")

AVAILABLE_LANDSLIDE_STATUS = "DEVELOPMENT_SCORE_AVAILABLE"


class LifecycleInferenceConfig(BaseModel):
    """Configuration for lifecycle-aware forecasting."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
    )

    policy_version: str = Field(min_length=1)

    maximum_snapshot_age_seconds: int = Field(
        default=3600,
        gt=0,
        strict=True,
    )

    minimum_remaining_lead_seconds: int = Field(
        default=60,
        gt=0,
        strict=True,
    )

    include_challenger_forecasts: bool = True


def load_lifecycle_inference_config(
    path: str | Path = DEFAULT_CONFIG_PATH,
) -> LifecycleInferenceConfig:
    """Load lifecycle inference policy."""

    return LifecycleInferenceConfig.model_validate(load_json(path))


def read_committed_state(
    *,
    state_path: str | Path,
    kind: str,
    source_origin: str,
) -> tuple[dict, bool]:
    """Read persisted state without modifying the database."""

    path = Path(state_path).resolve()

    if not path.exists():
        return (
            empty_state(
                kind,
                source_origin,
            ),
            False,
        )

    if not path.is_file():
        raise ValueError("Lifecycle database path is invalid")

    with closing(
        sqlite3.connect(
            path.as_uri() + "?mode=ro",
            uri=True,
            timeout=30.0,
        )
    ) as connection:
        state = read_state(
            connection,
            kind=kind,
            source_origin=source_origin,
        )

    return state, True


def discover_verified_candidates(
    *,
    state: dict,
    registry_directory: str | Path,
    as_of: datetime,
) -> tuple[list[dict], list[dict]]:
    """Reverify previously admitted model candidates."""

    kind = state["kind"]

    source = state["source_origin"]

    if not state["candidates"]:
        return [], []

    if kind == "ENVIRONMENTAL":
        candidates, rejected = discover_environmental_candidates(
            registry_directory=(registry_directory),
            source_origin=source,
            as_of=as_of,
        )

    elif kind == "LANDSLIDE":
        candidates = []

        rejected = []

        for references in state["landslide_runs"]:
            try:
                candidates.extend(
                    collect_landslide_candidates(
                        references=references,
                        source_origin=source,
                        as_of=as_of,
                    )
                )

            except (
                ValueError,
                KeyError,
                TypeError,
                OSError,
            ) as error:
                rejected.append(
                    {
                        "references": references,
                        "reason": str(error),
                    }
                )

    else:
        raise ValueError("Unsupported lifecycle scope")

    admitted = state["candidates"]

    verified = {}

    for candidate in candidates:
        candidate_id = candidate["candidate_id"]

        original = admitted.get(candidate_id)

        if original is None:
            continue

        required_fields = (
            "candidate_id",
            "slot",
            "slot_id",
            "contract_sha256",
            "identity",
            "evaluated_at",
        )

        if any(original[field] != candidate[field] for field in required_fields):
            rejected.append(
                {
                    "candidate_id": candidate_id,
                    "reason": ("ADMITTED_MODEL_IDENTITY_CHANGED"),
                }
            )

            continue

        verified[candidate_id] = candidate

    return list(verified.values()), rejected


def check_snapshot_time(
    *,
    snapshot: dict,
    as_of: datetime,
    config: LifecycleInferenceConfig,
) -> list[str]:
    """Identify stale or future-dated snapshots."""

    origin = parse_time(snapshot["forecast_origin"])

    age = (as_of - origin).total_seconds()

    if age < 0:
        return ["FUTURE_SNAPSHOT_ORIGIN"]

    if age > config.maximum_snapshot_age_seconds:
        return ["STALE_LIVE_SNAPSHOT"]

    return []


def completed_challenger_pairs(
    state: dict,
) -> set[tuple]:
    """Identify comparisons that have already completed."""

    return {
        (
            event.get("incumbent_id"),
            event.get("challenger_id"),
        )
        for event in state["events"]
        if event.get("action")
        in (
            "CHALLENGER_REPLACED_INCUMBENT",
            "CHALLENGER_REVIEW_COMPLETED",
        )
    }


def build_inference_plan(
    *,
    state: dict,
    verified_candidates: list[dict],
    forecast_origin: datetime,
    as_of: datetime,
    config: LifecycleInferenceConfig,
) -> list[dict]:
    """Select active models and one fair challenger per slot."""

    forecast_origin = parse_time(forecast_origin)

    as_of = parse_time(as_of)

    if forecast_origin > as_of:
        raise ValueError("Forecast origin is future-dated")

    verified = {candidate["candidate_id"]: candidate for candidate in verified_candidates}

    admitted = state["candidates"]

    completed = completed_challenger_pairs(state)

    plan = []

    for slot_id, pointer in sorted(state["active_models"].items()):
        active_id = pointer["candidate_id"]

        incumbent = admitted.get(active_id)

        if incumbent is None:
            raise ValueError("Active model is missing from lifecycle state")

        slot = incumbent["slot"]

        if (
            incumbent["slot_id"] != slot_id
            or slot["kind"] != state["kind"]
            or slot["source_origin"] != state["source_origin"]
        ):
            raise ValueError("Active model scope mismatch")

        target_at = forecast_origin.timestamp() + (slot["horizon_seconds"])

        remaining = target_at - as_of.timestamp()

        activation_time = parse_time(pointer["activated_at"])

        active_step = {
            "slot_id": slot_id,
            "slot": slot,
            "candidate_id": active_id,
            "role": "ACTIVE",
            "status": "READY",
            "reason": None,
            "candidate": verified.get(active_id),
        }

        if active_id not in verified:
            active_step["status"] = "BLOCKED"

            active_step["reason"] = "ACTIVE_ARTIFACT_UNAVAILABLE"

        elif forecast_origin < activation_time:
            active_step["status"] = "BLOCKED"

            active_step["reason"] = "SNAPSHOT_PRECEDES_MODEL_ACTIVATION"

        elif remaining < (config.minimum_remaining_lead_seconds):
            active_step["status"] = "BLOCKED"

            active_step["reason"] = "INSUFFICIENT_FORECAST_LEAD"

        plan.append(active_step)

        if active_step["status"] != "READY" or not config.include_challenger_forecasts:
            continue

        eligible = []

        for candidate_id, candidate in admitted.items():
            if candidate_id == active_id:
                continue

            if candidate_id not in verified:
                continue

            if candidate["slot_id"] != slot_id:
                continue

            if candidate["contract_sha256"] != incumbent["contract_sha256"]:
                continue

            if (
                active_id,
                candidate_id,
            ) in completed:
                continue

            if candidate["slot"] != slot:
                continue

            eligible.append(candidate)

        if not eligible:
            continue

        eligible.sort(
            key=lambda candidate: (
                parse_time(candidate["admitted_at"]),
                parse_time(candidate["evaluated_at"]),
                candidate["candidate_id"],
            )
        )

        # Match the lifecycle manager's ordering.
        # Do not choose according to test losses.
        challenger = eligible[0]

        challenger_id = challenger["candidate_id"]

        comparison_start = max(
            activation_time,
            parse_time(pointer["review_after"]),
            parse_time(challenger["admitted_at"]),
        )

        challenger_step = {
            "slot_id": slot_id,
            "slot": slot,
            "candidate_id": challenger_id,
            "incumbent_candidate_id": active_id,
            "role": "CHALLENGER",
            "status": "READY",
            "reason": None,
            "comparison_start": (comparison_start.isoformat()),
            "candidate": verified[challenger_id],
        }

        if forecast_origin < comparison_start:
            challenger_step["status"] = "BLOCKED"

            challenger_step["reason"] = "SNAPSHOT_PRECEDES_COMPARISON_START"

        plan.append(challenger_step)

    return plan


def execute_selected_model(
    *,
    snapshot: dict,
    candidate: dict,
    registry_directory: str | Path,
    trust_local_models: bool,
    landslide_config_path: str | Path | None = None,
) -> tuple[dict, list[dict]]:
    """Execute a selected candidate using existing inference engines."""

    slot = candidate["slot"]

    kind = slot["kind"]

    if kind == "ENVIRONMENTAL":
        report = build_operational_inference_report(
            snapshot=snapshot,
            registry_directory=(registry_directory),
            requested_horizon_seconds=slot["horizon_seconds"],
            trust_local_models=(trust_local_models),
            allowed_model_ids={candidate["identity"]["model_id"]},
        )

        # Preserve compatibility with the native
        # environmental forecast timeline.
        build_operational_forecast_timeline(report)

        predictions = report["predictions"]

    elif kind == "LANDSLIDE":
        references = candidate["references"]

        training_path = Path(references["training_report_path"]).resolve()

        if landslide_config_path is None:
            landslide_config = load_landslide_inference_config()

        else:
            landslide_config = load_landslide_inference_config(landslide_config_path)

        report = build_landslide_inference_report(
            snapshot=snapshot,
            dataset=load_json(references["dataset_path"]),
            split_report=load_json(references["split_path"]),
            training_report=load_json(training_path),
            evaluation_report=load_json(references["evaluation_report_path"]),
            run_directory=(training_path.parent),
            config=landslide_config,
            as_of=datetime.now(UTC),
            requested_horizons=[slot["horizon_seconds"]],
            trust_local_models=(trust_local_models),
            allowed_group_ids={candidate["identity"]["group_id"]},
        )

        windows = verify_landslide_report(report)

        predictions = [
            window for window in windows if window["status"] == AVAILABLE_LANDSLIDE_STATUS
        ]

    else:
        raise ValueError("Unsupported inference kind")

    if (
        report["source_origin"] != snapshot["source_origin"]
        or report["snapshot_sha256"] != snapshot["snapshot_sha256"]
        or parse_time(report["forecast_origin"]) != parse_time(snapshot["forecast_origin"])
    ):
        raise ValueError("Inference report snapshot identity mismatch")

    if len(predictions) > 1:
        raise ValueError("Selected model generated multiple predictions for one lifecycle slot")

    for prediction in predictions:
        if not identity_matches(
            candidate,
            prediction,
        ):
            raise ValueError("Inference prediction model identity mismatch")

        if prediction["snapshot_sha256"] != snapshot["snapshot_sha256"] or parse_time(
            prediction["forecast_origin"]
        ) != parse_time(snapshot["forecast_origin"]):
            raise ValueError("Prediction snapshot identity mismatch")

        if prediction.get("production_approval") is not False:
            raise ValueError("Unexpected production authorization")

    return report, predictions


def record_native_forecasts(
    *,
    kind: str,
    native_report: dict,
    predictions: list[dict],
    ledger_path: str | Path,
    config: LifecycleInferenceConfig,
) -> dict | None:
    """Record original forecasts using the existing ledgers."""

    if not predictions:
        return None

    now = datetime.now(UTC)

    for prediction in predictions:
        target = parse_time(prediction["target_at"])

        remaining = (target - now).total_seconds()

        if remaining < config.minimum_remaining_lead_seconds:
            return {
                "status": ("RECORDING_SKIPPED_INSUFFICIENT_LEAD"),
                "production_approval": False,
            }

    if kind == "ENVIRONMENTAL":
        return record_forecasts(
            inference_report=native_report,
            ledger_path=ledger_path,
            minimum_lead_seconds=(config.minimum_remaining_lead_seconds),
        )

    if kind == "LANDSLIDE":
        return record_inference_report(
            report=native_report,
            ledger_path=ledger_path,
            recorded_at=now,
        )

    raise ValueError("Unknown forecast ledger kind")


def run_lifecycle_inference(
    *,
    snapshot: dict,
    config: LifecycleInferenceConfig,
    state_path: str | Path = DEFAULT_STATE_PATH,
    registry_directory: str | Path = (DEFAULT_REGISTRY_DIRECTORY),
    environmental_ledger_path: str | Path | None = None,
    landslide_ledger_path: str | Path | None = None,
    landslide_config_path: str | Path | None = None,
    trust_local_models: bool = False,
    record_development_forecasts: bool = False,
) -> dict:
    """Execute persisted active models and prospective challengers."""

    validate_snapshot(snapshot)

    if record_development_forecasts and not trust_local_models:
        raise ValueError("Forecast recording requires explicit local model trust")

    if record_development_forecasts and (
        environmental_ledger_path is None or landslide_ledger_path is None
    ):
        raise ValueError("Both forecast ledger paths must be configured")

    as_of = datetime.now(UTC)

    source = snapshot["source_origin"]

    origin = parse_time(snapshot["forecast_origin"])

    blockers = check_snapshot_time(
        snapshot=snapshot,
        as_of=as_of,
        config=config,
    )

    state_summaries = []

    plan = []

    rejected = []

    state_hashes = {}

    for kind in (
        "ENVIRONMENTAL",
        "LANDSLIDE",
    ):
        state, database_exists = read_committed_state(
            state_path=state_path,
            kind=kind,
            source_origin=source,
        )

        state_hashes[kind] = canonical_sha256(state)

        state_summaries.append(
            {
                "kind": kind,
                "state_database_exists": (database_exists),
                "admitted_candidate_count": len(state["candidates"]),
                "active_model_count": len(state["active_models"]),
                "state_content_sha256": (state_hashes[kind]),
            }
        )

        if blockers:
            continue

        verified, rejected_models = discover_verified_candidates(
            state=state,
            registry_directory=(registry_directory),
            as_of=as_of,
        )

        rejected.extend(
            {
                "kind": kind,
                **item,
            }
            for item in rejected_models
        )

        plan.extend(
            build_inference_plan(
                state=state,
                verified_candidates=verified,
                forecast_origin=origin,
                as_of=as_of,
                config=config,
            )
        )

    active_forecasts = []

    challenger_forecasts = []

    native_reports = []

    execution_results = []

    successful_active_slots = set()

    for step in plan:
        slot = step["slot"]

        kind = slot["kind"]

        slot_id = step["slot_id"]

        role = step["role"]

        result = {
            "slot_id": slot_id,
            "candidate_id": step["candidate_id"],
            "kind": kind,
            "role": role,
            "status": step["status"],
            "reason": step["reason"],
            "forecast_count": 0,
            "native_report_sha256": None,
            "ledger_report": None,
        }

        if step["status"] != "READY":
            execution_results.append(result)

            continue

        if role == "CHALLENGER" and slot_id not in successful_active_slots:
            result["status"] = "CHALLENGER_SKIPPED"

            result["reason"] = "ACTIVE_FORECAST_UNAVAILABLE"

            execution_results.append(result)

            continue

        if check_snapshot_time(
            snapshot=snapshot,
            as_of=datetime.now(UTC),
            config=config,
        ):
            result["status"] = "BLOCKED"

            result["reason"] = "SNAPSHOT_EXPIRED_DURING_EXECUTION"

            execution_results.append(result)

            continue

        try:
            native_report, predictions = execute_selected_model(
                snapshot=snapshot,
                candidate=step["candidate"],
                registry_directory=(registry_directory),
                trust_local_models=(trust_local_models),
                landslide_config_path=(landslide_config_path),
            )

        except (
            ValueError,
            KeyError,
            TypeError,
            ArithmeticError,
            OSError,
        ) as error:
            result["status"] = "INFERENCE_FAILED"

            result["reason"] = str(error)

            execution_results.append(result)

            continue

        parent_sha256 = native_report["inference_report_sha256"]

        result["native_report_sha256"] = parent_sha256

        native_reports.append(
            {
                "candidate_id": step["candidate_id"],
                "role": role,
                "kind": kind,
                "report": native_report,
            }
        )

        if not predictions:
            result["status"] = "NO_SELECTED_MODEL_FORECAST"

            result["reason"] = native_report.get("status")

            execution_results.append(result)

            continue

        if record_development_forecasts:
            # Detect lifecycle changes before new issuance.
            # The original selection remains identified in
            # this execution report.
            current_state, _ = read_committed_state(
                state_path=state_path,
                kind=kind,
                source_origin=source,
            )

            if canonical_sha256(current_state) != state_hashes[kind]:
                result["status"] = "BLOCKED"

                result["reason"] = "LIFECYCLE_STATE_CHANGED"

                execution_results.append(result)

                continue

            ledger_path = (
                environmental_ledger_path if kind == "ENVIRONMENTAL" else landslide_ledger_path
            )

            result["ledger_report"] = record_native_forecasts(
                kind=kind,
                native_report=native_report,
                predictions=predictions,
                ledger_path=ledger_path,
                config=config,
            )

        result["status"] = "DEVELOPMENT_FORECAST_AVAILABLE"

        result["forecast_count"] = len(predictions)

        for prediction in predictions:
            entry = {
                "kind": kind,
                "role": role,
                "slot_id": slot_id,
                "candidate_id": step["candidate_id"],
                "parent_inference_report_sha256": (parent_sha256),
                "forecast": prediction,
            }

            entry["entry_sha256"] = canonical_sha256(entry)

            if role == "ACTIVE":
                active_forecasts.append(entry)

                successful_active_slots.add(slot_id)

            else:
                challenger_forecasts.append(entry)

        execution_results.append(result)

    active_environmental = [row for row in active_forecasts if row["kind"] == "ENVIRONMENTAL"]

    active_landslide = [row for row in active_forecasts if row["kind"] == "LANDSLIDE"]

    horizons = sorted({row["forecast"]["horizon_seconds"] for row in active_forecasts})

    if blockers:
        status = "LIVE_SNAPSHOT_BLOCKED"

    elif not any(item["active_model_count"] for item in state_summaries):
        status = "NO_COMMITTED_ACTIVE_MODELS"

    elif active_forecasts:
        status = "ACTIVE_DEVELOPMENT_FORECASTS_AVAILABLE"

    else:
        status = "NO_ACTIVE_DEVELOPMENT_FORECASTS"

    report = {
        "lifecycle_inference_version": (LIFECYCLE_INFERENCE_VERSION),
        "status": status,
        "created_at": datetime.now(UTC).isoformat(),
        "source_origin": source,
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "forecast_origin": origin.isoformat(),
        "configuration": config.model_dump(mode="json"),
        "state_summaries": state_summaries,
        "blockers": blockers,
        "rejected_candidates": rejected,
        "planned_model_count": len(plan),
        "active_forecast_count": len(active_forecasts),
        "active_environmental_forecast_count": len(active_environmental),
        "active_landslide_forecast_count": len(active_landslide),
        "challenger_forecast_count": len(challenger_forecasts),
        "available_active_horizons_seconds": (horizons),
        "maximum_available_active_horizon_seconds": (max(horizons) if horizons else None),
        "active_forecasts": active_forecasts,
        "challenger_forecasts": (challenger_forecasts),
        "native_reports": native_reports,
        "execution_results": (execution_results),
        "local_model_trust_granted": (trust_local_models),
        "ledger_recording_requested": (record_development_forecasts),
        "ledger_recording_attempt_count": sum(
            row["ledger_report"] is not None for row in execution_results
        ),
        "lifecycle_state_modified": False,
        "active_model_replaced": False,
        "models_retrained": False,
        "dynamic_horizon_enabled": True,
        "continuous_coverage_verified": False,
        "field_probability_verified": False,
        "development_only": True,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["lifecycle_inference_sha256"] = canonical_sha256(report)

    return report


def export_native_reports(
    *,
    report: dict,
    directory: str | Path,
) -> list[Path]:
    """Export original inference inputs for later reconciliation."""

    directory = Path(directory)

    paths = []

    for entry in report["native_reports"]:
        native = entry["report"]

        kind = entry["kind"].lower()

        role = entry["role"].lower()

        identity = native["inference_report_sha256"]

        path = directory / (f"{kind}_{role}_{identity}.json")

        write_report(
            path,
            native,
        )

        paths.append(path)

    return paths


def main() -> None:
    """Command-line lifecycle inference entry point."""

    parser = argparse.ArgumentParser(
        description=("Run active and challenger C3 development forecasts")
    )

    parser.add_argument(
        "--snapshot",
        required=True,
    )

    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG_PATH),
    )

    parser.add_argument(
        "--state",
        default=str(DEFAULT_STATE_PATH),
    )

    parser.add_argument(
        "--registry-directory",
        default=str(DEFAULT_REGISTRY_DIRECTORY),
    )

    parser.add_argument("--landslide-config")

    parser.add_argument("--environmental-ledger")

    parser.add_argument("--landslide-ledger")

    parser.add_argument(
        "--trust-local-models",
        action="store_true",
    )

    parser.add_argument(
        "--record-development-forecasts",
        action="store_true",
    )

    parser.add_argument(
        "--output",
        required=True,
    )

    args = parser.parse_args()

    output = Path(args.output)

    native_directory = output.parent / f"{output.stem}_native"

    if output.exists():
        raise FileExistsError("Lifecycle inference report already exists")

    if native_directory.exists():
        raise FileExistsError("Native report directory already exists")

    report = run_lifecycle_inference(
        snapshot=load_json(args.snapshot),
        config=load_lifecycle_inference_config(args.config),
        state_path=args.state,
        registry_directory=(args.registry_directory),
        environmental_ledger_path=(args.environmental_ledger),
        landslide_ledger_path=(args.landslide_ledger),
        landslide_config_path=(args.landslide_config),
        trust_local_models=(args.trust_local_models),
        record_development_forecasts=(args.record_development_forecasts),
    )

    write_report(
        output,
        report,
    )

    native_paths = export_native_reports(
        report=report,
        directory=native_directory,
    )

    summary_fields = (
        "lifecycle_inference_version",
        "status",
        "source_origin",
        "forecast_origin",
        "planned_model_count",
        "active_forecast_count",
        "active_environmental_forecast_count",
        "active_landslide_forecast_count",
        "challenger_forecast_count",
        "available_active_horizons_seconds",
        "maximum_available_active_horizon_seconds",
        "ledger_recording_requested",
        "ledger_recording_attempt_count",
        "production_approval",
        "lifecycle_inference_sha256",
    )

    import json

    print(
        json.dumps(
            {field: report[field] for field in summary_fields},
            indent=4,
        )
    )

    print(f"Native reports exported: {len(native_paths)}")

    print(f"Lifecycle inference report: {output}")


if __name__ == "__main__":
    main()
