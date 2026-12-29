"""GNXLR01 LoRa link fragmentation/reassembly — native host tests."""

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


@pytest.fixture(scope="module")
def lora_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    output = tmp_path_factory.mktemp("c4_lora") / "lora_host.exe"
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
        "-pedantic", "-I", str(C4 / "include"),
        str(C4 / "src/c4_lora.c"),
        str(C4 / "tests/native_lora_host.c"),
        "-o", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


@pytest.mark.parametrize("case", [
    "roundtrip", "loss", "reorder", "corrupt", "oversize", "multi", "poll",
    "shape", "busy",
])
def test_c4_lora_link_contract(lora_host, case):
    result = subprocess.run(
        [str(lora_host), case], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, f"{case}: {result.stdout}\n{result.stderr}"
    assert result.stdout.splitlines() == ["PASS"]
