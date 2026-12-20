// C4 Security Management — component-owned frontend modules.
// All content is rendered from Core's read-only evidence API
// (/api/v1/bootstrap/evidence/{page}). No trust decisions, certificate
// verification or replay logic exist in the browser; every value shown
// is a stored backend assessment field. Missing/unavailable data is
// shown explicitly, never fabricated.
import {
  C4_EVIDENCE_PAGES,
  C4_FILTER_DEFAULTS,
  c4FetchEvidence,
  c4FetchMonitoring,
  c4Payload,
  c4ReasonList,
  c4HasReason,
  c4IsQuarantine,
  c4IsReject,
  c4IsAccept,
  c4DeviceId,
  c4ZoneId,
  c4FmtTime,
  c4FmtScore,
  c4FmtCount,
} from '../api.js';

const C4_CSS_HREF = '../shared/c4/c4_security.css';
let c4CssLoaded = false;
function c4EnsureCss() {
  if (c4CssLoaded || typeof document === 'undefined') return;
  c4CssLoaded = true;
  const link = document.createElement('link');
  link.rel = 'stylesheet';
  link.href = C4_CSS_HREF;
  document.head.append(link);
}

// --- DOM helpers (c4- prefixed classes only) --------------------------------

function h(tag, cls = '', ...children) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined) continue;
    n.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return n;
}

function c4Panel(title, subtitle, ...children) {
  return h('section', 'panel c4-panel', h('h2', '', title),
    subtitle ? h('p', 'muted', subtitle) : null, ...children);
}

function c4Note(text, style = '') {
  return h('div', `notice c4-note ${style}`, text);
}

function c4Empty(title, detail) {
  return h('div', 'empty-state c4-empty', h('h3', '', title), h('p', 'muted', detail));
}

function c4Metric(title, value, detail) {
  return h('div', 'metric c4-metric', h('span', '', title),
    h('strong', '', value), h('small', '', detail));
}

function c4Badge(label, kind = 'neutral') {
  return h('span', `pill c4-badge c4-badge--${kind}`, label);
}

function c4Table(headers, rows) {
  if (!rows.length) {
    return c4Empty('No stored C4 records for these filters',
      'This is not a safe-state indication. C4 evidence appears only after the backend publishes assessments.');
  }
  const t = h('table', 'data-table c4-table');
  const head = h('thead');
  head.append(h('tr', '', headers.map(x => h('th', '', x))));
  const body = h('tbody');
  for (const row of rows) body.append(h('tr', '', row.map(x => h('td', '', x === null || x === undefined ? '—' : String(x)))));
  t.append(head, body);
  return h('div', 'table-wrap c4-table-wrap', t);
}

function c4OutcomeBadge(event) {
  const outcome = c4Payload(event, 'routing_outcome') || 'NOT_ASSESSED';
  const kind = outcome === 'ACCEPT' ? 'green' : outcome === 'QUARANTINE' ? 'amber' : outcome === 'REJECT' ? 'red' : 'neutral';
  return c4Badge(outcome, kind);
}

function c4TrustBadge(event) {
  const label = c4Payload(event, 'trust_label');
  if (!label) return c4Badge('NOT_ASSESSED');
  const kind = label === 'TRUSTED' ? 'green' : label === 'SUSPICIOUS' ? 'amber' : 'red';
  return c4Badge(label, kind);
}

function c4ReasonText(event) {
  const codes = c4ReasonList(event);
  return codes.length ? codes.join(', ') : '—';
}

function c4CheckSummary(event) {
  const checks = c4Payload(event, 'security_checks');
  if (!Array.isArray(checks) || !checks.length) return '—';
  return checks.map(c => `${c.name}:${c.status}`).join(' ');
}

// --- shared filter toolbar --------------------------------------------------

