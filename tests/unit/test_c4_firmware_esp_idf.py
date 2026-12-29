"""Test the ESP-IDF integration contract without requiring a physical device."""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
C4 = ROOT / "firmware/common/c4_security"
EXAMPLE = C4 / "examples/idf_smoke"


def _unavailable(message):
    if os.environ.get("GEONEX_C4_REQUIRE_NATIVE_CRYPTO") == "1":
        pytest.fail(message)
    pytest.skip(message)


def _compiler():
    gcc = shutil.which("gcc")
    if not gcc:
        _unavailable("GCC required for native firmware tests")
    return gcc


def _build(gcc, output, sources, libraries=()):
    cmd = [
        gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-UNDEBUG",
        *(() if libraries else ("-pedantic",)),
        "-I", str(C4 / "include"), "-I", str(C4 / "tests/stubs"),
        *(str(C4 / src) for src in sources), *libraries, "-o", str(output),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    return output


def test_c4_idf_component_includes_all_portable_sources():
    source = (C4 / "CMakeLists.txt").read_text(encoding="utf-8")
    registered = re.findall(r'"((?:src|port)/[^"]+\.c)"', source)
    expected = {p.relative_to(C4).as_posix() for p in (C4 / "src").glob("*.c")}
    expected.add("port/esp_idf/c4_esp_idf_port.c")
    expected.add("port/esp_idf/c4_esp_idf_certificate_store.c")
    expected.add("port/esp_idf/c4_esp_idf_outbox_store.c")
    expected.add("port/esp_idf/c4_esp_idf_startup.c")
    assert set(registered) == expected
    assert len(registered) == len(expected)
    assert all((C4 / p).is_file() for p in registered)
    assert 'INCLUDE_DIRS "include"' in source
    assert "REQUIRES mbedtls" in source
    assert "PRIV_REQUIRES esp_timer" in source
    assert "-fno-fast-math" in source
    assert "tests/stubs" not in source


def test_c4_idf_smoke_is_separate_from_device_projects():
    project = (EXAMPLE / "CMakeLists.txt").read_text(encoding="utf-8")
    main = (EXAMPLE / "main/CMakeLists.txt").read_text(encoding="utf-8")
    assert 'EXTRA_COMPONENT_DIRS "${CMAKE_CURRENT_LIST_DIR}/../.."' in project
    assert (EXAMPLE / "../..").resolve() == C4
    assert "REQUIRES c4_security" in main
    assert 'SRCS "smoke_main.c"' in main
    assert (EXAMPLE / "main/smoke_main.c").is_file()


def test_c4_idf_smoke_uses_committed_public_vector():
    fixture = json.loads((ROOT / "tests/fixtures/c4/packet_vectors.json").read_text())
    source = (EXAMPLE / "main/smoke_main.c").read_text(encoding="utf-8")
    section = source.split("vector_sha256[C4_SHA256_BYTES] = {", 1)[1].split("};", 1)[0]
    digest = bytes(int(value, 16) for value in re.findall(r"0x[0-9a-f]{2}", section))
    assert digest.hex() == fixture["payload_sha256"]
    assert f"length != {len(bytes.fromhex(fixture['canonical_hex']))}u" in source


@pytest.fixture(scope="module")
def idf_port_host(tmp_path_factory):
    return _build(
        _compiler(), tmp_path_factory.mktemp("c4_idf_port") / "port_host.exe",
        ("port/esp_idf/c4_esp_idf_port.c", "tests/native_idf_port_host.c"),
    )


@pytest.mark.parametrize("case", ["null", "negative", "zero", "floor", "limit", "successive"])
def test_c4_idf_monotonic_timer_port(idf_port_host, case):
    result = subprocess.run([str(idf_port_host), case], capture_output=True, text=True,
                            check=False)
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["PASS"]


@pytest.fixture(scope="module")
def idf_smoke_host(tmp_path_factory):
    gcc = _compiler()
    probe = subprocess.run(
        [gcc, "-E", "-x", "c", "-"],
        input="#include <psa/crypto.h>\n#include <mbedtls/x509_crt.h>\n",
        capture_output=True, text=True, check=False,
    )
    if probe.returncode:
        if "No such file" in probe.stderr:
            _unavailable("Mbed TLS and X.509 development headers required")
        pytest.fail(probe.stderr)
    sources = tuple(p.relative_to(C4).as_posix() for p in sorted((C4 / "src").glob("*.c")))
    return _build(
        gcc, tmp_path_factory.mktemp("c4_idf_smoke") / "smoke_host.exe",
        (*sources, "port/esp_idf/c4_esp_idf_port.c",
         "examples/idf_smoke/main/smoke_main.c", "tests/native_idf_smoke_host.c"),
        ("-lmbedx509", "-lmbedcrypto"),
    )


@pytest.mark.parametrize("case", ["smoke", "bad_clock"])
def test_c4_idf_smoke_on_native_host(idf_smoke_host, case):
    result = subprocess.run([str(idf_smoke_host), case], capture_output=True, text=True,
                            check=False)
    assert result.returncode == 0, f"Smoke stage: {result.returncode}\n{result.stderr}"
