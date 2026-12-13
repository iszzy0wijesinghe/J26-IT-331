"""Basic file-level checks that Admin and Customer share one UI foundation."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_shared_frontend_modules_are_used_by_both_applications():
    for role in ("admin", "customer"):
        html = (ROOT / "web" / role / "index.html").read_text(encoding="utf-8")
        assert "../shared/app.js" in html
        assert "../shared/styles.css" in html
        assert f'data-app="{role}"' in html


def test_framework_agnostic_frontend_is_not_a_live_interface():
    js = (ROOT / "web/shared/app.js").read_text(encoding="utf-8")
    assert "UNKNOWN is not LOW RISK" in js
    assert "NOT CONNECTED" in js
    assert "No real customer" in js or "no real accounts" in js.lower()