function c4Toolbar(filters, onChange) {
  const toolbar = h('div', 'evidence-toolbar c4-toolbar');
  const periods = [['24', 'Last 24h'], ['168', 'Last 7d'], ['720', 'Last 30d'], ['2160', 'Last 90d']];
  const origins = [['PHYSICAL_DEMO', 'Physical IoT'], ['ALL', 'All origins (explicit)'],
    ['EXTERNAL', 'External'], ['SYNTHETIC', 'Synthetic'], ['SIMULATED', 'Simulated']];
  function select(label, values, current, cb) {
    const sel = h('select', 'evidence-select c4-select');
    sel.setAttribute('aria-label', label);
    for (const [id, name] of values) {
      const op = h('option', '', name); op.value = id; sel.append(op);
    }
    sel.value = current;
    sel.addEventListener('change', () => cb(sel.value));
    return h('label', 'evidence-filter c4-filter', h('span', '', label), sel);
  }
  toolbar.append(
    select('Period', periods, filters.window_hours, v => onChange('window_hours', v)),
    select('Data origin', origins, filters.source, v => onChange('source', v)),
  );
  const zone = h('input', 'evidence-select c4-select');
  zone.placeholder = 'All zones'; zone.value = filters.zone;
  zone.setAttribute('aria-label', 'Zone ID: blank for all');
  zone.addEventListener('change', () => onChange('zone', zone.value.trim()));
  toolbar.append(h('label', 'evidence-filter c4-filter', h('span', '', 'Zone ID'), zone));
  return toolbar;
}

// --- view renderers ----------------------------------------------------------

function c4EventsOf(data) {
  return (data && Array.isArray(data.rows)) ? data.rows : [];
}


function c4MonitoringCount(value) {
  return Number.isSafeInteger(value) && value >= 0
    ? c4FmtCount(value)
    : 'NOT AVAILABLE';
}

function c4MonitoringOverview(data) {
  const s = data.security;
  const q = data.inbox;
  const handover = data.handover;
  const registry = data.registry;

  const wrap = h('div', 'c4-view');

  function group(title, description, metrics) {
    return c4Panel(
      title,
      description,
      h('div', 'metrics', metrics.map(([name, value, detail]) =>
        c4Metric(name, c4MonitoringCount(value), detail)
      ))
    );
  }

  const acceptance = (
    typeof s.acceptance_percentage === 'number' &&
    Number.isFinite(s.acceptance_percentage) &&
    s.acceptance_percentage >= 0 &&
    s.acceptance_percentage <= 100
  ) ? `${s.acceptance_percentage}%` : 'NOT ASSESSED';

  wrap.append(group('Security assessments',
    'Stored security events in the selected source and time window.',
    [
      ['Total events', s.total_events, 'Audited C4 decisions'],
      ['Accepted events', s.accepted_events, 'Includes retry confirmations'],
      ['Quarantined', s.quarantined_events, 'Held from C1'],
      ['Rejected', s.rejected_events, 'Blocked by C4'],
      ['Duplicates', s.duplicate_events, 'Repeated verified transmissions'],
      ['Pre-assessment rejections', s.pre_assessment_rejections,
        'Rejected before full assessment'],
    ]));

  wrap.append(c4Panel(
    'Packet acceptance',
    'This percentage measures routing outcomes, not security strength or landslide risk.',
    h('div', 'metrics', [
      c4Metric('Acceptance percentage', acceptance,
        'Accepted events / total audited events'),
    ])
  ));

  wrap.append(group('Packet processing',
    'Current inbox status for packets received in the selected period.',
    [
      ['Received records', q.received_count, 'Staged inbox records'],
      ['Pending', q.pending, 'Awaiting processing'],
      ['Processing', q.processing, 'Claimed inbox records'],
      ['Retry pending', q.retry_pending, 'Previously attempted records'],
      ['Operational failures', q.operational_failed, 'Not security rejections'],
      ['Retry exhausted', q.retry_exhausted, 'Maximum attempts reached'],
      ['Additional attempts', q.additional_attempts, 'Retries already performed'],
      ['Malformed failures', q.malformed_failed, 'Invalid wire documents'],
    ]));

  wrap.append(group('C4 to C1 handover',
    'Unique accepted observations received in the selected period.',
    [
      ['Accepted observations', handover.accepted_observations,
        'Stored trusted telemetry'],
      ['C1 acknowledged', handover.c1_acknowledged,
        'Durable processing receipts'],
      ['Awaiting C1', handover.c1_pending,
        'Accepted observations without a receipt'],
    ]));

  wrap.append(group('Device and certificate registry',
    'Current registry snapshot. Zone-filtered, not telemetry-origin or time-filtered.',
    [
      ['Registered devices', registry.registered_devices, 'Device identities'],
      ['Enabled devices', registry.enabled_devices, 'Registry enabled'],
      ['Disabled devices', registry.disabled_devices, 'Registry disabled'],
      ['Active certificates', registry.active_certificates, 'Registry status'],
      ['Revoked certificates', registry.revoked_certificates, 'Revoked'],
      ['Superseded certificates', registry.superseded_certificates, 'Replaced'],
      ['Time-valid active certificates', registry.active_time_valid_certificates,
        'Active and within certificate validity dates'],
    ]));

  const reasons = Object.entries(data.rejection_reasons || {})
    .sort((a, b) => b[1] - a[1]);

  wrap.append(c4Panel(
    'Rejection reasons',
    'Counts of rejected events containing each reason code.',
    reasons.length
      ? c4Table(
          ['Reason code', 'Events'],
          reasons.map(([reason, count]) => [
            reason,
            c4MonitoringCount(count),
          ])
        )
      : c4Empty('No rejection reasons', 'None in this monitoring window.')
  ));

  if (s.total_events === 0) {
    wrap.append(c4Note(
      'No security events in this window. This is not a safe-state indication.',
      'notice--amber'
    ));
  }

  return wrap;
}

