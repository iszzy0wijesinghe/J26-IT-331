"""Read-only pinned cross-branch fixture exporter for C1.7.18."""

import csv
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path, PurePosixPath

PINS = {
    "C1_V2": ("a39c869899b90c17ca8e4c85a0054f6ad23fc1b7", "c1_credibility"),
    "C2_V2": ("c55aafd10da56c8bf0a84af6fd6710765d9e8980", "c2_diagnostics"),
    "C3_V2": ("00283d4741704b3e9f5ca2754a65961a15507df6", "c3_forecasting"),
    "C4_V2": ("3faa21507c3f0cc3092c191206f8f94d80f21a88", "c4_trust"),
}

REQUIRED = (
    "components/c3_forecasting/golden_reader.py",
    "components/c4_trust/c1_handoff.py",
    "components/c4_trust/postgres_accepted.py",
    "components/c2_diagnostics/recovery_policy.py",
    "components/c2_diagnostics/diagnosis.py",
    "tests/integration/test_c1_runtime_composition_db.py",
    "tests/integration/test_c1_core_handover_native.py",
    "tests/integration/test_c1_handoff_postgres.py",
    "tests/integration/test_c1_assessment_persistence_db.py",
)


def require(ok, why):
    if not ok:
        raise SystemExit(why)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def git(repo, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", str(repo), *args],
        env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"),
    )


def files(repo, rev):
    result = {}
    for line in git(repo, "ls-tree", "-r", "-z", rev).split(b"\0"):
        if not line:
            continue
        info, raw = line.split(b"\t", 1)
        mode, kind, oid = info.decode().split()
        name = raw.decode("utf8")
        if kind == "blob" and mode in ("100644", "100755"):
            result[name] = oid
    return result


def wanted(name, component, base):
    p = PurePosixPath(name)
    if not p.parts or p.is_absolute() or ".." in p.parts or ":" in name or "\\" in name:
        return False
    if name in {
        "pyproject.toml",
        "pytest.ini",
        "setup.cfg",
        "conftest.py",
        "components/__init__.py",
    }:
        return base
    if p.suffix not in (".py", ".json", ".toml", ".yaml", ".yml", ".ini", ".sql"):
        return False
    return name.startswith("components/" + component + "/") or (
        base and p.parts[0] in {"apps", "database", "shared", "tests"}
    )


def stage(repo, out):
    trees = {}
    for key, (rev, _) in PINS.items():
        try:
            trees[key] = files(repo, rev)
        except subprocess.CalledProcessError:
            raise SystemExit(
                f"Missing pinned object for {key}: {rev}. Fetch this revision only, then retry."
            )
    base = trees["C1_V2"]
    selected = {}
    diffs = {}
    for key, (_, component) in PINS.items():
        tree = trees[key]
        diffs[key] = sorted(
            n
            for n in set(base) | set(tree)
            if n.startswith(
                (
                    "shared/contracts/",
                    "shared/enums",
                    "apps/observability/",
                    "database/models",
                )
            )
            and n.endswith(".py")
            and base.get(n) != tree.get(n)
        )
        for n, oid in tree.items():
            if wanted(n, component, key == "C1_V2"):
                require(n.casefold() not in selected, "Path collision: " + n)
                selected[n.casefold()] = (n, oid)
    require(
        all(n.casefold() in selected for n in REQUIRED),
        "Required source missing in pinned revisions",
    )
    dest = out / "combined"
    dest.mkdir()
    # Binary batch reads preserve Git bytes and never apply checkout filters.
    pairs = sorted(selected.values())
    with tempfile.TemporaryFile(dir=out) as request:
        for _, oid in pairs:
            request.write((oid + "\n").encode())
        request.seek(0)
        with subprocess.Popen(
            ["git", "--no-optional-locks", "-C", str(repo), "cat-file", "--batch"],
            stdin=request,
            stdout=subprocess.PIPE,
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"),
        ) as proc:
            try:
                for n, oid in pairs:
                    header = proc.stdout.readline().split()
                    require(header[:2] == [oid.encode(), b"blob"], "Missing blob: " + n)
                    size = int(header[2])
                    b = proc.stdout.read(size)
                    require(
                        len(b) == size and proc.stdout.read(1) == b"\n",
                        "Short read: " + n,
                    )
                    path = dest / n
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with path.open("xb") as f:
                        f.write(b)
            except BaseException:
                proc.kill()
                raise
        require(proc.returncode == 0, "Git export failed")
    (out / "sources.json").write_text(
        json.dumps(
            dict(pins=PINS, shared_differences=diffs, blobs=dict(pairs)), indent=2
        )
    )
    print(
        "Shared paths differing from C1 (C1 versions retained):",
        json.dumps(diffs),
        flush=True,
    )
    return dest


