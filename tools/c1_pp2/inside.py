"""One final controlled regression. No host network or database access."""

import json
import os
import subprocess
import sys
from pathlib import Path
from xml.etree import ElementTree


def main():
    root = Path("/input")
    if Path.cwd() != root or os.geteuid() != 10001 or sys.flags.optimize:
        raise SystemExit("Disposable runner only")
    repo = root / "combined"
    os.environ["C1_XGB_ARTIFACT_DIR"] = str(root)
    for name in (
        "RESULT_PG",
        "DISPOSABLE_PG",
        "COMPOSITION_PG",
        "HANDOFF_CONTRACT",
        "DOWNSTREAM_CONTRACTS",
    ):
        os.environ["C1_RUN_" + name] = "1"
    for k in ("DATABASE_URL", "C1_DISPOSABLE_PG_URL", "C1_CONFIRM_DISPOSABLE_PG"):
        os.environ.pop(k, None)
    items = [
        "test_c1_assessment_persistence_db.py::test_postgres_worker",
        "test_c1_handoff_postgres.py::test_native_worker_rollback_retry_and_dashboard",
        "test_pp2_capture.py::test_pp2_committed_export",
        "test_c1_core_handover_native.py::test_committed_handover_postgres",
        "test_c1_handoff_postgres.py::test_native_handoff_contract_without_database",
        "test_c1_runtime_composition_db.py::test_reviewed_c3_consumer",
        "test_c1_runtime_composition_db.py::test_reviewed_worker_and_c2_policy",
    ]
    tests = ["tests/integration/" + n for n in items]
    tests += [
        "tests/unit/test_c1_runtime_integration.py",
        "tests/unit/test_c1_context_provider.py",
        "tests/unit/test_c1_runtime_features.py",
    ]
    subprocess.run([sys.executable, "-B", "-m", "pip", "freeze"], check=True)
    rc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-v",
            "-s",
            "--tb=short",
            "--junitxml=/tmp/result.xml",
            *tests,
        ],
        cwd=repo,
    )
    cases = ElementTree.parse("/tmp/result.xml").findall(".//testcase")
    names = [c.get("name") for c in cases]
    if (
        rc.returncode
        or any(
            c.find(k) is not None
            for c in cases
            for k in ("error", "failure", "skipped")
        )
        or any(names.count(n.split("::")[1]) != 1 for n in items)
    ):
        raise SystemExit("Incomplete native gates")
    print("PP2_GATES " + json.dumps(names))
    print("PP2_DB " + Path("/tmp/committed.json").read_text(), flush=True)
    subprocess.run([sys.executable, "-B", "-u", "demo.py"], check=True)


if __name__ == "__main__":
    main()