function c4IsLoopbackPreview() {
  return typeof window !== 'undefined' &&
    ['localhost', '127.0.0.1', '[::1]', '::1'].includes(
      window.location.hostname
    );
}

function renderOverview(data) {
  const s = (data && data.security) || {};
  const wrap = h('div', 'c4-view');
  wrap.append(h('div', 'metrics', [
    c4Metric('C4 evaluations', c4FmtCount(s.evaluations), 'Stored C4 assessment events'),
    c4Metric('Accepted', c4FmtCount(s.accepted_packets), 'Distinct ACCEPT packet IDs'),
    c4Metric('Quarantined', c4FmtCount(s.quarantined_packets), 'Distinct QUARANTINE packet IDs'),
    c4Metric('Rejected', c4FmtCount(s.rejected_packets), 'Distinct REJECT packet IDs'),
  ]));
  wrap.append(c4Panel('Observed security posture',
    'Percentages are C4 routing-event proportions from stored evidence — not an overall device-security score or landslide-risk probability.',
    h('div', 'metrics', [
      c4Metric('Accepted share', s.accepted_share_pct === null || s.accepted_share_pct === undefined ? 'NOT ASSESSED' : `${s.accepted_share_pct}%`, 'ACCEPT / evaluations'),
      c4Metric('Flagged share', s.flagged_share_pct === null || s.flagged_share_pct === undefined ? 'NOT ASSESSED' : `${s.flagged_share_pct}%`, '(REJECT + QUARANTINE) / evaluations'),
    ])));
  const reasons = (data && data.recent_reason_counts) || [];
  wrap.append(c4Panel('Recent reason codes',
    'Bounded recent sample from stored assessments, not necessarily all historical events.',
    reasons.length
      ? c4Table(['Reason code', 'Recent occurrences'], reasons.map(x => [x.reason, x.count]))
      : c4Empty('No reason codes recorded', 'No C4 assessments in the selected window.')));
  if (!s.evaluations) {
    wrap.append(c4Note('NO C4 DATA: the dashboard must not imply 100% security or LOW risk.', 'notice--amber'));
  } else if (s.flagged) {
    wrap.append(c4Note('C4 flagged packets were observed. Review alerts and quarantine views. This is NOT a quantified attack probability.', 'notice--amber'));
  }
  wrap.append(c4Note('Registry lifecycle totals require the monitoring API.', 'notice--amber'));
  return wrap;
}

