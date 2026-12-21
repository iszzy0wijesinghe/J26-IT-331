"""Functional and validation tests for file-based research capture."""

import base64
import hashlib
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.hazmat.primitives.serialization import Encoding

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.research_capture_cli import (
    parse_json_object,
    read_verified_file,
)
from components.c4_trust.research_capture_store import load_capture_batch


def digest(path):

    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_capture(path, rows):

    path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )


@pytest.fixture
def capture_files(tmp_path):

    device_id = "SIM-CLI-01"

    ca = CertificateAuthority.generate()

    ca.authorize_device(device_id)

    key = CertificateAuthority.generate_device_key()

    csr = CertificateAuthority.create_csr(
        key,
        device_id,
    )

    certificate = ca.issue_device_certificate(
        csr,
        device_id,
    ).certificate

    simulator = DeviceSimulator(
        device_id,
        "Z01",
        key,
        certificate,
    )

    config = {
        "schema_version": "c4-research-collection/1.0",
        "collection_run_id": "CLI-TEST-01",
        "source_origin": "SIMULATED",
        "trusted_root_pem": (
            ca.certificate.public_bytes(Encoding.PEM).decode()
        ),
        "bindings": [
            {
                "binding_id": "BINDING-01",
                "device_id": device_id,
                "zone_id": "Z01",
                "device_certificate_pem": (
                    certificate.public_bytes(Encoding.PEM).decode()
                ),
            }
        ],
    }

    config_path = tmp_path / "config.json"

    config_path.write_text(
        json.dumps(config),
        encoding="utf-8",
    )

    rows = []

    now = datetime.now(UTC)

    observed = now - timedelta(seconds=20)

    for index in range(3):

        observed += timedelta(
            seconds=5 if index < 2 else 1
        )

        envelope = simulator.sign_telemetry(
            packet_id=f"CLI-P-{index}",
            observed_at=observed,
            measurements=[
                {
                    "sensor_instance_id": "rain-1",
                    "sensor_type": "RAINGAUGE",
                    "value": 1.5,
                    "unit": "mm",
                }
            ],
            device_health={
                "battery_voltage": 4.1,
                "restart_count": 0,
                "sensor_read_error": False,
            },
        ).envelope

        envelope["gateway"] = {
            "received_at": now.isoformat(),
            "rssi_dbm": -70,
            "snr_db": 9,
            "retry_count": 0,
            "gateway_id": "SIM-GATEWAY",
        }

        rows.append({
            "binding_id": "BINDING-01",
            "received_at": now.isoformat(),
            "operating_mode": "EMERGENCY",
            "expected_interval_seconds": 5.0,
            "scenario_id": (
                "NORMAL" if index < 2 else "BURST"
            ),
            "raw_envelope_base64": base64.b64encode(
                json.dumps(envelope).encode()
            ).decode(),
        })

    last = dict(rows[-1])

    rows.append(last)

    modified = json.loads(
        base64.b64decode(last["raw_envelope_base64"])
    )

    modified["signed_fields"]["sequence_no"] += 1

    rows.append({
        **last,
        "raw_envelope_base64": base64.b64encode(
            json.dumps(modified).encode()
        ).decode(),
    })

    capture_path = tmp_path / "capture.jsonl"

    write_capture(capture_path, rows)

    return config_path, capture_path, rows


def execute_cli(
    config,
    capture,
    output,
    *,
    config_hash=None,
    capture_hash=None,
):

    return subprocess.run(
        [
            sys.executable,
            "-m",
            "components.c4_trust.research_capture_cli",
            "--config",
            str(config),
            "--capture",
            str(capture),
            "--output",
            str(output),
            "--config-sha256",
            config_hash or digest(config),
            "--capture-sha256",
            capture_hash or digest(capture),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_capture_cli_success(capture_files, tmp_path):

    config, capture, _ = capture_files

    output = tmp_path / "output"

    result = execute_cli(config, capture, output)

    assert result.returncode == 0, result.stderr

    report = json.loads(result.stdout)

    assert report["submitted"] == 5
    assert report["collected"] == 3
    assert report["duplicates"] == 1
    assert report["rejected"] == 1
    assert report["source_origin"] == "SIMULATED"
    assert report["physical_hardware_verified"] is False
    assert report["production_approved"] is False

    records = load_capture_batch(output)

    assert len(records) == 3

    assert all(
        record["label"] is None
        for record in records
    )

    assert (output / "runner_report.json").exists()


def test_capture_cli_all_packets_rejected(
    capture_files,
    tmp_path,
):

    config, capture, rows = capture_files

    write_capture(capture, [rows[-1]])

    output = tmp_path / "output"

    result = execute_cli(config, capture, output)

    assert result.returncode == 1

    report = json.loads(result.stdout)

    assert report["rejected"] == 1
    assert report["collected"] == 0
    assert report["capture_saved"] is False

    assert (output / "runner_report.json").exists()
    assert not (output / "observations.jsonl").exists()


@pytest.mark.parametrize("wrong_hash", ["config", "capture"])
def test_capture_cli_rejects_wrong_hash(
    capture_files,
    tmp_path,
    wrong_hash,
):

    config, capture, _ = capture_files

    output = tmp_path / "output"

    result = execute_cli(
        config,
        capture,
        output,
        config_hash=(
            "0" * 64 if wrong_hash == "config" else None
        ),
        capture_hash=(
            "0" * 64 if wrong_hash == "capture" else None
        ),
    )

    assert result.returncode == 2
    assert not output.exists()


def test_capture_cli_rejects_unknown_binding(
    capture_files,
    tmp_path,
):

    config, capture, rows = capture_files

    rows[0]["binding_id"] = "UNKNOWN"

    write_capture(capture, rows)

    output = tmp_path / "output"

    result = execute_cli(config, capture, output)

    assert result.returncode == 2
    assert not output.exists()


def test_capture_cli_rejects_invalid_base64(
    capture_files,
    tmp_path,
):

    config, capture, rows = capture_files

    rows[0]["raw_envelope_base64"] = "INVALID!!!"

    write_capture(capture, rows)

    output = tmp_path / "output"

    result = execute_cli(config, capture, output)

    assert result.returncode == 2
    assert not output.exists()


def test_capture_cli_rejects_duplicate_binding(
    capture_files,
    tmp_path,
):

    config, capture, _ = capture_files

    data = json.loads(
        config.read_text(encoding="utf-8")
    )

    data["bindings"].append(
        data["bindings"][0]
    )

    config.write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    output = tmp_path / "output"

    result = execute_cli(config, capture, output)

    assert result.returncode == 2
    assert not output.exists()


def test_capture_cli_prevents_overwrite(
    capture_files,
    tmp_path,
):

    config, capture, _ = capture_files

    output = tmp_path / "output"

    output.mkdir()

    existing = output / "existing.txt"

    existing.write_text("preserve", encoding="utf-8")

    result = execute_cli(config, capture, output)

    assert result.returncode == 2

    assert existing.read_text(
        encoding="utf-8"
    ) == "preserve"


def test_capture_cli_rejects_duplicate_json_key():

    with pytest.raises(ValueError, match="Duplicate JSON key"):

        parse_json_object(
            '{"device_id":"A","device_id":"B"}'
        )


def test_capture_cli_enforces_file_size_limit(tmp_path):

    path = tmp_path / "oversize.json"

    path.write_bytes(b"12345")

    with pytest.raises(ValueError, match="permitted size"):

        read_verified_file(
            path,
            expected_sha256=digest(path),
            maximum_bytes=4,
        )
