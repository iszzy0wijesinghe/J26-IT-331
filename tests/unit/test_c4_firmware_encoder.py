"""Native C GNXPKT1 conformance; no ESP32 or physical validation claimed."""

import copy
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from components.c4_trust.packet_envelope import encode_signed_fields

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
VECTORS = ROOT / "tests/fixtures/c4"


@pytest.fixture(scope="module")
def gcc():
    compiler = shutil.which("gcc")
    if compiler is None:
        pytest.skip("Native C conformance requires GCC on PATH")
    return compiler


def _vector(name="packet_vectors.json"):
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


def _string(value):
    if value is None:
        return "{NULL, 0}"
    encoded = "".join(f"\\x{byte:02x}" for byte in value.encode("utf-8"))
    return f'{{"{encoded}", {len(value.encode("utf-8"))}}}'


def _float(value):
    if value is None:
        return "{false, 0.0}"
    return f"{{true, {float(value).hex()}}}"


def _u64(value):
    if value is None:
        return "{false, 0}"
    return f"{{true, UINT64_C({value})}}"


def _bool(value):
    if value is None:
        return "{false, false}"
    return f"{{true, {str(value).lower()}}}"


def _run(gcc, tmp_path, fields, mutation="", capacity=8192):
    """Build the host program from input fields, never from expected bytes."""
    measurements = []
    for m in fields["measurements"]:
        measurements.append(
            "{" + ", ".join(
                (
                    _string(m["sensor_instance_id"]),
                    _string(m["sensor_type"]),
                    _string(m.get("channel")),
                    _float(m.get("raw_value")),
                    _float(m.get("value")),
                    _string(m.get("unit")),
                    _string(m.get("calibration_version")),
                )
            ) + "}"
        )
    h = fields.get("device_health") or {}
    health = ", ".join(
        (
            _float(h.get("battery_voltage")),
            _float(h.get("supply_current")),
            _u64(h.get("restart_count")),
            _bool(h.get("sensor_read_error")),
            _string(h.get("sd_status")),
        )
    )
    declarations = ",\n".join(measurements) or "0"
    source = tmp_path / "capture.c"
    executable = tmp_path / "capture.exe"
    source.write_text(
        f"""
#include "c4_encoder.h"
#include <math.h>
#include <stdio.h>
#include <string.h>

int main(void)
{{
    c4_measurement measurements[{max(1, len(measurements))}] = {{
        {declarations}
    }};
    c4_signed_fields fields = {{
        .packet_id = {_string(fields["packet_id"])},
        .device_id = {_string(fields["device_id"])},
        .zone_id = {_string(fields["zone_id"])},
        .observed_at_ms = INT64_C({fields["observed_at_ms"]}),
        .boot_id = {_string(fields["boot_id"])},
        .sequence_no = UINT64_C({fields["sequence_no"]}),
        .certificate_id = {_string(fields["certificate_id"])},
        .measurements = measurements,
        .measurement_count = {len(measurements)},
        .device_health = {{{health}}}
    }};
    {mutation}
    uint8_t output[C4_MAX_CANONICAL_BYTES + 1u];
    memset(output, 0xa5, sizeof(output));
    size_t written = 999;
    c4_encode_result rc = c4_encode_signed_fields(
        &fields, output, {capacity}, &written);
    if (output[C4_MAX_CANONICAL_BYTES] != 0xa5)
        return 2;
    for (size_t i = {capacity}; i < sizeof(output); ++i)
        if (output[i] != 0xa5)
            return 3;
    if (written > {capacity} || (rc != C4_ENCODE_OK && written != 0))
        return 4;
    printf("%d\\n", (int)rc);
    for (size_t i = 0; i < written; ++i)
        printf("%02x", (unsigned)output[i]);
    printf("\\n");
    return 0;
}}
""",
        encoding="ascii",
    )
    subprocess.run(
        [
            gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic",
            "-I", str(C4 / "include"), str(C4 / "src/c4_encoder.c"),
            str(source), "-o", str(executable),
        ],
        check=True, capture_output=True, text=True,
    )
    result = subprocess.run(
        [str(executable)], check=True, capture_output=True, text=True,
    )
    status, encoded = result.stdout.splitlines()
    return int(status), bytes.fromhex(encoded)