function aggregateDevices(events) {
  const byDevice = new Map();
  for (const e of events) {
    const id = c4DeviceId(e);
    if (!byDevice.has(id)) {
      byDevice.set(id, { device_id: id, zones: new Set(), total: 0, accept: 0, quarantine: 0, reject: 0, last: null });
    }
    const d = byDevice.get(id);
    d.zones.add(c4ZoneId(e));
    d.total += 1;
    if (c4IsAccept(e)) d.accept += 1;
    else if (c4IsQuarantine(e)) d.quarantine += 1;
    else if (c4IsReject(e)) d.reject += 1;
    const t = e.occurred_at || '';
    if (!d.last || t > d.last.occurred_at) d.last = e;
  }
  return [...byDevice.values()].sort((a, b) => b.total - a.total);
}

function renderDevices(events) {
  const devices = aggregateDevices(events);
  const rows = devices.map(d => [
    d.device_id,
    [...d.zones].join(', '),
    d.total,
    d.accept,
    d.quarantine,
    d.reject,
    d.last ? c4Payload(d.last, 'trust_label') || '—' : '—',
    d.last ? c4FmtTime(d.last.occurred_at) : '—',
  ]);
  return h('div', 'c4-view',
    c4Panel('C4 device trust overview',
      'Aggregated from stored C4 assessments in the selected window. Trust labels reflect the latest stored assessment per device; certificate lifecycle state requires the persistent registry (NOT_ASSESSED until Core DB integration).',
      c4Table(['Device', 'Zone(s)', 'Assessments', 'Accepted', 'Quarantined', 'Rejected', 'Latest trust', 'Latest assessment'], rows)),
    c4Note('Per-device certificate status (ACTIVE / REVOKED / SUPERSEDED / DISABLED) is not stored in evidence events; it will be shown once the approved registry backend exists.', 'notice--amber'));
}

function renderCertificates(events) {
  const certs = new Map();
  for (const e of events) {
    const fp = c4Payload(e, 'certificate_fingerprint');
    const serial = c4Payload(e, 'certificate_serial');
    if (!fp && serial === null) continue;
    const key = fp || `serial:${serial}`;
    if (!certs.has(key)) {
      certs.set(key, { fingerprint: fp, serial, device: c4DeviceId(e), uses: 0, rejects: 0, last: null });
    }
    const c = certs.get(key);
    c.uses += 1;
    if (c4IsReject(e)) c.rejects += 1;
    const t = e.occurred_at || '';
    if (!c.last || t > c.last.occurred_at) c.last = e;
  }
  const rows = [...certs.values()].map(c => [
    c.fingerprint ? `${c.fingerprint.slice(0, 23)}…` : '—',
    c.serial === null || c.serial === undefined ? '—' : c.serial,
    c.device,
    c.uses,
    c.rejects,
    c.last ? c4ReasonText(c.last) : '—',
  ]);
  return h('div', 'c4-view',
    c4Panel('Observed device certificates',
      'Certificate fingerprints and serials come from stored C4 assessment payloads. Revocation/supersession status requires the registry backend (NOT_ASSESSED).',
      c4Table(['Fingerprint (SHA-256, truncated)', 'Serial', 'Device', 'Assessments', 'Rejections', 'Latest reasons'], rows)),
    c4Note('Full certificate PEMs and lifecycle state are never stored in evidence — fingerprints only, by design.', 'notice--amber'));
}

function renderIntegrity(events) {
  const rows = events
    .filter(e => c4IsReject(e) && (
      c4HasReason(e, 'SIGNATURE_') || c4HasReason(e, 'MALFORMED_') ||
      c4HasReason(e, 'CERTIFICATE_') || c4HasReason(e, 'DEVICE_')
    ))
    .map(e => [
      c4FmtTime(e.occurred_at), c4ZoneId(e), c4DeviceId(e), e.packet_id || '—',
      c4Payload(e, 'payload_sha256') ? `${String(c4Payload(e, 'payload_sha256')).slice(0, 16)}…` : '—',
      c4CheckSummary(e), c4ReasonText(e),
    ]);
  return h('div', 'c4-view',
    c4Panel('Telemetry integrity & authentication failures',
      'Packets rejected at the identity/authentication/integrity mandatory checks. payload_sha256 is the authenticated canonical-bytes hash — never the signature.',
      c4Table(['Time', 'Zone', 'Device', 'Packet', 'Payload SHA-256', 'Check results', 'Reasons'], rows)));
}

