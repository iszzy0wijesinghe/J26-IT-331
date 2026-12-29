"""ESP-IDF startup lifecycle contract using native NVS/crypto test doubles."""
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
def startup_host(tmp_path_factory):
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC required for native ESP-IDF startup tests")
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"], input="#include <psa/crypto.h>\n",
        text=True, capture_output=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("PSA development headers required for startup contract tests")
        pytest.fail(probe.stderr)
    exe = tmp_path_factory.mktemp("c4_idf_startup") / "startup_host.exe"
    sources = (
        "src/c4_provisioning.c",
        "src/c4_certificate_store.c",
        "port/esp_idf/c4_esp_idf_certificate_store.c",
        "port/esp_idf/c4_esp_idf_startup.c",
        "tests/native_startup_host.c",
    )
    result = subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
         "-I", str(C4 / "include"), "-I", str(C4 / "tests/stubs"),
         *(str(C4 / source) for source in sources), "-o", str(exe)],
        text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    return exe


@pytest.mark.parametrize("case", [
    "null_config", "bad_partition", "bad_namespace", "no_policy",
    "nvs_unready", "psa_unready", "entropy_unready", "bad_device",
    "bad_scratch", "active", "exhausted",
    "request_unauthorized", "request_small_csr", "request_new", "request_resume",
    "request_missing_namespace", "request_existing", "request_open_error",
    "request_read_error",
    "restore_missing_namespace", "restore_missing_record", "restore_open_error",
    "restore_bad_record", "restore_ok", "restore_read_error", "restore_no_key",
    "finish_unauthorized", "finish_wrong_pin", "finish_ok", "finish_existing",
    "finish_conflict", "finish_commit_error", "finish_write_error",
    "finish_open_error", "finish_readback_error", "finish_session_error",
])
def test_c4_idf_startup_contract(startup_host, case):
    result = subprocess.run(
        [str(startup_host), case], text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, f"{case}: {result.stdout}\n{result.stderr}"
    assert result.stdout.splitlines() == ["PASS"]
