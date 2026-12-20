export async function getJson(url) {
  const response = await fetch(url, {
    method: 'GET',
    credentials: 'same-origin',
    headers: { 'Accept': 'application/json' },
    cache: 'no-store',
  });
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}
export const endpoints = Object.freeze({
  health: '/api/v1/health',
  evidence: (page, filters) => {
    // Drop empty/blank zone: the backend rejects `zone=` with HTTP 400;
    // an absent param means "all zones" (the endpoint default).
    const clean = { ...(filters ?? {}) };
    if (clean.zone !== undefined && String(clean.zone).trim() === '') {
      delete clean.zone;
    }
    return '/api/v1/bootstrap/evidence/' + encodeURIComponent(page) + '?' + new URLSearchParams(clean).toString();
  },
  topology: '/api/v1/bootstrap/topology',
  modules: '/api/v1/bootstrap/modules',
  docs: '/api/v1/bootstrap/docs',
  doc: id => '/api/v1/bootstrap/docs/' + id.split('/').map(encodeURIComponent).join('/'),
});

// ---------------------------------------------------------------------------
// C4 Security Management — read-only evidence access (component-owned section).
// Data comes from the read-only evidence and monitoring endpoints; this
// section performs NO security decisions and invents NO fields.
// ---------------------------------------------------------------------------

// Backend pages that carry C4 evidence (apps/observability/read.py
// ALLOWED_PAGES). C4 detail pages are client-side views over these.
export const C4_EVIDENCE_PAGES = Object.freeze({
  OVERVIEW: 'security',
  ASSESSMENTS: 'c4',
  ALERTS: 'security-alerts',
  REJECTIONS: 'rejections',
});

export const C4_FILTER_DEFAULTS = Object.freeze({
  window_hours: '168',
  source: 'PHYSICAL_DEMO',
  zone: '',
});

export async function c4FetchEvidence(page, filters) {
  // endpoints.evidence already strips an empty zone (backend rejects
  // `zone=` with HTTP 400; absent param means "all zones").
  return getJson(endpoints.evidence(page, filters));
}

// Shared client-side helpers (presentation only — no trust logic).

export async function c4FetchMonitoring(filters) {
  const source = String(filters.source || '');
  const zone = String(filters.zone || '').trim();

  if (!source || source === 'ALL') {
    throw new Error('Select one explicit data origin');
  }

  const params = new URLSearchParams({
    source,
    window_hours: String(filters.window_hours),
  });

  if (zone) params.set('zone', zone);

  const data = await getJson(
    '/api/v1/c4/monitoring/summary?' + params.toString()
  );

  if (
    !data ||
    data.status !== 'AVAILABLE' ||
    data.schema_version !== '1.0' ||
    data.source_origin !== source ||
    data.zone_id !== (zone || null) ||
    !['security', 'inbox', 'handover', 'registry'].every(
      key => data[key] && typeof data[key] === 'object'
    )
  ) {
    throw new Error('Invalid C4 monitoring response');
  }

  return data;
}

export function c4Payload(event, key) {
  const p = event && event.payload;
  return p && p[key] !== undefined && p[key] !== null ? p[key] : null;
}

export function c4ReasonList(event) {
  const v = c4Payload(event, 'reason_codes');
  return Array.isArray(v) ? v : [];
}

export function c4HasReason(event, prefix) {
  return c4ReasonList(event).some(r => String(r).startsWith(prefix));
}

export function c4IsQuarantine(event) {
  return c4Payload(event, 'routing_outcome') === 'QUARANTINE';
}

export function c4IsReject(event) {
  return c4Payload(event, 'routing_outcome') === 'REJECT';
}

export function c4IsAccept(event) {
  return c4Payload(event, 'routing_outcome') === 'ACCEPT';
}

export function c4DeviceId(event) {
  return event && event.device_id ? event.device_id : 'unknown';
}

export function c4ZoneId(event) {
  return event && event.zone_id ? event.zone_id : 'unknown';
}

export function c4FmtTime(iso) {
  const d = new Date(iso);
  return Number.isNaN(d.valueOf()) ? '—' : d.toLocaleString();
}

export function c4FmtScore(value) {
  return typeof value === 'number' && Number.isFinite(value)
    ? value.toFixed(3)
    : '—';
}

export function c4FmtCount(value) {
  return value === null || value === undefined
    ? '—'
    : new Intl.NumberFormat().format(value);
}