function renderReplay(events) {
  const rows = events
    .filter(e => c4HasReason(e, 'REPLAY') || c4HasReason(e, 'DUPLICATE') ||
      c4HasReason(e, 'SESSION_RESET') || c4HasReason(e, 'AUTHORIZED_RECOVERY') ||
      c4Payload(e, 'is_recovery') === true || c4Payload(e, 'is_idempotent_duplicate') === true)
    .map(e => [
      c4FmtTime(e.occurred_at), c4ZoneId(e), c4DeviceId(e), e.packet_id || '—',
      c4Payload(e, 'is_idempotent_duplicate') ? 'yes' : 'no',
      c4Payload(e, 'is_recovery') ? 'yes' : 'no',
      c4IsReject(e) ? 'REJECT' : 'PASS',
      c4ReasonText(e),
    ]);
  return h('div', 'c4-view',
    c4Panel('Replay protection activity',
      'Stored evidence of replay-related outcomes: idempotent retransmissions, packet-id conflicts, sequence reuse, session resets and authorized recovery. Detection itself happens in the backend gate.',
      c4Table(['Time', 'Zone', 'Device', 'Packet', 'Idempotent dup', 'Recovery', 'Gate result', 'Reasons'], rows)));
}

function renderAnomalies(events) {
  const rows = events
    .filter(e => c4IsQuarantine(e) || c4Payload(e, 'trust_label') === 'SUSPICIOUS')
    .map(e => [
      c4FmtTime(e.occurred_at), c4ZoneId(e), c4DeviceId(e), e.packet_id || '—',
      c4TrustBadge(e), c4OutcomeBadge(e),
      c4FmtScore(c4Payload(e, 'behavioural_score')),
      c4Payload(e, 'model_version') || '—',
      c4ReasonList(e).includes('MODEL_UNAVAILABLE') ? 'MODEL UNAVAILABLE' : '—',
      c4ReasonText(e),
    ]);
  return h('div', 'c4-view',
    c4Panel('Behavioral anomaly monitoring',
      'Quarantined/suspicious assessments from the behavioral layer. Scores are suspicious-class probabilities, not cryptographic trust measures. MODEL_UNAVAILABLE rows are degraded fail-closed quarantines.',
      c4Table(['Time', 'Zone', 'Device', 'Packet', 'Trust', 'Outcome', 'Behav. score', 'Model', 'Status', 'Reasons'], rows)));
}

function renderQuarantine(events) {
  const rows = events.filter(c4IsQuarantine).map(e => [
    c4FmtTime(e.occurred_at), c4ZoneId(e), c4DeviceId(e), e.packet_id || '—',
    c4TrustBadge(e), c4FmtScore(c4Payload(e, 'behavioural_score')),
    c4Payload(e, 'security_event_category') || '—',
    c4Payload(e, 'model_version') || '—', c4ReasonText(e),
  ]);
  return h('div', 'c4-view',
    c4Panel('Quarantine management (read-only)',
      'Packets the backend routed to QUARANTINE. Release/reinstatement is a backend policy action — this view is observational only.',
      c4Table(['Time', 'Zone', 'Device', 'Packet', 'Trust', 'Score', 'Category', 'Model', 'Reasons'], rows)));
}

function renderAssessments(events) {
  const rows = events.map(e => [
    c4FmtTime(e.occurred_at), c4ZoneId(e), c4DeviceId(e), e.packet_id || '—',
    c4TrustBadge(e), c4OutcomeBadge(e),
    c4Payload(e, 'mandatory_security_pass') === true ? 'PASS' : 'FAIL',
    c4FmtScore(c4Payload(e, 'trust_score')),
    c4Payload(e, 'model_version') || '—',
    c4Payload(e, 'security_policy_version') || '—',
    c4Payload(e, 'security_event_category') || '—',
  ]);
  return h('div', 'c4-view',
    c4Panel('C4 trust assessment history',
      'Every stored C4 assessment, newest first (bounded sample). trust_score = behavioral suspicious probability; mandatory_security_pass is the deterministic gate result.',
      c4Table(['Time', 'Zone', 'Device', 'Packet', 'Trust', 'Outcome', 'Mandatory', 'Score', 'Model', 'Policy', 'Category'], rows)));
}