OLD = "2a2699f49141903cec0f1ad75c2e8aaeb2b2b48f"
V = "c1_xgboost_v2_realistic"
HASH = {
    V + ".json": "4e14f3a30e85534477d64a996d397eb0043e835ec35efa85831644a108a24508",
    V
    + "_manifest.json": "b2300975e3c7ec3079207e01a7b8390cc24ee79a82f62701dba746d6e12ea322",
}


def artifacts(old, out):
    for name, digest in HASH.items():
        raw = subprocess.check_output(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(old),
                "cat-file",
                "blob",
                OLD + ":models/c1/" + name,
            ]
        )
        require(
            hashlib.sha256(raw).hexdigest() == digest, "Unexpected Git blob: " + name
        )
        with (out / name).open("xb") as f:
            f.write(raw)
        print(name, len(raw), digest, flush=True)


DOCKER = """FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libpq5 libicu72 libxml2 libxslt1.1 liblz4-1 libzstd1 && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/deps.txt
RUN python -m pip install --no-cache-dir -r /tmp/deps.txt && python -m pip check
RUN useradd -m -u 10001 tester
USER 10001:10001
ENV HOME=/tmp TMPDIR=/tmp OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
WORKDIR /input
ENTRYPOINT ["python","-B","-u","inside.py"]
"""
DEPS = """pytest==8.4.2
SQLAlchemy==2.1.10
psycopg[binary]==3.3.10
pgserver==0.1.4
xgboost-cpu==3.4.1
numpy==2.5.4
scipy==1.18.1
pandas==3.0.6
scikit-learn==1.9.1
pydantic==2.14.4
pydantic-settings==2.16.4
"""


