"""Apply the GeoNex Core UI + concurrent-development starter without deleting user code.

Default mode is a dry run. The ZIP must be extracted OUTSIDE the target Git clone.
Refuses overwriting any file whose content is not the original verified baseline
or the reviewed earlier starter content. Apply only to a clean feature branch.

Usage (PowerShell):
    py -3.12 C:\\temp\\geonex-overlay\\CORE_UI_APPLY_SAFELY.py --repo C:\\code\\J26-IT-331
    py -3.12 C:\\temp\\geonex-overlay\\CORE_UI_APPLY_SAFELY.py --repo C:\\code\\J26-IT-331 --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

MANIFEST = Path("docs/development/CORE_UI_CHANGE_MANIFEST.json")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def repo_branch_and_clean(repo: Path) -> tuple[str, bool]:
    try:
        branch = subprocess.check_output(
            ["git", "branch", "--show-current"], cwd=repo, text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=repo, text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
        return branch, status == ""
    except (OSError, subprocess.CalledProcessError):
        return "", False


def audit(overlay: Path, repo: Path) -> tuple[list[tuple[str, Path, Path]], list[str]]:
    data = json.loads((overlay / MANIFEST).read_text(encoding="utf-8"))
    if data.get("manifest_version") != "1.0" or data.get("deletes") != []:
        raise SystemExit("Invalid or destructive Core UI manifest")
    entries = data.get("files", [])
    if not isinstance(entries, list) or not entries:
        raise SystemExit("Empty or invalid manifest")
    actions = []
    conflicts = []
    seen = set()
    for entry in entries:
        relative = Path(entry["path"])
        rel_text = relative.as_posix()
        if (relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts
                or rel_text in seen):
            raise SystemExit(f"Unsafe/duplicate manifest entry: {rel_text}")
        seen.add(rel_text)
        source = overlay / relative
        dest = repo / relative
        if not source.is_file():
            raise SystemExit(f"Missing source: {rel_text}")
        actual = sha256(source)
        if actual != entry.get("sha256"):
            raise SystemExit(f"Overlay checksum mismatch: {rel_text}")
        if dest.is_symlink() or not dest.resolve().is_relative_to(repo):
            conflicts.append(f"Symlink/unsafe destination: {rel_text}")
            continue
        if not dest.exists():
            actions.append(("ADD", source, dest))
        elif not dest.is_file():
            conflicts.append(f"Not a file: {rel_text}")
        elif sha256(dest) == actual:
            actions.append(("SKIP", source, dest))
        elif sha256(dest) in entry.get("allowed_previous_sha256", []):
            actions.append(("REPLACE_VERIFIED_BASELINE", source, dest))
        else:
            conflicts.append(f"Existing file differs from known baseline: {rel_text}")
    # The manifest is also copied into the target repo and never overwritten unverified.
    manifest_dst = repo / MANIFEST
    if manifest_dst.is_symlink():
        conflicts.append(f"Symlink destination: {MANIFEST}")
    elif not manifest_dst.exists():
        actions.append(("ADD", overlay / MANIFEST, manifest_dst))
    elif manifest_dst.read_bytes() == (overlay / MANIFEST).read_bytes():
        actions.append(("SKIP", overlay / MANIFEST, manifest_dst))
    else:
        conflicts.append(f"Existing file differs from known manifest: {MANIFEST}")
    return actions, conflicts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="Path to clean Git clone")
    parser.add_argument("--overlay", type=Path, default=None, help="ZIP extraction path")
    parser.add_argument("--apply", action="store_true", help="Write changes (dry-run by default)")
    args = parser.parse_args()
    overlay = (args.overlay or Path(__file__).parent).resolve()
    repo = args.repo.resolve()
    if overlay == repo or not repo.is_dir() or not (overlay / MANIFEST).is_file():
        parser.error("Use an extracted overlay folder OUTSIDE an existing repository")
    actions, conflicts = audit(overlay, repo)
    for action, _, destination in actions:
        print(f"{action:<25} {destination.relative_to(repo)}")
    for conflict in conflicts:
        print("CONFLICT:", conflict)
    print(f"Audited {len(actions)} paths; {len(conflicts)} conflicts; NO DELETIONS")
    if conflicts:
        raise SystemExit("Refusing to modify repository. Resolve conflicts manually.")
    if not args.apply:
        print("DRY RUN. Inspect changes and then rerun with --apply on a clean feature branch.")
        return
    branch, clean = repo_branch_and_clean(repo)
    if not clean or branch in {"", "main", "master", "HEAD"}:
        raise SystemExit(
            "Refusing --apply: require a clean named feature branch (not main/master)."
        )
    for action, source, destination in actions:
        if action == "SKIP":
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        if action == "ADD":
            with destination.open("xb") as stream:
                stream.write(source.read_bytes())
        elif action == "REPLACE_VERIFIED_BASELINE":
            fd, temporary = tempfile.mkstemp(prefix=".gn-update-", dir=destination.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(source.read_bytes())
                os.replace(temporary, destination)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
    print("Applied reviewed, checksum-verified changes. Review 'git status --short'.")
    print("Then run tests and open a Core PR; no remote branches or commits were created.")


if __name__ == "__main__":
    main()
