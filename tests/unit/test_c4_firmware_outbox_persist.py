"""GNXOBX01 durable outbox snapshot/restore — native host tests."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _compiler():
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    return gcc


@pytest.fixture(scope="module")
def persist_host(tmp_path_factory):
    gcc = _compiler()
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("PSA development headers are required")
        pytest.fail(probe.stderr)
    output = tmp_path_factory.mktemp("c4_outbox_persist") / "persist_host.exe"
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
        "-pedantic", "-I", str(C4 / "include"),
        str(C4 / "src/c4_outbox.c"), str(C4 / "src/c4_outbox_persist.c"),
        str(C4 / "src/c4_crypto.c"), str(C4 / "src/c4_p256_der.c"),
        str(C4 / "src/c4_encoder.c"), str(C4 / "src/c4_wire.c"),
        str(C4 / "tests/native_outbox_persist_host.c"),
        "-lmbedx509", "-lmbedcrypto", "-o", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


@pytest.mark.parametrize("case", [
    "roundtrip", "corrupt", "empty", "mismatch", "toolarge",
    "configmismatch",
])
def test_c4_outbox_persist_contract(persist_host, case):
    result = subprocess.run(
        [str(persist_host), case], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, f"{case}: {result.stdout}\n{result.stderr}"
    assert result.stdout.splitlines() == ["PASS"]
