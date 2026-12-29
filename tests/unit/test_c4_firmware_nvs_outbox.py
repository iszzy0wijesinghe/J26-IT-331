"""ESP-IDF NVS outbox snapshot store port — native contract tests."""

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
def nvs_store_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC is required for native firmware tests")
    exe = tmp_path_factory.mktemp("c4_nvs_outbox") / "nvs_store_host.exe"
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
        "-pedantic", "-I", str(C4 / "include"), "-I", str(C4 / "tests/stubs"),
        str(C4 / "src/c4_outbox.c"), str(C4 / "src/c4_outbox_persist.c"),
        str(C4 / "src/c4_crypto.c"), str(C4 / "src/c4_p256_der.c"),
        str(C4 / "src/c4_encoder.c"), str(C4 / "src/c4_wire.c"),
        str(C4 / "port/esp_idf/c4_esp_idf_outbox_store.c"),
        str(C4 / "tests/native_nvs_outbox_store_host.c"),
        "-lmbedx509", "-lmbedcrypto", "-o", str(exe),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return exe


@pytest.mark.parametrize("case", [
    "init_null", "roundtrip", "write_ok", "write_set_error",
    "commit_error", "write_too_large", "erase_ok", "erase_error",
])
def test_c4_nvs_outbox_store_contract(nvs_store_host, case):
    result = subprocess.run(
        [str(nvs_store_host), case], capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, f"{case}: {result.stdout}\n{result.stderr}"
    assert result.stdout.splitlines() == ["PASS"]