def check(ok, msg):
    if not ok:
        raise SystemExit(msg)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(out):
    ctx = subprocess.check_output(["docker", "context", "show"], text=True).strip()
    check(
        ctx in ("desktop-linux", "default") and not os.getenv("DOCKER_HOST"),
        "Use local Docker Desktop context",
    )

    def docker(*args, **kwargs):
        return subprocess.run(["docker", "--context", ctx, *args], check=True, **kwargs)

    endpoint = docker(
        "context",
        "inspect",
        ctx,
        "--format",
        "{{.Endpoints.docker.Host}}",
        capture_output=True,
        text=True,
    ).stdout.strip()
    check(endpoint.startswith("npipe://"), "Local Windows named pipe required")
    check(
        docker(
            "info", "--format", "{{.OSType}}", capture_output=True, text=True
        ).stdout.strip()
        == "linux",
        "Linux engine required",
    )
    tag = "geonex-c1718:" + uuid.uuid4().hex
    print("Unique image", tag, flush=True)
    (out / "image.txt").write_text(tag)
    build = out / "build"
    build.mkdir()
    (build / "Dockerfile").write_text(DOCKER, encoding="ascii")
    (build / "requirements.txt").write_text(DEPS, encoding="ascii")
    docker("build", "--tag", tag, str(build))
    try:
        with (out / "postgres.log").open("wb") as log:
            proc = subprocess.Popen(
                [
                    "docker",
                    "--context",
                    ctx,
                    "run",
                    "--rm",
                    "--network=none",
                    "--read-only",
                    "--tmpfs",
                    "/tmp:rw,exec,nosuid,nodev,size=1024m,mode=1777",
                    "--memory=3g",
                    "--cpus=2",
                    "--security-opt=no-new-privileges",
                    "--cap-drop=ALL",
                    "--mount",
                    "type=bind,source="
                    + str(out / "input")
                    + ",target=/input,readonly",
                    tag,
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            for line in proc.stdout:
                log.write(line)
                print(line.decode(errors="replace").rstrip(), flush=True)
            check(proc.wait() == 0, "STOP: inspect postgres.log")
    finally:
        docker("image", "rm", tag)


KIT = Path(__file__).resolve().parent
HEAD = PINS["C1_V2"][0]
PARENT = "7a36cfaaf96ecd8b5bf927ca8245ff0b1a5ec9c5"
DESK = Path.home() / "Desktop"
REPO = DESK / "J26-IT-331-C1-V2"
PAST = DESK / "J26-IT-331"
EVIDENCE = DESK / "GeoNex_C1_Research_Evidence"
FILES = (
    "binding.py",
    "capture.py",
    "demo.py",
    "inside.py",
    "test_pp2.py",
    "verify.py",
    "README.md",
)
REL = "tools/c1_pp2"


def require_checkpoint():
    require(
        sys.version_info[:2] == (3, 12) and not sys.flags.optimize,
        "CPython 3.12 required",
    )
    require(git(REPO, "branch", "--show-current").strip() == b"C1_V2", "branch")
    for repo, h in [(REPO, HEAD), (PAST, OLD)]:
        require(
            git(repo, "rev-parse", "HEAD").decode().strip() == h,
            "HEAD mismatch " + str(repo),
        )
        require(
            not git(repo, "status", "--porcelain", "--untracked-files=all"),
            "dirty " + str(repo),
        )
    require(
        git(REPO, "rev-parse", "HEAD^").decode().strip() == PARENT,
        "Commit 19 parent mismatch",
    )
    require(
        git(REPO, "ls-remote", "--exit-code", "origin", "refs/heads/C1_V2")
        .split()[0]
        .decode()
        == HEAD,
        "remote moved",
    )
    return git(REPO, "log", "-2", "--format=%H %P %s").decode("utf8", "replace")


def inventory(repo, out):
    index = {}
    for rev in [HEAD, OLD, PINS["C4_V2"][0], PINS["C3_V2"][0]]:
        for name, oid in files(PAST if rev == OLD else repo, rev).items():
            if not name.endswith((".md", ".json", ".yaml", ".yml", ".py", ".toml")):
                continue
            if not re.search(
                "sensor_registry|topology_registry|hardware|sampling_policy|firmware/.*/SENSOR_TELEMETRY|shared/contracts/(telemetry|decision)|c1_handoff|/c1.*md|calibration.*md",
                name,
                re.I,
            ):
                continue
            index[rev + "/" + name] = oid
    (out / "registry_inventory.json").write_text(json.dumps(index, indent=2))
    # Keep review excerpts local. No automatic inference of approved parameters.
    with (out / "hardware_local.txt").open("x", encoding="utf8") as f:
        for key, oid in index.items():
            owner = PAST if key.startswith(OLD + "/") else repo
            if int(git(owner, "cat-file", "-s", oid)) > 500000:
                continue
            print(key, file=f)
            for line in (
                git(owner, "cat-file", "blob", oid)
                .decode("utf8", "replace")
                .splitlines()
            ):
                if re.search(
                    "VWC|moisture|rainfall|raingauge|battery_voltage|calibration_version|interval_seconds|sensor_instance_id",
                    line,
                    re.I,
                ) and not re.search(
                    "password|token|secret|credential|private_key", line, re.I
                ):
                    print(line[:300], file=f)


def export(out):
    log = (
        (out / "postgres.log").read_text(encoding="utf8", errors="replace").splitlines()
    )

    def record(prefix):
        matches = [v[len(prefix) :] for v in log if v.startswith(prefix)]
        require(len(matches) == 1, prefix)
        return json.loads(matches[0])

    demo = record("PP2_JSON ")
    docs = record("PP2_DB ")
    gates = record("PP2_GATES ")
    rows = demo["cases"]
    require(len(docs) == 2 and len(rows) == 21 and len(gates) >= 7, "incomplete export")
    require(demo["model"]["model_sha256"] == HASH[V + ".json"], "model")
    require(
        len({r["case"] for r in rows}) == 21 and sum(r["ready"] for r in rows) == 9,
        "scenario coverage",
    )
    (out / "committed_simulated.json").write_text(json.dumps(docs, indent=2))
    (out / "cases.json").write_text(json.dumps(demo, indent=2))
    (out / "gates.json").write_text(json.dumps(gates, indent=2))
    page = [
        """<!doctype html><meta charset="UTF-8"><title>GeoNex · C1 PP2</title>
<style>body{font:16px system-ui;color:#132d38;background:#f3f7f6;margin:5%}section{background:white;padding:2rem;border-radius:16px;margin:1rem 0}small{letter-spacing:.1em;color:#116757}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:.55rem;border-bottom:1px solid #ddd}meter{width:75px}h1{font-size:2.1rem}</style>
<small>GEONEX / PP2 / SIMULATED TELEMETRY</small><h1>Sensor credibility · frozen V2</h1>
<p>Controlled software verification only. No field accuracy, Golden publication or warning authority.</p>
<section><h2>Committed PostgreSQL decisions</h2>"""
    ]
    for d in docs:
        a = d["assessment"]
        require(
            d["trace"]["source_origin"] == "SIMULATED"
            and d["model"]["model_sha256"] == HASH[V + ".json"],
            "DB provenance",
        )
        page.append(
            "<p>"
            + html.escape(str(a["credibility_label"]))
            + " · "
            + html.escape(d["observation_id"])
            + " · confidence "
            + format(a["confidence"], ".3f")
            + "</p>"
        )
    classes = ["CLEAN", "ANOMALY", "VALID_EVENT"]
    page.append(
        "</section><section><h2>Independent shadow scenarios</h2><table><tr><th>Case</th><th>Context</th><th>Output or reason</th><th>Clean</th><th>Anomaly</th><th>Event</th></tr>"
    )
    with (out / "shadow.csv").open("x", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "scenario",
                "origin",
                "ready",
                "context",
                "label",
                "reasons",
                "confidence",
                "diagnostic_non_anomaly_mass",
                *classes,
            ]
        )
        for r in rows:
            probs = r.get("probabilities", {})
            require(bool(probs) == r["ready"], "invalid abstention")
            if probs:
                require(
                    set(probs) == set(classes)
                    and abs(sum(probs.values()) - 1) < 1e-6
                    and all(0 <= v <= 1 for v in probs.values())
                    and probs[r["label"]] == max(probs.values()) == r["confidence"],
                    "invalid output",
                )
            why = ", ".join(r["reasons"])
            writer.writerow(
                [
                    r["case"],
                    r["origin"],
                    r["ready"],
                    r["status"],
                    r.get("label"),
                    why,
                    r.get("confidence"),
                    r.get("diagnostic_non_anomaly_mass"),
                    *[probs.get(k) for k in classes],
                ]
            )
            page.append(
                "<tr>"
                + "".join(
                    "<td>" + html.escape(x) + "</td>"
                    for x in [r["case"], r["status"], r.get("label", why)]
                )
                + "".join(
                    f'<td><meter value="{probs[k]}"></meter> {probs[k]:.3f}</td>'
                    if probs
                    else "<td>—</td>"
                    for k in classes
                )
                + "</tr>"
            )
    page.append(
        "</table></section><p>Stress cases are unlabeled. Inspect every output, including unexpected classifications. No probability is a landslide probability.</p>"
    )
    (out / "demo.html").write_text("".join(page), encoding="utf8")


def publish(out, proof):
    wanted_paths = [REL + "/" + n for n in FILES]
    require(git(REPO, "branch", "--show-current").strip() == b"C1_V2", "branch")
    require(git(REPO, "rev-parse", "HEAD").decode().strip() == HEAD, "head moved")
    require(
        git(REPO, "ls-remote", "--exit-code", "origin", "refs/heads/C1_V2")
        .split()[0]
        .decode()
        == HEAD,
        "remote moved",
    )
    require(
        not git(PAST, "status", "--porcelain")
        and git(PAST, "rev-parse", "HEAD").decode().strip() == OLD,
        "historical changed",
    )
    tree = (out / "reviewed_tree.txt").read_bytes().strip()
    require(tree == git(REPO, "write-tree").strip(), "index changed")
    require(
        sorted(git(REPO, "diff", "--cached", "--name-only").decode().splitlines())
        == sorted(wanted_paths),
        "scope",
    )
    require(
        not git(REPO, "diff", "--name-only")
        and not git(REPO, "ls-files", "--others", "--exclude-standard"),
        "other edits",
    )
    git(REPO, "diff", "--cached", "--check")
    print(
        git(
            REPO,
            "commit",
            "-m",
            "test(c1): add PP2 shadow validation and frozen V2 demonstration",
            "--",
            *wanted_paths,
        ).decode()
    )
    new = git(REPO, "rev-parse", "HEAD").strip()
    require(
        git(REPO, "rev-parse", "HEAD^").decode().strip() == HEAD
        and git(REPO, "rev-parse", "HEAD^{tree}").strip() == tree
        and not git(REPO, "status", "--porcelain"),
        "post-commit check",
    )
    git(REPO, "push", "origin", "HEAD:refs/heads/C1_V2")
    require(
        git(REPO, "ls-remote", "--exit-code", "origin", "refs/heads/C1_V2").split()[0]
        == new,
        "push unverified",
    )
    require(
        not git(REPO, "status", "--porcelain")
        and not git(PAST, "status", "--porcelain"),
        "dirty",
    )
    (out / "commit21.txt").write_text(
        git(REPO, "log", "-1", "--stat").decode()
        + "\nVerified remote "
        + new.decode()
        + "\nEvidence "
        + proof["archive"]
    )
    print("Published", new.decode())


def main():
    require(
        len(sys.argv) == 2 and sys.argv[1] in ("verify", "stage", "publish"),
        "verify, stage or publish",
    )
    out = KIT.parent
    require(
        out.parent.resolve() == EVIDENCE.resolve()
        and out.name.startswith("C1_7_18_")
        and KIT.name == "kit",
        "use runbook",
    )
    checkpoint = require_checkpoint() if sys.argv[1] != "publish" else None
    checks = {n: sha(KIT / n) for n in FILES}
    if sys.argv[1] in ("stage", "publish"):
        proof = json.loads((out / "passed.json").read_text())
        require(
            proof["code"] == checks
            and proof["head"] == HEAD
            and proof["archive"] == sha(out / "PP2_review.zip"),
            "proof mismatch",
        )
        if sys.argv[1] == "publish":
            return publish(out, proof)
        folder = REPO / REL
        require(
            not folder.exists()
            and not folder.parent.is_symlink()
            and folder.resolve().is_relative_to(REPO.resolve()),
            "unsafe destination",
        )
        folder.mkdir()
        for n in FILES:
            shutil.copyfile(KIT / n, folder / n)
        paths = [REL + "/" + n for n in FILES]
        git(REPO, "add", "--", *paths)
        require(
            sorted(git(REPO, "diff", "--cached", "--name-only").decode().splitlines())
            == sorted(paths),
            "scope",
        )
        git(REPO, "diff", "--cached", "--check")
        (out / "reviewed_tree.txt").write_bytes(git(REPO, "write-tree").strip())
        print("Staged only. Inspect the complete diff.")
        return
    require(
        not (out / "input").exists() and not (out / "passed.json").exists(),
        "fresh workspace required",
    )
    (out / "checkpoint.txt").write_text(checkpoint, encoding="utf8")
    with (out / "tests.log").open("xb") as log:
        rc = subprocess.run(
            [sys.executable, "-B", "test_pp2.py", "-v"],
            cwd=KIT,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    print((out / "tests.log").read_text())
    rc.check_returncode()
    mirror = REPO
    pins = list(PINS.values())
    if not all(
        subprocess.run(
            [
                "git",
                "--no-optional-locks",
                "-C",
                str(REPO),
                "cat-file",
                "-e",
                h + "^{commit}",
            ],
            env=dict(os.environ, GIT_NO_LAZY_FETCH="1"),
        ).returncode
        == 0
        for h, _ in pins
    ):
        mirror = out / "history.git"
        url = git(REPO, "remote", "get-url", "origin").decode().strip()
        subprocess.run(["git", "clone", "--bare", "--", url, str(mirror)], check=True)
    dest = out / "input"
    dest.mkdir()
    repo = stage(mirror, dest)
    sources = json.loads((dest / "sources.json").read_text())
    shutil.copyfile(dest / "sources.json", out / "sources.json")
    require(
        not any(sources["shared_differences"].values()),
        "Review shared differences before combining",
    )
    inventory(mirror, out)
    artifacts(PAST, dest)
    for name in ("demo.py", "binding.py", "inside.py"):
        shutil.copyfile(KIT / name, dest / name)
    test = repo / "tests/integration/test_pp2_capture.py"
    require(not test.exists(), "capture collision")
    shutil.copyfile(KIT / "capture.py", test)
    require(not os.getenv("DOCKER_CONTEXT"), "Remove Docker overrides before starting")
    run(out)
    export(out)
    require_checkpoint()
    (out / "code.json").write_text(json.dumps(checks, indent=2))
    keep = [
        "checkpoint.txt",
        "sources.json",
        "registry_inventory.json",
        "tests.log",
        "postgres.log",
        "committed_simulated.json",
        "cases.json",
        "gates.json",
        "shadow.csv",
        "demo.html",
        "code.json",
    ]
    with zipfile.ZipFile(out / "PP2_review.zip", "x", zipfile.ZIP_DEFLATED) as z:
        for n in keep:
            z.write(out / n, n)
        z.writestr(
            "SHA256SUMS.txt", "".join(sha(out / n) + "  " + n + "\n" for n in keep)
        )
    proof = dict(head=HEAD, code=checks, archive=sha(out / "PP2_review.zip"))
    (out / "passed.json").write_text(json.dumps(proof, indent=2))
    print("Controlled PP2 gates passed", out, proof["archive"])


if __name__ == "__main__":
    main()
