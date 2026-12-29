"""Start the local C4 research backend and read-only UI proxy together.

Loads ``GEONEX_C4_RESEARCH_*`` settings from ``.env`` (the research API
reads ``os.environ`` directly, so the vars must be real environment
variables — this launcher bridges that gap), verifies they are present,
then runs:

    python -m components.c4_trust.research_api   -> http://127.0.0.1:8012
    python -m scripts.dev_c4_research_ui         -> http://127.0.0.1:8013

Open http://127.0.0.1:8013/web/admin/ for the C4 research UI. The proxy
forwards C4 monitoring/evidence routes to :8012 with the monitor token
and all other ``/api/v1/*`` routes to the Core bootstrap API on :8000
(start it separately with ``GEONEX_UI_PREVIEW_ENABLED=1`` if needed).

Dev-only: loopback interfaces, no authentication on the UI proxy.
Requires the local TimescaleDB container and an initialized
``c4_research_local`` schema (``python -m components.c4_trust.research_db``).
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_VARS = (
    "GEONEX_C4_RESEARCH_MODEL_DIR",
    "GEONEX_C4_RESEARCH_BUNDLE_SHA256",
    "GEONEX_C4_RESEARCH_INGEST_TOKEN",
    "GEONEX_C4_RESEARCH_MONITOR_TOKEN",
)

SERVICES = (
    ("c4-research-api", [sys.executable, "-m", "components.c4_trust.research_api"]),
    ("c4-research-ui", [sys.executable, "-m", "scripts.dev_c4_research_ui"]),
)


def load_env_file(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, '#' comments, optional quotes."""
    if not path.exists():
        return

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()

        if not line or line.startswith("#") or "=" not in line:
            continue

        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")

        if key and key not in os.environ:
            os.environ[key] = value


def validate() -> None:
    missing = [name for name in REQUIRED_VARS if not os.environ.get(name)]

    if missing:
        raise SystemExit(
            "Missing required environment variables: "
            + ", ".join(missing)
            + "\nSet them in .env (see .env.example) or the shell environment."
        )

    ingest = os.environ["GEONEX_C4_RESEARCH_INGEST_TOKEN"]
    monitor = os.environ["GEONEX_C4_RESEARCH_MONITOR_TOKEN"]

    if len(ingest) < 32 or len(monitor) < 32 or ingest == monitor:
        raise SystemExit(
            "GEONEX_C4_RESEARCH_INGEST_TOKEN and "
            "GEONEX_C4_RESEARCH_MONITOR_TOKEN must each be at least "
            "32 characters and different."
        )

    model_dir = Path(os.environ["GEONEX_C4_RESEARCH_MODEL_DIR"])

    if not model_dir.is_absolute():
        model_dir = ROOT / model_dir

    if not model_dir.is_dir():
        raise SystemExit(f"Model directory not found: {model_dir}")

    os.environ["GEONEX_C4_RESEARCH_MODEL_DIR"] = str(model_dir)


def main() -> None:
    load_env_file(ROOT / ".env")
    validate()

    processes = []

    try:
        for name, command in SERVICES:
            process = subprocess.Popen(
                command,
                cwd=ROOT,
                env=os.environ.copy(),
            )
            processes.append((name, process))
            print(f"started {name} (pid {process.pid})")

        print("C4 research UI: http://127.0.0.1:8013/web/admin/")
        print("C4 research API: http://127.0.0.1:8012")
        print("Press Ctrl+C to stop all services.")

        while True:
            for name, process in processes:
                code = process.poll()

                if code is not None:
                    raise SystemExit(
                        f"{name} exited unexpectedly "
                        f"(code {code}); stopping remaining services."
                    )

            time.sleep(1)

    except KeyboardInterrupt:
        pass

    finally:
        for _, process in processes:
            if process.poll() is None:
                process.terminate()

        for _, process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()


if __name__ == "__main__":
    main()