function renderEvidence(events) {
  if (!events.length) return c4Empty('No C4 evidence records', 'Stored assessments will appear here once the backend publishes them.');
  const items = events.map(e => {
    const details = h('details', 'c4-evidence-details',
      h('summary', '', `${c4FmtTime(e.occurred_at)} · ${c4ZoneId(e)} · ${c4DeviceId(e)} · ${e.packet_id || '—'} · ${c4Payload(e, 'routing_outcome') || '—'}`),
      h('pre', 'c4-evidence-json', JSON.stringify(e.payload || {}, null, 2)));
    return h('div', 'c4-evidence-item',
      h('div', 'c4-evidence-head',
        c4TrustBadge(e), c4OutcomeBadge(e),
        h('span', 'muted', `${e.event_id || ''}`)),
      details);
  });
  return h('div', 'c4-view',
    c4Panel('C4 security evidence viewer',
      'Raw stored payload fields per assessment, including certificate fingerprint/serial, per-check results, payload hash and provenance. Expand a row to inspect.',
      h('div', 'c4-evidence-list', ...items)));
}

function renderEventLog(events) {
  const rows = events.map(e => [
    c4FmtTime(e.occurred_at), e.event_id || '—', c4ZoneId(e), c4DeviceId(e),
    e.packet_id || '—',
    c4Payload(e, 'security_event_category') || '—',
    c4CheckSummary(e),
    c4Payload(e, 'data_provenance') || e.source_origin || '—',
    c4ReasonText(e),
  ]);
  return h('div', 'c4-view',
    c4Panel('C4 security event log',
      'Chronological stored C4 events with mandatory-check status and provenance. Append-only evidence; no client-side decisions.',
      c4Table(['Time', 'Event ID', 'Zone', 'Device', 'Packet', 'Category', 'Check results', 'Provenance', 'Reasons'], rows)));
}

// --- route dispatcher --------------------------------------------------------

const C4_VIEWS = {
  'c4-overview': { page: C4_EVIDENCE_PAGES.OVERVIEW, render: d => renderOverview(d) },
  'c4-devices': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderDevices(c4EventsOf(d)) },
  'c4-certificates': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderCertificates(c4EventsOf(d)) },
  'c4-integrity': { page: C4_EVIDENCE_PAGES.REJECTIONS, render: d => renderIntegrity(c4EventsOf(d)) },
  'c4-replay': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderReplay(c4EventsOf(d)) },
  'c4-anomalies': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderAnomalies(c4EventsOf(d)) },
  'c4-quarantine': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderQuarantine(c4EventsOf(d)) },
  'c4-assessments': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderAssessments(c4EventsOf(d)) },
  'c4-evidence': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderEvidence(c4EventsOf(d)) },
  'c4-events': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: d => renderEventLog(c4EventsOf(d)) },
};

