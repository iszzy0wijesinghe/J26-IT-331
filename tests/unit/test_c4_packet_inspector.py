"""Regression tests for the simulated C4 packet inspector."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "experiments" / "c4" / "inspect_packet.py"


def run_inspector(arguments):
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--json",
            *arguments,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert result.returncode == 0, (
        result.stdout + result.stderr
    )

    return json.loads(result.stdout)


@pytest.mark.parametrize(
    ("arguments", "expected_routing"),
    [
        ([], "ACCEPT"),
        (["--suspicious"], "QUARANTINE"),
        (["--no-model"], "QUARANTINE"),
    ],
)
def test_packet_inspector_validates_routing(
    arguments,
    expected_routing,
):
    reports = run_inspector(arguments)

    by_scenario = {
        report["scenario"]: report
        for report in reports
    }

    assert len(reports) == 8

    assert by_scenario["valid"]["routing"] == expected_routing

    duplicate = by_scenario["replay-duplicate"]

    assert duplicate["routing"] == expected_routing
    assert duplicate["downstream_called"] is False

    for scenario in ("unknown-device", "wrong-zone"):
        assert by_scenario[scenario]["routing"] == "BLOCKED"
        assert by_scenario[scenario]["downstream_called"] is False
        assert by_scenario[scenario]["error"] == "TelemetryAdapterError"


def test_validator_detects_incorrect_delivery(monkeypatch):
    reports = run_inspector([])

    for report in reports:
        if report["scenario"] == "wrong-zone":
            report["downstream_called"] = True

    monkeypatch.setattr(sys, "path", sys.path.copy())

    validate = runpy.run_path(
        str(SCRIPT)
    )["validate_reports"]

    errors = validate(reports, "ACCEPT")

    assert "wrong-zone: incorrect downstream delivery" in errors