@pytest.mark.parametrize("name", ["packet_vectors.json", "packet_vectors_edge.json"])
def test_c4_native_encoder_matches_committed_vector(gcc, tmp_path, name):
    fixture = _vector(name)
    fields = fixture["envelope"]["signed_fields"]
    status, captured = _run(gcc, tmp_path, fields)
    assert status == 0
    assert captured.hex() == fixture["canonical_hex"]
    assert hashlib.sha256(captured).hexdigest() == fixture["payload_sha256"]
    assert captured == encode_signed_fields(fields)


@pytest.mark.parametrize("case", ["unicode", "empty", "bounds", "uppercase", "zero"])
def test_c4_native_encoder_matches_python_edges(gcc, tmp_path, case):
    fields = copy.deepcopy(_vector()["envelope"]["signed_fields"])
    if case == "unicode":
        fields["device_id"] = "\u0dc3\u0dd9\u0db1\u0dca\u0dc3\u0dbb-\U0001f4e1"
        fields["measurements"][0]["channel"] = "A\x00B"
    elif case == "empty":
        fields["measurements"][0]["channel"] = ""
        fields["measurements"][0]["unit"] = ""
        fields["device_health"] = {}
    elif case == "bounds":
        fields["sequence_no"] = 2**64 - 1
        fields["observed_at_ms"] = 4102444800000
        fields["packet_id"] = "x" * 256
        fields["device_health"]["restart_count"] = 2**64 - 1
    elif case == "uppercase":
        cert = fields["certificate_id"]
        fields["certificate_id"] = cert[:7] + cert[7:].upper()
    elif case == "zero":
        fields["measurements"] = []
        fields["device_health"] = {"battery_voltage": -0.0, "sensor_read_error": False}
    status, captured = _run(gcc, tmp_path, fields)
    assert status == 0
    assert captured == encode_signed_fields(fields)


@pytest.mark.parametrize(
    "mutation,capacity,expected",
    [
        ("fields.packet_id = C4_LITERAL(\"\");", 8192, 1),
        ("fields.observed_at_ms = 0;", 8192, 1),
        ("fields.certificate_id = C4_LITERAL(\"sha256:invalid\");", 8192, 1),
        ("fields.measurement_count = 65;", 8192, 1),
        ("fields.measurements = NULL;", 8192, 1),
        ("measurements[0].value.value = NAN;", 8192, 1),
        ("measurements[0].value.value = INFINITY;", 8192, 1),
        ("measurements[0].value.present = false;", 8192, 1),
        ('fields.device_id = C4_LITERAL("\\xc0\\x80");', 8192, 1),
        ('fields.device_id = C4_LITERAL("\\xed\\xa0\\x80");', 8192, 1),
        ('fields.device_id = C4_LITERAL("\\xf4\\x90\\x80\\x80");', 8192, 1),
        ("fields.packet_id.len = 257;", 8192, 1),
        ("fields.device_health.sd_status.len = 1;", 8192, 1),
        ("", 0, 2),
        ("", 10, 2),
    ],
)
def test_c4_native_encoder_rejects_invalid_input(gcc, tmp_path, mutation, capacity, expected):
    status, captured = _run(
        gcc, tmp_path, _vector()["envelope"]["signed_fields"], mutation, capacity,
    )
    assert status == expected
    assert captured == b""


def test_c4_native_encoder_rejects_oversized_payload(gcc, tmp_path):
    fields = copy.deepcopy(_vector()["envelope"]["signed_fields"])
    measurement = copy.deepcopy(fields["measurements"][0])
    measurement["sensor_instance_id"] = "a" * 256
    fields["measurements"] = [measurement] * 64
    status, captured = _run(gcc, tmp_path, fields)
    assert status == 2
    assert captured == b""


def test_c4_native_encoder_exact_buffer_capacity(gcc, tmp_path):
    fields = _vector()["envelope"]["signed_fields"]
    expected = encode_signed_fields(fields)
    assert _run(gcc, tmp_path, fields, capacity=len(expected)) == (0, expected)
    assert _run(gcc, tmp_path, fields, capacity=len(expected) - 1) == (2, b"")
