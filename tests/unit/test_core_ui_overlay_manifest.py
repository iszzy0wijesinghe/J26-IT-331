"""Release-manifest safety checks, without freezing future developer edits.

The installer checks content SHA256 when applying the release. This unit test
must NOT recheck worktree hashes after installation: teams need to edit files
on their own branches without failing a historical starter checksum test.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_core_ui_release_manifest_is_safe_and_non_destructive():
    path = ROOT / "docs/development/CORE_UI_CHANGE_MANIFEST.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert doc["manifest_version"] == "1.0"
    assert doc["deletes"] == []
    assert len(doc["files"]) >= 50
    seen = set()
    for entry in doc["files"]:
        rel = Path(entry["path"])
        assert not rel.is_absolute()
        assert ".." not in rel.parts
        assert ".git" not in rel.parts
        assert entry["path"] not in seen
        seen.add(entry["path"])
        assert re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
        for older in entry["allowed_previous_sha256"]:
            assert re.fullmatch(r"[a-f0-9]{64}", older)
