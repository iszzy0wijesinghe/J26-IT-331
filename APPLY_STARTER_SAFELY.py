"""Safe, dry-run-by-default application of GeoNex starter overlay to a Git clone.

1. Unzip GeoNex_Main_Branch_Starter_Overlay_2026-12-07.zip to a NEW temp folder.
2. Run: python APPLY_STARTER_SAFELY.py --repo PATH_TO_GIT_CLONE
3. Read the plan. Run again with --apply on a CLEAN feature branch.

Never deletes files; refuses conflict with existing different content. Existing README
and .gitignore receive only their dated new append sections, without overwriting
other changes present in a newer Git clone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path


def planned_changes(overlay: Path, repo: Path) -> tuple[list, list]:
    changes = []
    conflicts = []
    manifest_path = overlay / "docs/development/STARTER_CHANGE_MANIFEST.json"
    if not manifest_path.is_file():
        raise SystemExit("Not a GeoNex overlay: change manifest is missing")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected = {entry["path"]: entry["sha256"] for entry in manifest["files"]}
    paths = sorted(set(expected) | {"docs/development/STARTER_CHANGE_MANIFEST.json"})
    for rel_string in paths:
        rel = Path(rel_string)
        if rel.is_absolute() or ".." in rel.parts:
            raise SystemExit(f"Unsafe overlay path: {rel_string}")
        src = overlay / rel
        if not src.is_file():
            raise SystemExit(f"Missing file listed in starter manifest: {rel}")
        if rel_string in expected and hashlib.sha256(src.read_bytes()).hexdigest() != expected[rel_string]:
            raise SystemExit(f"Starter file checksum mismatch: {rel}")
        if src.name == "APPLY_STARTER_SAFELY.py":
            # The bootstrap script is distributed outside runtime source.
            continue
        dst = repo / rel
        if rel.as_posix() in {"README.md", ".gitignore"}:
            marker = (
                "## Development kickoff and concurrent branches (December 2026)"
                if rel.name == "README.md"
                else "# Research-data and application build artifacts (added 2026-12-07)"
            )
            content = src.read_text(encoding="utf-8")
            if marker not in content:
                conflicts.append(f"missing expected append marker: {rel}")
                continue
            section = content[content.index(marker):].rstrip() + "\n"
            if rel.name == ".gitignore":
                section = "# -------------------------------------------------------------------\n" + section
            current = dst.read_text(encoding="utf-8") if dst.exists() else ""
            if marker not in current:
                changes.append(("APPEND", src, dst, section))
            else:
                changes.append(("SKIP", src, dst, None))
        elif dst.exists():
            if dst.read_bytes() == src.read_bytes():
                changes.append(("SKIP", src, dst, None))
            else:
                conflicts.append(f"DIFFERENT CONTENT, refusing overwrite: {rel}")
        else:
            changes.append(("ADD", src, dst, None))
    return changes, conflicts


def is_git_clean(repo: Path) -> bool:
    try:
        cp = subprocess.run(
            ["git", "status", "--porcelain"], cwd=repo, check=True,
            capture_output=True, text=True,
        )
        return not cp.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True, help="Actual Git clone")
    parser.add_argument("--overlay", type=Path, help="Overlay directory; defaults to script directory")
    parser.add_argument("--apply", action="store_true", help="Perform safe planned changes")
    parser.add_argument("--allow-dirty", action="store_true", help="Expert override for dirty clone")
    args = parser.parse_args()
    overlay = (args.overlay or Path(__file__).resolve().parent).resolve()
    repo = args.repo.resolve()
    if repo == overlay:
        parser.error("Overlay directory and Git repository must be different")
    if not repo.is_dir():
        parser.error(f"Repository directory not found: {repo}")
    changes, conflicts = planned_changes(overlay, repo)
    for action, src, dest, _ in changes:
        print(f"{action:6} {dest.relative_to(repo)}")
    for message in conflicts:
        print("CONFLICT", message)
    print(f"Summary: {len(changes)} reviewed paths, {len(conflicts)} conflicts")
    if conflicts:
        raise SystemExit("No files changed. Review conflicts and resolve manually.")
    if not args.apply:
        print("DRY RUN ONLY. Rerun with --apply after creating a fresh feature branch.")
        return
    if not args.allow_dirty and not is_git_clean(repo):
        raise SystemExit("Refusing dirty/non-Git checkout; use fresh clean branch first")
    for action, src, dst, section in changes:
        if action == "SKIP":
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if action == "ADD":
            # prevent TOCTOU accidental overwrite
            with dst.open("xb") as handle:
                handle.write(src.read_bytes())
        elif action == "APPEND":
            existing = dst.read_text(encoding="utf-8") if dst.exists() else ""
            dst.write_text(existing.rstrip() + "\n\n" + section, encoding="utf-8")
    print("Done. Review with: git status --short; git diff --check; pytest")


if __name__ == "__main__":
    main()
