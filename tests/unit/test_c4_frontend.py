"""Contract tests for the C4-owned frontend modules (web/shared/c4/).

These tests verify naming conventions, ownership boundaries and that the
UI only consumes Core's existing read-only evidence endpoint — no
invented API fields, no browser-side security decisions.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
C4_DIR = REPO / "web" / "shared" / "c4"
API = REPO / "web" / "shared" / "api.js"
CONFIG = REPO / "web" / "shared" / "config.js"
APP = REPO / "web" / "shared" / "app.js"

C4_ROUTES = {
    "c4-overview", "c4-devices", "c4-certificates", "c4-integrity",
    "c4-replay", "c4-anomalies", "c4-quarantine", "c4-assessments",
    "c4-evidence", "c4-events",
}

# Evidence payload fields the UI is allowed to read (from
# components/c4_trust/evidence.py + apps/observability/publish.py).
ALLOWED_PAYLOAD_KEYS = {
    "mandatory_security_pass", "trust_label", "trust_score",
    "behavioural_score", "routing_outcome", "reason_codes",
    "model_version", "security_policy_version", "assessment_context",
    "security_event_category", "security_checks", "payload_sha256",
    "is_idempotent_duplicate", "is_recovery", "certificate_serial",
    "certificate_fingerprint", "data_provenance",
    # Non-C4 evidence fields used by shared pages (allowed passthrough):
    "credibility_label", "confidence", "state", "failure_type",
    "recommended_action", "evidence_codes", "backup_verification_used",
    "status", "recovery_provenance", "value", "unit",
}

FORBIDDEN_PATTERNS = [
    r"private_key", r"PRIVATE KEY", r"\.sign\(", r"ecdsa", r"verify\(",
    r"crypto\.", r"fetch\(", r"XMLHttpRequest", r"WebSocket",
    r"/api/v1/(?!bootstrap/evidence)", r"localStorage", r"sessionStorage",
]

# Shared dashboard utility classes the C4 stylesheet may reference as
# descendants (defined in Core-owned shared/styles.css, not redefined).
SHARED_CSS_ALLOWLIST = {
    "button", "panel", "metric", "data-table", "table-wrap", "notice",
    "pill", "empty-state", "muted", "page-content", "notice--amber",
    "evidence-toolbar", "evidence-filter", "evidence-select",
}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_c4_module_files_exist() -> None:
    for name in ("c4_security.js", "c4_security.css"):
        assert (C4_DIR / name).is_file(), f"missing {name}"
    # The C4 evidence helpers live inside the shared api.js (single file).
    api = _read(API)
    assert "C4 Security Management" in api
    assert "c4FetchEvidence" in api


def test_c4_routes_registered_in_config() -> None:
    config = _read(CONFIG)
    for route in C4_ROUTES:
        assert f"id: '{route}'" in config, f"{route} missing from ADMIN_PAGES"
        assert f"'{route}':" in config or f'"{route}":' in config, (
            f"{route} missing from PAGE_META"
        )
    assert "'C4 Security'" in config


def test_c4_routes_wired_in_app() -> None:
    app = _read(APP)
    assert "./c4/c4_security.js" in app
    for route in C4_ROUTES:
        assert f"'{route}'" in app, f"{route} not registered in renderers"


def test_c4_css_uses_prefix() -> None:
    css = re.sub(r"/\*.*?\*/", "", _read(C4_DIR / "c4_security.css"), flags=re.S)
    # Every rule's selector must be c4-* or only reference allowlisted
    # shared utility classes.
    for selector in re.findall(r"([^{}]+)\{", css):
        selector = selector.strip()
        if selector.startswith("@"):
            continue
        classes = re.findall(r"\.([\w-]+)", selector)
        non_c4 = [c for c in classes
                  if not c.startswith("c4-") and c not in SHARED_CSS_ALLOWLIST]
        assert not non_c4, f"selector {selector!r} uses non-c4 classes: {non_c4}"


def test_c4_js_naming_conventions() -> None:
    for path in (C4_DIR / "c4_security.js", API):
        src = _read(path)
        for fn in re.findall(r"export\s+(?:async\s+)?function\s+(\w+)", src):
            if fn.startswith("c4") or fn == "renderC4Route":
                continue
            # api.js legitimately exports shared getJson/endpoints.
            if path == API and fn in {"getJson"}:
                continue
            assert fn.startswith("c4"), f"{path.name}: export {fn} lacks c4 naming"


def test_c4_js_no_forbidden_capabilities() -> None:
    # c4_security.js must not fetch directly (uses api.js helpers) and must
    # contain no crypto/storage/trust logic. api.js is shared Core code —
    # its getJson legitimately wraps fetch; the C4 section only calls it.
    src = _read(C4_DIR / "c4_security.js")
    for pattern in FORBIDDEN_PATTERNS:
        assert not re.search(pattern, src, re.IGNORECASE), (
            f"c4_security.js: forbidden pattern {pattern!r} found"
        )
    api = _read(API)
    c4_section = api.split("C4 Security Management", 1)[1]
    assert "fetch(" not in c4_section
    assert "localStorage" not in c4_section and "sessionStorage" not in c4_section


def test_c4_js_only_reads_allowed_evidence_pages() -> None:
    api_src = _read(API)
    c4_section = api_src.split("C4 Security Management", 1)[1]
    # The only backend page names the C4 UI may request.
    for page in ("security", "c4", "security-alerts", "rejections"):
        assert f"'{page}'" in c4_section
    # No other evidence page identifiers may be constructed dynamically.
    assert "endpoints.evidence" in c4_section


def test_c4_ui_reads_only_known_payload_fields() -> None:
    src = _read(C4_DIR / "c4_security.js")
    used = set(re.findall(r"c4Payload\(\w+,\s*'([\w]+)'\)", src))
    used |= set(re.findall(r"c4HasReason\(\w+,\s*'([\w]+)'\)", src))
    # Reason-code prefixes are not payload keys; exclude REPLAY_/etc style.
    unknown = {k for k in used if k not in ALLOWED_PAYLOAD_KEYS
               and not k.isupper()}
    assert not unknown, f"UI reads payload fields not in evidence contract: {unknown}"


def test_existing_c4_evidence_pages_untouched() -> None:
    # The pre-existing Core evidence routes must remain wired to
    # renderEvidencePage (not replaced by C4 modules).
    app = _read(APP)
    assert "renderEvidencePage(route)" in app
    obs = _read(REPO / "web" / "shared" / "observability.js")
    for route in ("security", "c4", "security-alerts", "rejections"):
        assert route in obs


def test_c4_monitoring_api_client() -> None:
    api = _read(API)

    assert "async function c4FetchMonitoring" in api
    assert "/api/v1/c4/monitoring/summary?" in api
    assert "source === 'ALL'" in api
    assert "data.status !== 'AVAILABLE'" in api
    assert "data.source_origin !== source" in api


def test_c4_monitoring_overview_backend_fields() -> None:
    src = _read(C4_DIR / "c4_security.js")

    for field in (
        "s.total_events",
        "s.acceptance_percentage",
        "s.duplicate_events",
        "q.retry_pending",
        "q.operational_failed",
        "handover.c1_acknowledged",
        "handover.c1_pending",
        "registry.active_certificates",
        "registry.revoked_certificates",
    ):
        assert field in src


def test_c4_monitoring_has_safe_preview_fallback() -> None:
    src = _read(C4_DIR / "c4_security.js")

    assert "function c4IsLoopbackPreview()" in src
    assert "error.message !== 'Request failed (404)'" in src
    assert "Operational monitoring API is not mounted" in src
    assert "C4 monitoring unavailable" in src



def test_c4_enhanced_dashboard_renderers() -> None:
    src = _read(C4_DIR / "c4_security.js")

    for name in (
        "c4IngestionProtection",
        "c4ActivityTimeline",
        "c4BehavioralMonitoring",
        "c4SecurityVerification",
        "c4RegistryLifecycle",
        "c4RenderAlertExplorer",
    ):
        assert f"function {name}(" in src


def test_c4_dashboard_monitoring_sections_connected() -> None:
    src = _read(C4_DIR / "c4_security.js")

    for name in (
        "c4ActivityTimeline(data)",
        "c4BehavioralMonitoring(data)",
        "c4SecurityVerification(data)",
        "c4RegistryLifecycle(registry)",
    ):
        assert src.count(name) >= 1


def test_c4_alert_explorer_preserves_core_route() -> None:
    obs = _read(REPO / "web" / "shared" / "observability.js")
    app = _read(APP)

    assert "renderEvidencePage(route)" in app
    assert "c4RenderAlertExplorer(data.rows, alertFilters)" in obs
    assert "endpoints.evidence(route,filters)" in obs


def test_c4_alert_explorer_filter_controls() -> None:
    src = _read(C4_DIR / "c4_security.js")

    for label in (
        "Search device ID",
        "Search packet ID",
        "Routing outcome",
        "Security reason",
        "Clear alert filters",
        "Inspect security checks",
    ):
        assert label in src


def test_c4_alert_explorer_safe_empty_state() -> None:
    src = _read(C4_DIR / "c4_security.js")

    assert "Security alert evidence unavailable" in src
    assert "No matching security alerts" in src
    assert "This does not establish a safe state." in src
    assert "not all historical alerts" in src



# C4 filtered evidence visualization regression tests


def test_c4_workspace_charts_use_filtered_evidence() -> None:
    src = _read(C4_DIR / "c4_security.js")
    assert "c4WorkspaceVisuals(route, matches)" in src
    assert "c4WorkspaceVisuals('security-alerts', matches)" in src


def test_c4_detail_chart_renderers_exist() -> None:
    src = _read(C4_DIR / "c4_security.js")

    for renderer in (
        "c4ChartBars",
        "c4ChartStack",
        "c4ChartDeviceOutcomes",
        "c4ChartIntegrityChecks",
        "c4ChartBehavioralProbabilities",
        "c4WorkspaceVisuals",
    ):
        assert f"function {renderer}(" in src


def test_c4_detail_chart_styles_exist() -> None:
    css = _read(C4_DIR / "c4_security.css")

    for selector in (
        ".c4-detail-chart",
        ".c4-detail-chart-stack",
        ".c4-detail-chart-legend",
        ".c4-detail-chart-fill--green",
        ".c4-detail-chart-fill--amber",
        ".c4-detail-chart-fill--red",
        ".c4-detail-chart-fill--neutral",
    ):
        assert selector in css


def test_c4_certificate_serial_precision_guard() -> None:
    src = _read(C4_DIR / "c4_security.js")

    assert "Number.isSafeInteger(value)" in src
    assert "Exact serial unavailable (numeric encoding)" in src
    assert "Symbol('unidentified-certificate')" in src


def test_c4_behavioral_chart_excludes_ineligible_evidence() -> None:
    src = _read(C4_DIR / "c4_security.js")
    section = src.split(
        "function c4ChartBehavioralProbabilities(events) {", 1
    )[1].split("function c4WorkspaceVisuals(", 1)[0]

    assert "mandatory_security_pass" in section
    assert "is_idempotent_duplicate" in section
    assert "MODEL_UNAVAILABLE" in section
    assert "Number.isFinite(score)" in section
    assert "score < 0" in section
    assert "score > 1" in section
    assert "Math.min(9," in section


def test_c4_reason_chart_deduplicates_per_record() -> None:
    src = _read(C4_DIR / "c4_security.js")

    assert "new Set(getLabels(e))" in src
    assert "reason counts may overlap" in src