export function renderC4Route(route) {
  c4EnsureCss();
  const view = C4_VIEWS[route];
  if (!view) return h('div', 'page-content', c4Empty('Unknown C4 view', `No C4 module registered for route "${route}".`));

  const filters = { ...C4_FILTER_DEFAULTS };
  const root = h('div', 'c4-root');
  const content = h('div', 'c4-content');
  let requestId = 0;
  let activeRequests = 0;
  let autoRefreshTimer = null;

  const toolbar = c4Toolbar(filters, (key, value) => {
    filters[key] = value;
    refresh();
  });
  const refreshBtn = h('button', 'button button--subtle', 'Refresh stored evidence');
  refreshBtn.addEventListener('click', () => refresh());

  const autoRefreshBtn = h(
    'button',
    'button button--subtle',
    'Auto-refresh: Off'
  );

  autoRefreshBtn.type = 'button';
  autoRefreshBtn.setAttribute('aria-pressed', 'false');

  const refreshStatus = h('small', 'muted', '');

  function stopAutoRefresh() {
    if (autoRefreshTimer !== null) {
      clearInterval(autoRefreshTimer);
      autoRefreshTimer = null;
    }

    autoRefreshBtn.textContent = 'Auto-refresh: Off';
    autoRefreshBtn.setAttribute('aria-pressed', 'false');
  }

  autoRefreshBtn.addEventListener('click', () => {
    if (autoRefreshTimer !== null) {
      stopAutoRefresh();
      return;
    }

    autoRefreshBtn.textContent = 'Auto-refresh: On (5s)';
    autoRefreshBtn.setAttribute('aria-pressed', 'true');

    autoRefreshTimer = setInterval(() => {
      if (!root.isConnected) {
        stopAutoRefresh();
        return;
      }

      if (
        document.hidden ||
        activeRequests > 0 ||
        content.querySelector('details[open]')
      ) {
        return;
      }

      refresh(true);
    }, 5000);
  });

  toolbar.append(refreshBtn, autoRefreshBtn, refreshStatus);
  root.append(toolbar, content);

  async function refresh(quiet = false) {
    activeRequests += 1;

    try {
      await loadEvidence(quiet);
    } finally {
      activeRequests -= 1;
    }
  }

  async function loadEvidence(quiet = false) {
    const myId = ++requestId;

    if (!quiet) {
      refreshStatus.textContent = 'Checking evidence...';
      content.replaceChildren(c4Empty(
        'Loading stored C4 evidence',
        'Reading persisted backend assessments; no demonstration values are generated.'
      ));
    }
    const selectedFilters = { ...filters };
    let monitoringFallback = null;

    if (route === 'c4-overview') {
      if (selectedFilters.source === 'ALL') {
        if (!c4IsLoopbackPreview()) {
          content.replaceChildren(
            c4Note('Select one explicit data origin for monitoring.',
              'notice--amber')
          );
          return;
        }

        monitoringFallback =
          'Operational monitoring requires one explicit data origin.';
      } else {
        try {
          const monitoring = await c4FetchMonitoring(selectedFilters);

          if (myId !== requestId || !root.isConnected) return;

          content.replaceChildren(c4MonitoringOverview(monitoring));
          refreshStatus.textContent =
            'Last checked: ' + new Date().toLocaleTimeString();
          return;
        } catch (error) {
          if (myId !== requestId || !root.isConnected) return;

          // Never use the old preview as a fallback after access denial.
          if (
            !c4IsLoopbackPreview() ||
            error.message !== 'Request failed (404)'
          ) {
            content.replaceChildren(
              c4Note(
                `C4 monitoring unavailable: ${error.message}`,
                'notice--amber'
              )
            );
            return;
          }

          monitoringFallback =
            'Operational monitoring API is not mounted. Showing local evidence only.';
        }
      }
    }

    try {
      const data = await c4FetchEvidence(view.page, selectedFilters);
      if (myId !== requestId || !root.isConnected) return;
      content.replaceChildren(view.render(data));
      refreshStatus.textContent =
        'Last checked: ' + new Date().toLocaleTimeString();

      if (monitoringFallback) {
        content.prepend(c4Note(monitoringFallback, 'notice--amber'));
      }
      if (data && data.status === 'NOT_CONNECTED') {
        content.prepend(c4Note('Database read access is disabled (GEONEX_OBSERVABILITY_DB_ENABLED). No fabricated security data is shown.', 'notice--amber'));
      } else if (data && data.status === 'NO_DATA') {
        content.prepend(c4Note('NO_DATA: no stored C4 records match these filters. This is not a safe-state indication.', 'notice--amber'));
      }
    } catch (err) {
      if (myId === requestId && root.isConnected) {
        refreshStatus.textContent = 'Last check failed';
        content.replaceChildren(c4Note(`Cannot read C4 evidence: ${err.message}. Check migrations, GEONEX_OBSERVABILITY_DB_ENABLED and the local database.`, 'notice--amber'));
      }
    }
  }

  queueMicrotask(refresh);
  return root;
}
