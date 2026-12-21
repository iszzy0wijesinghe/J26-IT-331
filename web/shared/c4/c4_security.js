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

function c4Metric(title, value, detail, tone = 'neutral') {
  return h('div', `metric c4-metric c4-metric--${tone}`,
    h('span', '', title),
    h('strong', '', value),
    h('small', '', detail));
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
  for (const row of rows) body.append(h('tr', '', row.map(x => h('td', '', x === null || x === undefined ? '—' : x))));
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





function c4SecurityVerification(data) {
  const snapshot = data.security_checks;

  const heading = 'Mandatory security verification';

  const description =
    'Recorded outcomes of the five deterministic security checks. ' +
    'Pass percentages use evaluated checks only.';

  function unavailable() {
    return c4Panel(
      heading,
      description,
      c4Empty(
        'Security verification unavailable',
        'Complete and consistent check evidence is required.'
      )
    );
  }

  const names = [
    ['IDENTITY', 'Device identity'],
    ['AUTHENTICATION', 'Authentication'],
    ['INTEGRITY', 'Data integrity'],
    ['FRESHNESS', 'Freshness'],
    ['REPLAY', 'Replay protection'],
  ];

  const fields = [
    ['Passed', 'passed_events', 'green'],
    ['Failed', 'failed_events', 'red'],
    ['Skipped', 'skipped_events', 'amber'],
    ['Invalid', 'invalid_events', 'purple'],
    ['Missing', 'not_recorded_events', 'neutral'],
  ];

  const validCount = value =>
    Number.isSafeInteger(value) && value >= 0;

  if (
    !snapshot ||
    snapshot.scope !== 'FILTERED_ASSESSMENT_EVENTS' ||
    !data.security ||
    !validCount(data.security.total_events) ||
    !Array.isArray(snapshot.checks) ||
    snapshot.checks.length !== names.length
  ) {
    return unavailable();
  }

  const total = data.security.total_events;

  const checks = new Map();

  for (const item of snapshot.checks) {
    if (
      !item ||
      checks.has(item.name) ||
      !names.some(([key]) => key === item.name) ||
      item.total_events !== total ||
      !validCount(item.recorded_events) ||
      !validCount(item.evaluated_events) ||
      !fields.every(([, key]) =>
        validCount(item[key])
      )
    ) {
      return unavailable();
    }

    const evaluated =
      item.passed_events +
      item.failed_events;

    const recorded =
      evaluated +
      item.skipped_events +
      item.invalid_events;

    if (
      item.evaluated_events !== evaluated ||
      item.recorded_events !== recorded ||
      recorded + item.not_recorded_events !== total
    ) {
      return unavailable();
    }

    const percentage =
      item.evaluated_pass_percentage;

    if (evaluated === 0) {
      if (percentage !== null) {
        return unavailable();
      }
    } else {
      const expected =
        item.passed_events / evaluated * 100;

      if (
        typeof percentage !== 'number' ||
        !Number.isFinite(percentage) ||
        percentage < 0 ||
        percentage > 100 ||
        Math.abs(percentage - expected) > 0.005001
      ) {
        return unavailable();
      }
    }

    checks.set(item.name, item);
  }

  const legend = h(
    'div',
    'c4-verification-legend',

    fields.map(([label, , tone]) =>
      h(
        'div',
        'c4-verification-legend-item',
        h(
          'span',
          `c4-verification-swatch c4-verification-${tone}`
        ),
        h('span', '', label)
      )
    )
  );

  const content = h(
    'div',
    'c4-verification-list',
    legend
  );

  for (const [name, label] of names) {
    const item = checks.get(name);

    if (!item) {
      return unavailable();
    }

    const evaluated = item.evaluated_events;

    let tone = 'neutral';

    if (item.failed_events > 0) {
      tone = 'red';
    } else if (
      total > 0 &&
      item.passed_events === total
    ) {
      tone = 'green';
    } else if (
      item.skipped_events > 0 ||
      item.invalid_events > 0 ||
      item.not_recorded_events > 0
    ) {
      tone = 'amber';
    }

    const percentage = evaluated > 0
      ? `${item.evaluated_pass_percentage.toFixed(2)}%`
      : 'NOT EVALUATED';

    const labelText = evaluated > 0
      ? `${percentage} evaluated pass`
      : percentage;

    const bar = h(
      'div',
      'c4-verification-bar'
    );

    bar.setAttribute('role', 'img');

    bar.setAttribute(
      'aria-label',
      `${label}: ` +
      fields.map(([fieldLabel, key]) =>
        `${fieldLabel} ${item[key]}`
      ).join(', ')
    );

    for (const [fieldLabel, key, color] of fields) {
      if (total === 0 || item[key] === 0) {
        continue;
      }

      const segment = h(
        'span',
        `c4-verification-segment c4-verification-${color}`
      );

      segment.style.width =
        `${item[key] / total * 100}%`;

      segment.title =
        `${fieldLabel}: ${item[key]} of ${total}`;

      bar.append(segment);
    }

    const counts = h(
      'div',
      'c4-verification-counts',

      fields.map(([fieldLabel, key, color]) =>
        h(
          'div',
          'c4-verification-count',

          h(
            'span',
            `c4-verification-swatch c4-verification-${color}`
          ),

          h('span', '', fieldLabel),

          h(
            'strong',
            '',
            c4MonitoringCount(item[key])
          )
        )
      )
    );

    const row = h(
      'div',
      'c4-verification-row',

      h(
        'div',
        'c4-verification-header',

        h('strong', '', label),

        h(
          'span',
          `c4-verification-badge c4-verification-badge-${tone}`,
          labelText
        )
      ),

      bar,
      counts,

      h(
        'div',
        'c4-verification-coverage',
        `${evaluated} evaluated out of ${total} assessments`
      )
    );

    content.append(row);
  }

  if (total === 0) {
    content.append(
      c4Note(
        'No security assessments recorded in this window. ' +
        'Successful security verification cannot be inferred.',
        'notice--amber'
      )
    );
  }

  return c4Panel(
    heading,
    description,
    content
  );
}


function c4BehavioralMonitoring(data) {
  const ml = data.behavioral_ml;

  const heading = 'ML behavioral security analysis';

  const description =
    'Behavioral suspicious-class probabilities from audited ' +
    'C4 assessments. Not a landslide-risk probability ' +
    'or cryptographic security score.';

  function unavailable() {
    return c4Panel(
      heading,
      description,
      c4Empty(
        'ML monitoring unavailable',
        'Consistent behavioral monitoring evidence is required.'
      )
    );
  }

  const categories = [
    'scored_events',
    'duplicate_events',
    'mandatory_failure_events',
    'model_unavailable_events',
    'unscored_events',
  ];

  const countFields = [
    'total_events',
    ...categories,
    'threshold_known_events',
    'threshold_unknown_events',
    'below_threshold_events',
    'at_or_above_threshold_events',
    'model_group_count',
  ];

  const validCount = value =>
    Number.isSafeInteger(value) && value >= 0;

  if (
    !ml ||
    ml.scope !== 'FILTERED_ASSESSMENT_EVENTS' ||
    !data.security ||
    !countFields.every(key => validCount(ml[key])) ||
    ml.total_events !== data.security.total_events ||
    categories.reduce(
      (sum, key) => sum + ml[key], 0
    ) !== ml.total_events ||
    ml.threshold_known_events +
      ml.threshold_unknown_events !== ml.scored_events ||
    ml.below_threshold_events +
      ml.at_or_above_threshold_events !==
      ml.threshold_known_events
  ) {
    return unavailable();
  }

  const bins = ml.score_distribution;

  if (
    !Array.isArray(bins) ||
    bins.length !== 10 ||
    !bins.every((bin, index) =>
      bin &&
      bin.lower_bound === index / 10 &&
      bin.upper_bound === (index + 1) / 10 &&
      bin.upper_inclusive === (index === 9) &&
      validCount(bin.event_count)
    ) ||
    bins.reduce(
      (sum, bin) => sum + bin.event_count, 0
    ) !== ml.scored_events
  ) {
    return unavailable();
  }

  const groups = ml.model_groups;

  function validGroup(group) {
    if (
      !group ||
      !validCount(group.scored_events) ||
      group.scored_events === 0 ||
      !validCount(group.below_threshold_events) ||
      !validCount(group.at_or_above_threshold_events)
    ) {
      return false;
    }

    if (
      group.model_version !== null &&
      (
        typeof group.model_version !== 'string' ||
        !group.model_version.trim()
      )
    ) {
      return false;
    }

    const classified =
      group.below_threshold_events +
      group.at_or_above_threshold_events;

    if (group.threshold === null) {
      return classified === 0;
    }

    return (
      typeof group.threshold === 'number' &&
      Number.isFinite(group.threshold) &&
      group.threshold >= 0 &&
      group.threshold <= 1 &&
      classified === group.scored_events
    );
  }

  if (
    !Array.isArray(groups) ||
    groups.length > 20 ||
    !groups.every(validGroup) ||
    ml.model_group_count < groups.length ||
    ml.model_groups_truncated !==
      (ml.model_group_count > groups.length)
  ) {
    return unavailable();
  }

  const visibleScored = groups.reduce(
    (sum, group) => sum + group.scored_events, 0
  );

  const visibleBelow = groups.reduce(
    (sum, group) =>
      sum + group.below_threshold_events, 0
  );

  const visibleAbove = groups.reduce(
    (sum, group) =>
      sum + group.at_or_above_threshold_events, 0
  );

  const visibleUnknown = groups.reduce(
    (sum, group) =>
      sum + (
        group.threshold === null
          ? group.scored_events
          : 0
      ),
    0
  );

  if (
    visibleScored > ml.scored_events ||
    visibleBelow > ml.below_threshold_events ||
    visibleAbove > ml.at_or_above_threshold_events ||
    visibleUnknown > ml.threshold_unknown_events
  ) {
    return unavailable();
  }

  if (
    !ml.model_groups_truncated &&
    (
      visibleScored !== ml.scored_events ||
      visibleBelow !== ml.below_threshold_events ||
      visibleAbove !== ml.at_or_above_threshold_events ||
      visibleUnknown !== ml.threshold_unknown_events
    )
  ) {
    return unavailable();
  }

  const metrics = [
    [
      'ML-scored assessments',
      ml.scored_events,
      'Valid behavioral probabilities',
      'teal'
    ],
    [
      'Below threshold',
      ml.below_threshold_events,
      'Matched historical threshold',
      'green'
    ],
    [
      'At or above threshold',
      ml.at_or_above_threshold_events,
      'Suspicious behavioral classification',
      'amber'
    ],
    [
      'Threshold unknown',
      ml.threshold_unknown_events,
      'Historical decision not reliably matched',
      'neutral'
    ],
    [
      'Model unavailable',
      ml.model_unavailable_events,
      'Degraded model assessment',
      'red'
    ],
    [
      'Mandatory security failures',
      ml.mandatory_failure_events,
      'Excluded from behavioral score distribution',
      'red'
    ],
    [
      'Duplicate transmissions',
      ml.duplicate_events,
      'Excluded repeated assessments',
      'purple'
    ],
    [
      'Other unscored assessments',
      ml.unscored_events,
      'Missing or insufficient ML evidence',
      'neutral'
    ],
  ];

  const content = h(
    'div',
    'c4-ml-content',
    h(
      'div',
      'metrics',
      metrics.map(([label, value, detail, tone]) =>
        c4Metric(
          label,
          c4MonitoringCount(value),
          detail,
          tone
        )
      )
    )
  );

  const peak = Math.max(
    ...bins.map(bin => bin.event_count)
  );

  const scale = Math.max(1, peak);

  const histogram = h(
    'div',
    'c4-ml-histogram'
  );

  histogram.setAttribute('role', 'img');

  histogram.setAttribute(
    'aria-label',
    `Behavioral score distribution for ${ml.scored_events} assessments.`
  );

  for (const bin of bins) {
    const label =
      `${bin.lower_bound.toFixed(1)}-` +
      `${bin.upper_bound.toFixed(1)}`;

    const bar = h(
      'div',
      'c4-ml-histogram-bar'
    );

    bar.style.height =
      `${bin.event_count / scale * 100}%`;

    const column = h(
      'div',
      'c4-ml-histogram-column',

      h(
        'strong',
        'c4-ml-bin-count',
        c4MonitoringCount(bin.event_count)
      ),

      h(
        'div',
        'c4-ml-histogram-track',
        bar
      ),

      h(
        'span',
        'c4-ml-bin-label',
        label
      )
    );

    column.title =
      `${label}: ${bin.event_count} assessments`;

    histogram.append(column);
  }

  const thresholds = new Set(
    groups
      .filter(group => group.threshold !== null)
      .map(group => group.threshold)
  );

  let thresholdLabel = 'NOT AVAILABLE';

  if (
    ml.scored_events > 0 &&
    ml.threshold_unknown_events === 0 &&
    !ml.model_groups_truncated &&
    thresholds.size === 1
  ) {
    thresholdLabel = String(
      [...thresholds][0]
    );
  } else if (ml.threshold_known_events > 0) {
    thresholdLabel = 'Multiple or incomplete';
  }

  content.append(
    h(
      'div',
      'c4-ml-chart-panel',

      h(
        'div',
        'c4-ml-chart-heading',
        h('strong', '', 'Behavioral score distribution'),
        h(
          'span',
          '',
          `Historical threshold: ${thresholdLabel}`
        )
      ),

      h(
        'div',
        'c4-ml-chart-scroll',
        histogram
      ),

      h(
        'p',
        'c4-ml-chart-note',
        'Intervals include the lower bound and exclude the upper ' +
        'bound, except the final interval which includes 1.0. ' +
        'Bar heights represent recorded assessment counts.'
      )
    )
  );

  const groupRows = groups.map(group => [
    group.model_version || 'UNKNOWN',
    group.threshold === null
      ? 'UNKNOWN'
      : String(group.threshold),
    c4MonitoringCount(group.scored_events),
    group.threshold === null
      ? 'NOT AVAILABLE'
      : c4MonitoringCount(group.below_threshold_events),
    group.threshold === null
      ? 'NOT AVAILABLE'
      : c4MonitoringCount(group.at_or_above_threshold_events),
  ]);

  content.append(
    c4Panel(
      'Historical model decisions',
      'Model versions and thresholds matched to stored ' +
      'behavioral decisions in the selected monitoring scope.',
      groupRows.length
        ? c4Table(
            [
              'Model version',
              'Threshold',
              'Scored',
              'Below threshold',
              'At or above threshold',
            ],
            groupRows
          )
        : c4Empty(
            'No scored assessments',
            'Historical model decisions are not available in this window.'
          )
    )
  );

  if (ml.model_groups_truncated) {
    content.append(
      c4Note(
        `Showing ${groups.length} of ` +
        `${ml.model_group_count} model groups. ` +
        'Summary totals include all groups.',
        'notice--amber'
      )
    );
  }

  if (ml.threshold_unknown_events > 0) {
    content.append(
      c4Note(
        'Some scored assessments lack a reliably matched ' +
        'historical threshold. They are not classified ' +
        'as above or below threshold.',
        'notice--amber'
      )
    );
  }

  if (ml.scored_events === 0) {
    content.append(
      c4Note(
        'No valid scored assessments in this window. ' +
        'This does not establish normal device behavior.',
        'notice--amber'
      )
    );
  }

  return c4Panel(
    heading,
    description,
    content
  );
}


function c4ActivityTimeline(data) {
  const timeline = data.activity_timeline;
  const security = data.security;

  const heading = 'Packet activity timeline';

  const description =
    'Audited C4 assessment events over time. ' +
    'Includes recorded retry confirmations. Time displayed in UTC.';

  function unavailable() {
    return c4Panel(
      heading,
      description,
      c4Empty(
        'Activity timeline unavailable',
        'A complete and consistent monitoring response is required.'
      )
    );
  }

  if (
    !timeline ||
    !security ||
    !Array.isArray(timeline.buckets) ||
    timeline.buckets.length === 0 ||
    timeline.buckets.length > 30 ||
    !Number.isSafeInteger(timeline.bucket_seconds) ||
    timeline.bucket_seconds <= 0
  ) {
    return unavailable();
  }

  const fields = [
    ['Accepted', 'accepted_events', 'green'],
    ['Quarantined', 'quarantined_events', 'amber'],
    ['Rejected', 'rejected_events', 'red'],
    ['Other', 'other_events', 'neutral'],
  ];

  const buckets = timeline.buckets;

  const countFields = [
    ...fields.map(([, key]) => key),
    'total_events',
  ];

  const validCounts = buckets.every(bucket =>
    bucket &&
    countFields.every(key =>
      Number.isSafeInteger(bucket[key]) &&
      bucket[key] >= 0
    ) &&
    fields.reduce(
      (sum, [, key]) => sum + bucket[key], 0
    ) === bucket.total_events
  );

  if (!validCounts) {
    return unavailable();
  }

  const windowStart = Date.parse(data.window_start);
  const windowEnd = Date.parse(data.window_end);
  const bucketMs = timeline.bucket_seconds * 1000;

  const validTimes = buckets.every((bucket, index) => {
    const start = Date.parse(bucket.bucket_start);
    const end = Date.parse(bucket.bucket_end);

    return (
      Number.isFinite(start) &&
      Number.isFinite(end) &&
      start < end &&
      start === windowStart + index * bucketMs &&
      end === Math.min(start + bucketMs, windowEnd)
    );
  });

  if (
    !validTimes ||
    Date.parse(buckets[buckets.length - 1].bucket_end)
      !== windowEnd
  ) {
    return unavailable();
  }

  const totals = {};

  for (const key of countFields) {
    totals[key] = buckets.reduce(
      (sum, bucket) => sum + bucket[key], 0
    );
  }

  const summaryFields = [
    'total_events',
    'accepted_events',
    'quarantined_events',
    'rejected_events',
  ];

  if (!summaryFields.every(key =>
    Number.isSafeInteger(security[key]) &&
    totals[key] === security[key]
  )) {
    return unavailable();
  }

  if (
    totals.other_events !==
    security.total_events -
    security.accepted_events -
    security.quarantined_events -
    security.rejected_events
  ) {
    return unavailable();
  }

  const dateFormat = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'UTC',
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  });

  function formatTime(value) {
    return dateFormat.format(new Date(value));
  }

  const hours = timeline.bucket_seconds / 3600;

  const intervalLabel =
    hours === 1
      ? '1 hour'
      : `${hours} hours`;

  const peak = Math.max(
    ...buckets.map(bucket => bucket.total_events)
  );

  const scale = Math.max(1, peak);

  const legend = h(
    'div',
    'c4-timeline-legend',
    fields.map(([label, key, tone]) =>
      h(
        'div',
        'c4-timeline-legend-item',
        h('span', `c4-timeline-swatch c4-timeline-${tone}`),
        h(
          'span',
          '',
          `${label}: ${c4MonitoringCount(totals[key])}`
        )
      )
    )
  );

  const plot = h('div', 'c4-timeline-plot');

  plot.style.gridTemplateColumns =
    `repeat(${buckets.length}, minmax(0, 1fr))`;

  plot.setAttribute('role', 'img');

  plot.setAttribute(
    'aria-label',
    `Activity timeline containing ${totals.total_events} events. ` +
    'Exact interval counts appear in the table below.'
  );

  for (const [index, bucket] of buckets.entries()) {
    const bar = h(
      'div',
      'c4-timeline-bar',
      fields.map(([, key, tone]) => {
        const segment = h(
          'div',
          `c4-timeline-segment c4-timeline-${tone}`
        );

        segment.style.height =
          `${bucket[key] / scale * 100}%`;

        return segment;
      })
    );

    bar.title = [
      `${formatTime(bucket.bucket_start)} UTC`,
      `Until ${formatTime(bucket.bucket_end)} UTC`,
      ...fields.map(([label, key]) =>
        `${label}: ${bucket[key]}`
      ),
      `Total: ${bucket.total_events}`,
    ].join(String.fromCharCode(10));

    plot.append(
      h('div', 'c4-timeline-column', bar)
    );
  }

  const chart = h(
    'div',
    'c4-timeline-scroll',
    h(
      'div',
      'c4-timeline-chart',
      plot,
      h(
        'div',
        'c4-timeline-axis',
        h('span', '', `${formatTime(data.window_start)} UTC`),
        h('span', '', `${formatTime(data.window_end)} UTC`)
      )
    )
  );

  const table = c4Table(
    [
      'Interval start (UTC)',
      'Interval end (UTC)',
      'Accepted',
      'Quarantined',
      'Rejected',
      'Other',
      'Total',
    ],
    buckets.map(bucket => [
      formatTime(bucket.bucket_start),
      formatTime(bucket.bucket_end),
      c4MonitoringCount(bucket.accepted_events),
      c4MonitoringCount(bucket.quarantined_events),
      c4MonitoringCount(bucket.rejected_events),
      c4MonitoringCount(bucket.other_events),
      c4MonitoringCount(bucket.total_events),
    ])
  );

  const details = h(
    'details',
    'c4-timeline-details',
    h(
      'summary',
      'c4-timeline-summary',
      'View exact interval counts'
    ),
    h('div', 'c4-timeline-scroll', table)
  );

  const content = h(
    'div',
    'c4-timeline-content',

    h(
      'div',
      'c4-timeline-meta',
      h('span', '', `Interval: ${intervalLabel}`),
      h('span', '', `Scale: 0 to ${peak} events`)
    ),

    legend,
    chart,
    details
  );

  if (totals.total_events === 0) {
    content.append(
      c4Note(
        'No assessments recorded in this period. ' +
        'This does not indicate a safe state.',
        'notice--amber'
      )
    );
  }

  return c4Panel(heading, description, content);
}


function c4RoutingChart(s) {
  const total = s.total_events;

  const entries = [
    ['Accepted', s.accepted_events, 'green'],
    ['Quarantined', s.quarantined_events, 'amber'],
    ['Rejected', s.rejected_events, 'red'],
  ];

  const valid = Number.isSafeInteger(total) && total > 0 &&
    entries.every(([, count]) =>
      Number.isSafeInteger(count) && count >= 0
    ) &&
    entries.reduce((sum, [, count]) => sum + count, 0) === total;

  if (!valid) {
    return c4Empty(
      'Routing chart unavailable',
      'A consistent, non-empty set of routing counts is required.'
    );
  }

  const acceptedEnd = s.accepted_events / total * 100;

  const quarantineEnd = (
    s.accepted_events + s.quarantined_events
  ) / total * 100;

  const donut = h('div', 'c4-donut',
    h('div', 'c4-donut-center',
      h('strong', '', c4MonitoringCount(total)),
      h('small', '', 'Audited events')
    )
  );

  donut.style.backgroundImage = `conic-gradient(
    #269b65 0% ${acceptedEnd}%,
    #e4ad38 ${acceptedEnd}% ${quarantineEnd}%,
    #d95959 ${quarantineEnd}% 100%
  )`;

  donut.setAttribute('aria-hidden', 'true');

  const legend = h('div', 'c4-chart-legend',
    entries.map(([label, count, tone]) =>
      h('div', 'c4-legend-row',
        h('span', `c4-legend-dot c4-legend-dot--${tone}`),
        h('span', '', label),
        h('strong', '', c4MonitoringCount(count)),
        h('small', '', `${(count / total * 100).toFixed(1)}%`)
      )
    )
  );

  return h('div', 'c4-chart', donut, legend);
}

function c4HandoverProgress(handover) {
  const total = handover.accepted_observations;
  const acknowledged = handover.c1_acknowledged;
  const awaiting = handover.c1_pending;

  if (
    ![total, acknowledged, awaiting].every(
      value => Number.isSafeInteger(value) && value >= 0
    ) ||
    acknowledged + awaiting !== total ||
    total === 0
  ) {
    return c4Note('Handover progress unavailable for these filters.');
  }

  const percentage = acknowledged / total * 100;
  const progress = h('progress', 'c4-handover-progress');

  progress.max = total;
  progress.value = acknowledged;

  progress.setAttribute('aria-label', 'C1 acknowledgement progress');

  return h('div', 'c4-handover-summary',
    h('div', 'c4-handover-label',
      h('span', '', 'C1 acknowledgement progress'),
      h('strong', '', `${percentage.toFixed(1)}%`)
    ),
    progress,
    h('small', 'muted',
      `${acknowledged} of ${total} accepted observations acknowledged`
    )
  );
}


function c4CapacityMeter(title, used, limit) {
  const valid =
    Number.isSafeInteger(used) && used >= 0 &&
    Number.isSafeInteger(limit) && limit > 0;

  if (!valid) {
    return c4Empty(title, 'Capacity information unavailable.');
  }

  const percentage = used / limit * 100;
  const meter = h('progress',
    'c4-handover-progress c4-capacity-progress'
  );

  meter.max = limit;
  meter.value = Math.min(used, limit);
  meter.setAttribute('aria-label', title);

  const tone = used >= limit
    ? ' c4-capacity-meter--full'
    : '';

  return h('div', `c4-capacity-meter${tone}`,
    h('div', 'c4-handover-label',
      h('strong', '', title),
      h('strong', '', `${percentage.toFixed(2)}%`)
    ),
    meter,
    h('small', 'muted',
      `${c4MonitoringCount(used)} / ${c4MonitoringCount(limit)} records`
    ),
    used >= limit
      ? c4Note('Configured capacity reached.', 'notice--amber')
      : null
  );
}

function c4IngestionProtection(snapshot) {
  if (
    !snapshot ||
    snapshot.scope !== 'GLOBAL_INBOX_CURRENT' ||
    !snapshot.rate_limit ||
    !snapshot.capacity ||
    !snapshot.retention
  ) {
    return c4Panel(
      'Ingestion security protection',
      'Global inbox configuration and current capacity.',
      c4Empty(
        'Global ingestion monitoring unavailable',
        'Select Simulated and All zones with authorized access.'
      )
    );
  }

  const rate = snapshot.rate_limit;
  const capacity = snapshot.capacity;
  const retention = snapshot.retention;

  function rateText(value) {
    if (
      !Number.isSafeInteger(value) || value <= 0 ||
      !Number.isSafeInteger(rate.window_seconds) ||
      rate.window_seconds <= 0
    ) {
      return 'NOT AVAILABLE';
    }

    return `${value} / ${rate.window_seconds}s`;
  }

  const size = Number.isSafeInteger(snapshot.max_envelope_bytes)
    && snapshot.max_envelope_bytes > 0
    ? `${c4FmtCount(snapshot.max_envelope_bytes)} B`
    : 'NOT AVAILABLE';

  const rawBytes = Number.isSafeInteger(capacity.raw_bytes)
    && capacity.raw_bytes >= 0
    ? `${(capacity.raw_bytes / 1024).toFixed(2)} KiB`
    : 'NOT AVAILABLE';

  return c4Panel(
    'Ingestion security protection',
    'Global current inbox usage and research configuration. Not filtered by the selected time period.',

    h('div', 'c4-protection-meta',
      c4Badge('RESEARCH CONFIGURATION', 'neutral'),
      h('small', 'muted',
        'Snapshot: ' + c4FmtTime(snapshot.snapshot_at)
      )
    ),

    h('div', 'metrics',

      c4Metric(
        'Authentication',
        snapshot.authentication_mode === 'RESEARCH_BEARER_TOKEN'
          ? 'Bearer token'
          : 'NOT AVAILABLE',
        'Research ingestion authentication',
        'teal'
      ),

      c4Metric(
        'Maximum packet size',
        size,
        'Transport envelope limit',
        'blue'
      ),

      c4Metric(
        'Per-binding rate limit',
        rateText(rate.per_binding_limit),
        'Authenticated binding quota',
        'purple'
      ),

      c4Metric(
        'Global rate limit',
        rateText(rate.global_limit),
        'Configured per application process',
        'purple'
      ),

      c4Metric(
        'Per-binding active capacity',
        c4MonitoringCount(capacity.max_active_per_binding),
        'Maximum pending and processing records',
        'amber'
      ),

      c4Metric(
        'Raw packet storage',
        rawBytes,
        'Payload bytes; excludes database overhead',
        'blue'
      )
    ),

    h('div', 'c4-capacity-grid',
      c4CapacityMeter(
        'Total inbox capacity',
        capacity.stored_records,
        capacity.max_stored_total
      ),

      c4CapacityMeter(
        'Active inbox capacity',
        capacity.active_records,
        capacity.max_active_total
      )
    ),

    h('div', 'metrics',

      c4Metric(
        'Retention review age',
        Number.isSafeInteger(retention.minimum_age_days)
          && retention.minimum_age_days > 0
          ? `${retention.minimum_age_days} days`
          : 'NOT AVAILABLE',
        'Simulated terminal records',
        'teal'
      ),

      c4Metric(
        'Retention review candidates',
        c4MonitoringCount(retention.review_candidate_count),
        'Review only; no automatic deletion',
        'amber'
      ),

      c4Metric(
        'Blocked before staging',
        snapshot.blocked_before_staging_count == null
          ? 'NOT MEASURED'
          : c4MonitoringCount(
              snapshot.blocked_before_staging_count
            ),
        'Separate admission telemetry required',
        'neutral'
      )
    ),

    c4Note(
      'Research-only limits. Capacity usage is global; retention review is simulated-only.'
    )
  );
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
      h('div', 'metrics', metrics.map(
        ([name, value, detail, tone]) =>
          c4Metric(name, c4MonitoringCount(value), detail, tone)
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
      ['Total events', s.total_events,
        'Audited C4 decisions', 'blue'],

      ['Accepted events', s.accepted_events,
        'Includes retry confirmations', 'green'],

      ['Quarantined', s.quarantined_events,
        'Held from C1', 'amber'],

      ['Rejected', s.rejected_events,
        'Blocked by C4', 'red'],

      ['Duplicates', s.duplicate_events,
        'Repeated verified transmissions', 'purple'],

      ['Pre-assessment rejections', s.pre_assessment_rejections,
        'Rejected before full assessment', 'red'],
    ]));

  wrap.append(c4Panel(
    'Packet routing analysis',
    'Routing outcomes of audited events, not security strength or landslide risk.',
    h('div', 'c4-routing-layout',
      c4RoutingChart(s),
      c4Metric('Acceptance percentage', acceptance,
        'Accepted events / total audited events', 'teal')
    )
  ));

  wrap.append(c4ActivityTimeline(data));

  wrap.append(c4SecurityVerification(data));

  wrap.append(c4BehavioralMonitoring(data));

  wrap.append(group('Packet processing',
    'Current inbox status for packets received in the selected period.',
    [
      ['Received records', q.received_count,
        'Staged inbox records', 'blue'],

      ['Pending', q.pending,
        'Awaiting processing', 'amber'],

      ['Processing', q.processing,
        'Claimed inbox records', 'teal'],

      ['Retry pending', q.retry_pending,
        'Previously attempted records', 'amber'],

      ['Operational failures', q.operational_failed,
        'Not security rejections', 'red'],

      ['Retry exhausted', q.retry_exhausted,
        'Maximum attempts reached', 'red'],

      ['Additional attempts', q.additional_attempts,
        'Retries already performed', 'purple'],

      ['Malformed failures', q.malformed_failed,
        'Invalid wire documents', 'red'],
    ]));

  wrap.append(c4IngestionProtection(data.ingestion));

  wrap.append(c4Panel(
    'C4 to C1 handover',
    'Unique accepted observations received in the selected period.',
    h('div', 'metrics',
      c4Metric('Accepted observations',
        c4MonitoringCount(handover.accepted_observations),
        'Stored trusted telemetry', 'green'),

      c4Metric('C1 acknowledged',
        c4MonitoringCount(handover.c1_acknowledged),
        'Durable processing receipts', 'blue'),

      c4Metric('Awaiting C1',
        c4MonitoringCount(handover.c1_pending),
        'Accepted observations without a receipt', 'amber')
    ),
    c4HandoverProgress(handover)
  ));

  const registryPanel = group('Device and certificate registry',
    'Current registry snapshot. Zone-filtered, not telemetry-origin or time-filtered.',
    [
      ['Registered devices', registry.registered_devices,
        'Device identities', 'blue'],

      ['Enabled devices', registry.enabled_devices,
        'Registry enabled', 'green'],

      ['Disabled devices', registry.disabled_devices,
        'Registry disabled', 'neutral'],

      ['Active certificates', registry.active_certificates,
        'Registry status', 'teal'],

      ['Revoked certificates', registry.revoked_certificates,
        'Revoked', 'red'],

      ['Superseded certificates', registry.superseded_certificates,
        'Replaced', 'purple'],

      ['Time-valid active certificates',
        registry.active_time_valid_certificates,
        'Active and within certificate validity dates', 'green'],
    ]);

  registryPanel.append(c4RegistryLifecycle(registry));
  wrap.append(registryPanel);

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
      'Aggregated from matching stored C4 assessments. Trust labels describe the latest assessment in the loaded sample, not a permanent device trust state.',
      c4Table(['Device', 'Zone(s)', 'Assessments', 'Accepted', 'Quarantined', 'Rejected', 'Latest trust', 'Latest assessment'], rows)),
    c4Note('Current aggregate device and certificate registry information is available in the C4 overview. Historical assessments do not establish current per-device registry status.', 'notice--amber'));
}


function c4RecordedFlag(event, key) {
  const value = c4Payload(event, key);

  if (value === true) return c4Badge('YES', 'green');
  if (value === false) return c4Badge('NO', 'neutral');

  return c4Badge('NOT RECORDED', 'neutral');
}

function c4CertificateSerialText(value) {
  if (value === null || value === undefined || value === '') {
    return 'Not recorded';
  }

  if (typeof value === 'number') {
    return Number.isSafeInteger(value)
      ? String(value)
      : 'Exact serial unavailable (numeric encoding)';
  }

  if (typeof value === 'string' && /^\d+$/.test(value)) {
    return value;
  }

  return 'Unsupported serial format';
}


function renderCertificates(events) {
  const certificates = new Map();

  for (const e of events) {
    const rawFingerprint = c4Payload(e, 'certificate_fingerprint');
    const fingerprint =
      typeof rawFingerprint === 'string' &&
      /^[a-fA-F0-9]{64}$/.test(rawFingerprint)
        ? rawFingerprint.toLowerCase()
        : null;

    const serial = c4Payload(e, 'certificate_serial');

    if (!fingerprint && (serial === null || serial === undefined)) {
      continue;
    }

    // Never merge records using an imprecise numeric serial.
    const key = fingerprint || Symbol('unidentified-certificate');

    if (!certificates.has(key)) {
      certificates.set(key, {
        fingerprint,
        serials: new Set(),
        devices: new Set(),
        uses: 0,
        rejects: 0,
        last: null,
      });
    }

    const c = certificates.get(key);

    c.serials.add(c4CertificateSerialText(serial));
    c.devices.add(c4DeviceId(e));
    c.uses += 1;

    if (c4IsReject(e)) c.rejects += 1;

    if (!c.last || (e.occurred_at || '') > c.last.occurred_at) {
      c.last = e;
    }
  }

  const rows = [...certificates.values()].map(c => [
    c.fingerprint || 'Fingerprint unavailable',
    [...c.serials].join(', '),
    [...c.devices].join(', '),
    c.uses,
    c.rejects,
    c.last ? c4ReasonText(c.last) : 'Not recorded',
  ]);

  return h('div', 'c4-view',
    c4Panel(
      'Observed device certificates',
      'Historical certificate identifiers from loaded C4 evidence. Records without a valid fingerprint are displayed separately.',
      c4Table([
        'Fingerprint (SHA-256)',
        'Certificate serial',
        'Device',
        'Assessments',
        'Rejections',
        'Latest reasons',
      ], rows)
    ),
    c4Note(
      'Current registry lifecycle totals are available in the C4 overview. Historical evidence does not establish current certificate lifecycle status.',
      'notice--amber'
    ),
    c4Note(
      'Large JSON numeric serials cannot be represented exactly by the browser. Exact serial display requires lossless backend serialization.'
    )
  );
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
      'Recorded identity, authentication and integrity failures. A recorded payload SHA-256 identifies evaluated content; it does not independently prove authentication.',
      c4Table(['Time', 'Zone', 'Device', 'Packet', 'Payload SHA-256', 'Check results', 'Reasons'], rows)));
}

function renderReplay(events) {
  const rows = events
    .filter(e => c4HasReason(e, 'REPLAY') || c4HasReason(e, 'DUPLICATE') ||
      c4HasReason(e, 'SESSION_RESET') || c4HasReason(e, 'AUTHORIZED_RECOVERY') ||
      c4Payload(e, 'is_recovery') === true || c4Payload(e, 'is_idempotent_duplicate') === true)
    .map(e => [
      c4FmtTime(e.occurred_at), c4ZoneId(e), c4DeviceId(e), e.packet_id || '—',
      c4RecordedFlag(e, 'is_idempotent_duplicate'),
      c4RecordedFlag(e, 'is_recovery'),
      c4WorkspaceGateBadge(e),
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
    c4WorkspaceGateBadge(e),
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
  'c4-devices': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-devices', c4EventsOf(d), state, renderDevices, d) },
  'c4-certificates': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-certificates', c4EventsOf(d), state, renderCertificates, d) },
  'c4-integrity': { page: C4_EVIDENCE_PAGES.REJECTIONS, render: (d, state) => c4RenderEvidenceWorkspace('c4-integrity', c4EventsOf(d), state, renderIntegrity, d) },
  'c4-replay': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-replay', c4EventsOf(d), state, renderReplay, d) },
  'c4-anomalies': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-anomalies', c4EventsOf(d), state, renderAnomalies, d) },
  'c4-quarantine': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-quarantine', c4EventsOf(d), state, renderQuarantine, d) },
  'c4-assessments': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-assessments', c4EventsOf(d), state, renderAssessments, d) },
  'c4-evidence': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-evidence', c4EventsOf(d), state, renderEvidence, d) },
  'c4-events': { page: C4_EVIDENCE_PAGES.ASSESSMENTS, render: (d, state) => c4RenderEvidenceWorkspace('c4-events', c4EventsOf(d), state, renderEventLog, d) },
};

export function renderC4Route(route) {
  c4EnsureCss();
  const view = C4_VIEWS[route];
  if (!view) return h('div', 'page-content', c4Empty('Unknown C4 view', `No C4 module registered for route "${route}".`));

  const filters = { ...C4_FILTER_DEFAULTS };
  const detailFilters = {
    device: '',
    packet: '',
    outcome: '',
    reason: '',
  };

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
        content.contains(document.activeElement) ||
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
      content.replaceChildren(view.render(data, detailFilters));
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


function c4RegistryLifecycle(registry) {
  const container = h('div', 'c4-registry-lifecycle');

  const fields = [
    'registered_devices',
    'enabled_devices',
    'disabled_devices',
    'registered_certificates',
    'active_certificates',
    'revoked_certificates',
    'superseded_certificates',
    'active_time_valid_certificates',
  ];

  const valid = registry
    && registry.scope === 'CURRENT_REGISTRY_NOT_SOURCE_FILTERED'
    && fields.every(key =>
      Number.isSafeInteger(registry[key])
      && registry[key] >= 0
    );

  if (!valid) {
    return h('div', 'c4-registry-unavailable',
      'Consistent registry evidence is unavailable.');
  }

  const devices = registry.registered_devices;
  const enabled = registry.enabled_devices;
  const disabled = registry.disabled_devices;

  const certificates = registry.registered_certificates;
  const active = registry.active_certificates;
  const revoked = registry.revoked_certificates;
  const superseded = registry.superseded_certificates;
  const timeValid = registry.active_time_valid_certificates;

  if (
    enabled + disabled !== devices
    || timeValid > active
    || active + revoked + superseded > certificates
  ) {
    return h('div', 'c4-registry-unavailable',
      'Registry counts are inconsistent.');
  }

  function lifecycleCard(title, total, segments) {
    const card = h('div', 'c4-registry-card');

    card.append(
      h('div', 'c4-registry-card-title', title),
      h('div', 'c4-registry-total', String(total)),
    );

    const bar = h('div', 'c4-registry-bar');
    const legend = h('div', 'c4-registry-legend');

    for (const [label, count, tone] of segments) {
      const percentage = total > 0
        ? (count / total * 100).toFixed(2)
        : '0.00';

      if (count > 0) {
        const segment = h(
          'div',
          `c4-registry-segment c4-registry-${tone}`
        );

        segment.style.flexGrow = String(count);
        segment.title = `${label}: ${count} (${percentage}%)`;

        bar.append(segment);
      }

      const item = h('div', 'c4-registry-legend-item',
        h('span', `c4-registry-swatch c4-registry-${tone}`),
        h('span', '', label),
        h('strong', '', String(count)),
        h('span', 'c4-registry-percent', `${percentage}%`),
      );

      legend.append(item);
    }

    if (total > 0) {
      card.append(bar);
    } else {
      card.append(
        h('p', 'c4-registry-unavailable',
          'No registered records in this scope.')
      );
    }

    card.append(legend);
    return card;
  }

  const deviceCard = lifecycleCard(
    'IoT device status',
    devices,
    [
      ['Enabled', enabled, 'green'],
      ['Disabled', disabled, 'gray'],
    ]
  );

  const certificateCard = lifecycleCard(
    'Certificate lifecycle',
    certificates,
    [
      ['Active and time-valid', timeValid, 'green'],
      ['Active without time validity',
        active - timeValid, 'amber'],
      ['Revoked', revoked, 'red'],
      ['Superseded', superseded, 'purple'],
      ['Other registry statuses',
        certificates - active - revoked - superseded, 'gray'],
    ]
  );

  container.append(deviceCard, certificateCard);

  container.append(
    h('p', 'c4-registry-note',
      'Registry status is not a packet trust decision. ' +
      'Enabled devices and active certificates must still pass C4 verification.')
  );

  return container;
}


/* C4 security alert explorer over stored Core evidence */

export function c4RenderAlertExplorer(rows, filters) {
  c4EnsureCss();

  if (
    !Array.isArray(rows)
    || rows.some(e => !e || typeof e !== 'object')
  ) {
    return c4Empty(
      'Security alert evidence unavailable',
      'A valid stored evidence response is required.'
    );
  }

  const container = h('div', 'c4-view c4-alert-explorer');

  const alerts = rows.filter(e =>
    c4Payload(e, 'routing_outcome') === 'REJECT'
    || c4Payload(e, 'routing_outcome') === 'QUARANTINE'
  );

  const rejected = alerts.filter(e =>
    c4Payload(e, 'routing_outcome') === 'REJECT'
  ).length;

  const quarantined = alerts.filter(e =>
    c4Payload(e, 'routing_outcome') === 'QUARANTINE'
  ).length;

  const other = rows.length - alerts.length;

  container.append(
    c4Panel(
      'Security alert summary',
      'Counts from the loaded evidence sample, not all historical alerts.',
      h('div', 'c4-alert-metrics',
        c4Metric(
          'Loaded alerts',
          alerts.length,
          'Rejected and quarantined assessments',
          'blue'
        ),
        c4Metric(
          'Rejected',
          rejected,
          'Stored REJECT outcomes',
          'red'
        ),
        c4Metric(
          'Quarantined',
          quarantined,
          'Stored QUARANTINE outcomes',
          'amber'
        ),
      ),
      other > 0
        ? c4Note(
          `${other} other or unknown outcomes excluded from alert counts.`,
          'notice--amber'
        )
        : null
    )
  );

  function c4AlertReasons(event) {
    const reasons = c4ReasonList(event);
    return Array.isArray(reasons)
      ? reasons.filter(code => typeof code === 'string')
      : [];
  }

  const availableReasons = [
    ...new Set(alerts.flatMap(c4AlertReasons))
  ].sort();

  const controls = h('div', 'c4-alert-filters');
  const result = h('div', 'c4-alert-results c4-workspace-results');

  const matchCount = h('p', 'c4-alert-match-count');
  matchCount.setAttribute('aria-live', 'polite');

  function c4AlertInput(label, key, placeholder) {
    const input = h('input', 'evidence-select c4-alert-input');
    input.type = 'search';
    input.placeholder = placeholder;
    input.maxLength = 256;
    input.value = filters[key] || '';
    input.setAttribute('aria-label', label);

    input.addEventListener('input', () => {
      filters[key] = input.value;
      c4RenderAlertResults();
    });

    controls.append(
      h('label', 'c4-alert-filter',
        h('span', '', label),
        input
      )
    );

    return input;
  }

  function c4AlertSelect(label, key, options) {
    const select = h('select', 'evidence-select c4-alert-select');

    select.setAttribute('aria-label', label);

    for (const [value, title] of options) {
      const option = h('option', '', title);
      option.value = value;
      select.append(option);
    }

    select.value = filters[key] || '';

    select.addEventListener('change', () => {
      filters[key] = select.value;
      c4RenderAlertResults();
    });

    controls.append(
      h('label', 'c4-alert-filter',
        h('span', '', label),
        select
      )
    );

    return select;
  }

  const deviceInput = c4AlertInput(
    'Device ID', 'device', 'Search device ID'
  );

  const packetInput = c4AlertInput(
    'Packet ID', 'packet', 'Search packet ID'
  );

  const outcomeSelect = c4AlertSelect(
    'Routing outcome',
    'outcome',
    [
      ['', 'All alerts'],
      ['REJECT', 'Rejected'],
      ['QUARANTINE', 'Quarantined'],
    ]
  );

  const reasonOptions = [
    ['', 'All reason codes'],
    ...availableReasons.map(code => [code, code]),
  ];

  if (
    filters.reason
    && !availableReasons.includes(filters.reason)
  ) {
    reasonOptions.push([
      filters.reason,
      `${filters.reason} (not in current sample)`,
    ]);
  }

  const reasonSelect = c4AlertSelect(
    'Security reason',
    'reason',
    reasonOptions
  );

  const clearButton = h(
    'button',
    'button button--subtle c4-alert-clear',
    'Clear alert filters'
  );

  clearButton.type = 'button';

  clearButton.addEventListener('click', () => {
    filters.device = '';
    filters.packet = '';
    filters.outcome = '';
    filters.reason = '';

    deviceInput.value = '';
    packetInput.value = '';
    outcomeSelect.value = '';
    reasonSelect.value = '';

    c4RenderAlertResults();
  });

  function c4AlertDetails(event) {
    const details = h('details', 'c4-alert-details',
      h('summary', '', 'Inspect security checks')
    );

    const checks = c4Payload(event, 'security_checks');
    const mandatory = c4Payload(event, 'mandatory_security_pass');

    details.append(
      h('p', 'c4-alert-detail-note',
        'Mandatory security result: ',
        mandatory === true
          ? c4Badge('PASS', 'green')
          : mandatory === false
            ? c4Badge('FAIL', 'red')
            : c4Badge('NOT RECORDED', 'neutral')
      )
    );

    if (!Array.isArray(checks) || checks.length === 0) {
      details.append(
        h('p', 'c4-alert-detail-note',
          'Individual security checks were not recorded.')
      );
      return details;
    }

    const list = h('div', 'c4-alert-check-list');

    for (const check of checks) {
      if (!check || typeof check !== 'object') {
        list.append(
          h('div', 'c4-alert-check', 'Invalid recorded check')
        );
        continue;
      }

      const name = typeof check.name === 'string'
        ? check.name : 'NOT RECORDED';

      const status = typeof check.status === 'string'
        ? check.status : 'NOT RECORDED';

      const tone = status === 'PASS'
        ? 'green'
        : status === 'FAIL'
          ? 'red'
          : status === 'SKIPPED'
            ? 'amber'
            : 'neutral';

      const reasonCodes = Array.isArray(check.reason_codes)
        ? check.reason_codes.filter(code => typeof code === 'string')
        : [];

      list.append(
        h('div', 'c4-alert-check',
          h('strong', '', name),
          c4Badge(status, tone),
          reasonCodes.length
            ? h('small', '', reasonCodes.join(', '))
            : null
        )
      );
    }

    details.append(list);
    return details;
  }

  function c4RenderAlertResults() {
    const deviceQuery = filters.device.trim().toLowerCase();
    const packetQuery = filters.packet.trim().toLowerCase();

    const matches = alerts.filter(event => {
      const device = String(c4DeviceId(event) || '').toLowerCase();
      const packet = String(event.packet_id || '').toLowerCase();

      return (
        (!deviceQuery || device.includes(deviceQuery))
        && (!packetQuery || packet.includes(packetQuery))
        && (
          !filters.outcome
          || c4Payload(event, 'routing_outcome') === filters.outcome
        )
        && (
          !filters.reason
          || c4AlertReasons(event).includes(filters.reason)
        )
      );
    });

    matchCount.textContent =
      `Showing ${matches.length} of ${alerts.length} loaded alerts`;

    if (!matches.length) {
      result.replaceChildren(
        c4Empty(
          'No matching security alerts',
          'No loaded alerts match these filters. This does not establish a safe state.'
        )
      );

      return;
    }

    const tableRows = matches.map(event => [
      c4FmtTime(event.occurred_at),
      c4ZoneId(event),
      c4DeviceId(event),
      event.packet_id || 'Not recorded',
      c4OutcomeBadge(event),
      c4FmtScore(c4Payload(event, 'trust_score')),
      c4ReasonText(event),
      c4AlertDetails(event),
    ]);

    result.replaceChildren(
      c4WorkspaceVisuals('security-alerts', matches),
      c4Panel(
        'Matching security alerts',
        'Stored rejected and quarantined assessments matching the investigation filters.',
        c4Table(
          [
            'Time',
            'Zone',
            'Device',
            'Packet',
            'Outcome',
            'Recorded score',
            'Reason codes',
            'Verification details',
          ],
          tableRows
        )
      )
    );
  }

  controls.append(clearButton);

  container.append(
    c4Panel(
      'Investigate security alerts',
      'Read-only filters applied to the loaded evidence. Recorded scores are not security strength or landslide-risk percentages.',
      controls,
      matchCount
    ),
    result
  );

  c4RenderAlertResults();

  return container;
}


/* Shared C4 evidence workspace */

export function c4StyleCoreEvidencePage(route, root, toolbar) {
  if (!['c4', 'security-alerts', 'rejections'].includes(route)) {
    return;
  }

  c4EnsureCss();

  root.classList.add('c4-root', 'c4-core-evidence-root');
  toolbar.classList.add('c4-toolbar');

  for (const label of toolbar.querySelectorAll('.evidence-filter')) {
    label.classList.add('c4-filter');
  }

  for (const input of toolbar.querySelectorAll('.evidence-select')) {
    input.classList.add('c4-select');
  }
}

function c4WorkspaceSubset(route, events) {
  switch (route) {
    case 'c4-integrity':
      return events.filter(e => c4IsReject(e) && (
        c4HasReason(e, 'SIGNATURE_')
        || c4HasReason(e, 'MALFORMED_')
        || c4HasReason(e, 'CERTIFICATE_')
        || c4HasReason(e, 'DEVICE_')
      ));

    case 'c4-replay':
      return events.filter(e =>
        c4HasReason(e, 'REPLAY')
        || c4HasReason(e, 'DUPLICATE')
        || c4HasReason(e, 'SESSION_RESET')
        || c4HasReason(e, 'AUTHORIZED_RECOVERY')
        || c4Payload(e, 'is_recovery') === true
        || c4Payload(e, 'is_idempotent_duplicate') === true
      );

    case 'c4-anomalies':
      return events.filter(e =>
        c4IsQuarantine(e)
        || c4Payload(e, 'trust_label') === 'SUSPICIOUS'
      );

    case 'c4-quarantine':
      return events.filter(c4IsQuarantine);

    default:
      return events;
  }
}

function c4WorkspaceReasonCodes(event) {
  const codes = c4ReasonList(event);

  return Array.isArray(codes)
    ? codes.filter(code => typeof code === 'string')
    : [];
}

function c4WorkspaceMetrics(route, events) {
  const count = predicate => events.filter(predicate).length;

  const outcome = (event, value) =>
    c4Payload(event, 'routing_outcome') === value;

  const accepted = count(e => outcome(e, 'ACCEPT'));
  const rejected = count(e => outcome(e, 'REJECT'));
  const quarantined = count(e => outcome(e, 'QUARANTINE'));

  const duplicates = count(e =>
    c4Payload(e, 'is_idempotent_duplicate') === true
  );

  const recovery = count(e =>
    c4Payload(e, 'is_recovery') === true
  );

  const unavailable = count(e =>
    c4WorkspaceReasonCodes(e).includes('MODEL_UNAVAILABLE')
  );

  const metric = (title, value, detail, tone) =>
    c4Metric(title, value, detail, tone);

  const cards = [
    metric(
      'Loaded records',
      events.length,
      'Current page evidence sample',
      'blue'
    ),
  ];

  if (route === 'c4-certificates') {
    const fingerprints = events.map(e =>
      c4Payload(e, 'certificate_fingerprint')
    ).filter(v => typeof v === 'string' && v.length > 0);

    cards.push(
      metric(
        'Observed fingerprints',
        new Set(fingerprints).size,
        'Distinct recorded fingerprints',
        'teal'
      ),
      metric(
        'With fingerprint',
        fingerprints.length,
        'Evidence records',
        'green'
      ),
      metric(
        'Without fingerprint',
        events.length - fingerprints.length,
        'Fingerprint not recorded',
        'neutral'
      )
    );

  } else if (route === 'c4-integrity') {
    for (const name of ['IDENTITY', 'AUTHENTICATION', 'INTEGRITY']) {
      const failures = count(e => {
        const checks = c4Payload(e, 'security_checks');

        return Array.isArray(checks) && checks.some(c =>
          c && c.name === name && c.status === 'FAIL'
        );
      });

      cards.push(metric(
        name + ' failures',
        failures,
        'Recorded check failures; may overlap',
        'red'
      ));
    }

  } else if (route === 'c4-replay') {
    cards.push(
      metric(
        'Idempotent retransmissions',
        duplicates,
        'Recorded duplicate confirmations',
        'purple'
      ),
      metric(
        'Recovery records',
        recovery,
        'Recorded recovery flag',
        'teal'
      ),
      metric(
        'Rejected',
        rejected,
        'Stored REJECT outcomes',
        'red'
      )
    );

  } else if (route === 'c4-anomalies') {
    const scored = count(e => {
      const score = c4Payload(e, 'behavioural_score');

      return typeof score === 'number'
        && Number.isFinite(score)
        && score >= 0
        && score <= 1;
    });

    cards.push(
      metric(
        'Recorded ML scores',
        scored,
        'Scored records, including retransmissions',
        'teal'
      ),
      metric(
        'Quarantined',
        quarantined,
        'Stored QUARANTINE outcomes',
        'amber'
      ),
      metric(
        'Model unavailable',
        unavailable,
        'Recorded unavailable-model reasons',
        'red'
      )
    );

  } else if (route === 'c4-quarantine') {
    const behavioral = count(e =>
      c4Payload(e, 'security_event_category')
        === 'BEHAVIORAL_QUARANTINE'
    );

    cards.push(
      metric(
        'Behavioral quarantine',
        behavioral,
        'Recorded security category',
        'amber'
      ),
      metric(
        'Model unavailable',
        unavailable,
        'Recorded reason code',
        'red'
      ),
      metric(
        'Duplicate records',
        duplicates,
        'Recorded duplicate flag; may overlap',
        'purple'
      )
    );

  } else {
    if (route === 'c4-devices') {
      const ids = events.map(e => e.device_id)
        .filter(id => typeof id === 'string' && id.length > 0);

      cards.push(metric(
        'Observed devices',
        new Set(ids).size,
        'Devices represented in loaded evidence',
        'teal'
      ));
    }

    cards.push(
      metric(
        'Accepted', accepted, 'Stored ACCEPT outcomes', 'green'
      ),
      metric(
        'Quarantined', quarantined,
        'Stored QUARANTINE outcomes', 'amber'
      ),
      metric(
        'Rejected', rejected, 'Stored REJECT outcomes', 'red'
      )
    );

    const other = events.length - accepted - rejected - quarantined;

    if (other > 0) {
      cards.push(metric(
        'Other outcomes',
        other,
        'Other or unavailable routing outcomes',
        'neutral'
      ));
    }
  }

  return h('div', 'c4-workspace-metrics', cards);
}

function c4WorkspaceGateBadge(event) {
  const result = c4Payload(event, 'mandatory_security_pass');

  if (result === true) return c4Badge('PASS', 'green');
  if (result === false) return c4Badge('FAIL', 'red');

  return c4Badge('NOT RECORDED', 'neutral');
}

function c4WorkspaceCoreTable(route, events) {
  const title = route === 'rejections'
    ? 'Rejected packet evidence'
    : 'Packet assessment history';

  return c4Panel(
    title,
    'Stored component evidence. No client-side trust decisions.',
    c4Table(
      [
        'Time', 'Zone', 'Device', 'Packet',
        'Outcome', 'Mandatory check', 'Reasons',
      ],
      events.map(e => [
        c4FmtTime(e.occurred_at),
        c4ZoneId(e),
        c4DeviceId(e),
        e.packet_id || 'Not recorded',
        c4OutcomeBadge(e),
        c4WorkspaceGateBadge(e),
        c4ReasonText(e),
      ])
    )
  );
}

export function c4RenderEvidenceWorkspace(
  route,
  rows,
  state,
  renderer = null,
  metadata = null
) {
  c4EnsureCss();

  if (
    !Array.isArray(rows)
    || rows.some(e => !e || typeof e !== 'object')
  ) {
    return c4Empty(
      'Stored evidence unavailable',
      'A valid evidence response is required.'
    );
  }

  const events = c4WorkspaceSubset(route, rows);
  const root = h('div', 'c4-view c4-evidence-workspace');

  if (metadata) {
    root.append(c4Note(
      'Source: ' + String(metadata.source_scope || 'Not reported')
      + ' | Stored evidence | Not a certified live safety feed'
    ));

    if (metadata.more_rows_possible) {
      root.append(c4Note(
        'Only a bounded recent evidence sample is available.',
        'notice--amber'
      ));
    }
  }

  root.append(c4Panel(
    'Evidence summary',
    'Counts describe records loaded for this page before local search filters.',
    c4WorkspaceMetrics(route, events)
  ));

  const controls = h('div', 'c4-alert-filters');
  const output = h('div', 'c4-workspace-results');
  const label = h('p', 'c4-alert-match-count');
  label.setAttribute('aria-live', 'polite');

  const fields = [];

  function c4AddSearch(title, key, placeholder) {
    const input = h('input', 'evidence-select c4-alert-input');

    input.type = 'search';
    input.placeholder = placeholder;
    input.maxLength = 256;
    input.value = state[key] || '';

    input.setAttribute('aria-label', title);

    input.addEventListener('input', () => {
      state[key] = input.value;
      c4UpdateWorkspace();
    });

    fields.push([key, input]);

    controls.append(h(
      'label', 'c4-alert-filter',
      h('span', '', title), input
    ));
  }

  function c4AddSelect(title, key, values) {
    const select = h('select', 'evidence-select c4-alert-select');

    select.setAttribute('aria-label', title);

    if (state[key] && !values.some(v => v[0] === state[key])) {
      values.push([
        state[key],
        state[key] + ' (not in current sample)',
      ]);
    }

    for (const [value, name] of values) {
      const option = h('option', '', name);
      option.value = value;
      select.append(option);
    }

    select.value = state[key] || '';

    select.addEventListener('change', () => {
      state[key] = select.value;
      c4UpdateWorkspace();
    });

    fields.push([key, select]);

    controls.append(h(
      'label', 'c4-alert-filter',
      h('span', '', title), select
    ));
  }

  c4AddSearch('Device ID', 'device', 'Search device ID');
  c4AddSearch('Packet ID', 'packet', 'Search packet ID');

  c4AddSelect('Routing outcome', 'outcome', [
    ['', 'All outcomes'],
    ['ACCEPT', 'Accepted'],
    ['QUARANTINE', 'Quarantined'],
    ['REJECT', 'Rejected'],
  ]);

  const reasons = [
    ...new Set(events.flatMap(c4WorkspaceReasonCodes))
  ].sort();

  c4AddSelect('Security reason', 'reason', [
    ['', 'All reason codes'],
    ...reasons.map(code => [code, code]),
  ]);

  const clear = h(
    'button',
    'button button--subtle c4-alert-clear',
    'Clear filters'
  );

  clear.type = 'button';

  clear.addEventListener('click', () => {
    for (const [key, field] of fields) {
      state[key] = '';
      field.value = '';
    }

    c4UpdateWorkspace();
  });

  controls.append(clear);

  function c4UpdateWorkspace() {
    const device = String(state.device || '').trim().toLowerCase();
    const packet = String(state.packet || '').trim().toLowerCase();

    const matches = events.filter(e =>
      (!device
        || String(c4DeviceId(e) || '').toLowerCase().includes(device))
      && (!packet
        || String(e.packet_id || '').toLowerCase().includes(packet))
      && (!state.outcome
        || c4Payload(e, 'routing_outcome') === state.outcome)
      && (!state.reason
        || c4WorkspaceReasonCodes(e).includes(state.reason))
    );

    label.textContent =
      `Showing ${matches.length} of ${events.length} loaded evidence records`;

    if (!matches.length) {
      output.replaceChildren(c4Empty(
        'No matching evidence records',
        'No loaded records match these filters. This is not a safe-state indication.'
      ));

      return;
    }

    output.replaceChildren(
      c4WorkspaceVisuals(route, matches),
      renderer
        ? renderer(matches)
        : c4WorkspaceCoreTable(route, matches)
    );
  }

  root.append(
    c4Panel(
      'Investigate stored evidence',
      '',
      controls,
      label
    ),
    output
  );

  c4UpdateWorkspace();

  return root;
}


// --- Filtered evidence visualizations --------------------------------------

function c4ChartCount(events, getLabels) {
  const counts = new Map();

  for (const e of events) {
    const labels = [...new Set(getLabels(e))];

    for (const label of labels) {
      counts.set(label, (counts.get(label) || 0) + 1);
    }
  }

  return [...counts.entries()].sort(
    (a, b) => b[1] - a[1] || String(a[0]).localeCompare(String(b[0]))
  );
}

function c4ChartField(event, key) {
  const value = c4Payload(event, key);

  return typeof value === 'string' && value.trim()
    ? value
    : 'NOT RECORDED';
}

function c4ChartTone(value) {
  if (['ACCEPT', 'TRUSTED', 'PASS'].includes(value)) {
    return 'green';
  }

  if ([
    'QUARANTINE',
    'SUSPICIOUS',
    'SKIPPED',
    'BEHAVIORAL_QUARANTINE',
  ].includes(value)) {
    return 'amber';
  }

  if ([
    'REJECT',
    'UNTRUSTED',
    'FAIL',
    'MANDATORY_SECURITY_FAILURE',
    'MODEL_UNAVAILABLE_QUARANTINE',
  ].includes(value)) {
    return 'red';
  }

  if (['NOT RECORDED', 'MISSING', 'OTHER'].includes(value)) {
    return 'neutral';
  }

  if (value === 'INVALID') return 'purple';

  return 'teal';
}

function c4ChartBars(title, subtitle, entries, fixedTone = null) {
  if (!entries.length) {
    return c4Panel(
      title,
      subtitle,
      c4Empty('No chart data', 'No matching recorded values are available.')
    );
  }

  const visible = entries.slice(0, 12);
  const maximum = Math.max(1, ...visible.map(entry => entry[1]));

  const rows = visible.map(([name, count]) => {
    const tone = fixedTone || c4ChartTone(name);

    const fill = h(
      'div',
      `c4-detail-chart-fill c4-detail-chart-fill--${tone}`
    );

    fill.style.width = `${100 * count / maximum}%`;

    const track = h('div', 'c4-detail-chart-track', fill);
    track.setAttribute('aria-hidden', 'true');

    return h(
      'div',
      'c4-detail-chart-row',
      h(
        'div',
        'c4-detail-chart-heading',
        h('span', '', name),
        h('strong', '', c4FmtCount(count))
      ),
      track
    );
  });

  return c4Panel(
    title,
    subtitle,
    h('div', 'c4-detail-chart', rows),
    entries.length > visible.length
      ? h(
          'p',
          'muted',
          `Showing ${visible.length} of ${entries.length} categories.`
        )
      : null
  );
}

function c4ChartStack(title, entries) {
  const total = entries.reduce((sum, entry) => sum + entry[1], 0);
  const track = h('div', 'c4-detail-chart-stack');

  track.setAttribute('aria-hidden', 'true');

  for (const [name, count] of entries) {
    if (!count || !total) continue;

    const segment = h(
      'div',
      `c4-detail-chart-fill c4-detail-chart-fill--${c4ChartTone(name)}`
    );

    segment.style.width = `${100 * count / total}%`;
    track.append(segment);
  }

  const legend = h(
    'div',
    'c4-detail-chart-legend',
    entries.map(([name, count]) =>
      h(
        'span',
        '',
        h(
          'i',
          `c4-detail-chart-dot c4-detail-chart-fill--${c4ChartTone(name)}`
        ),
        `${name}: `,
        h('strong', '', c4FmtCount(count))
      )
    )
  );

  return h(
    'div',
    'c4-detail-chart-card',
    h(
      'div',
      'c4-detail-chart-heading',
      h('strong', '', title),
      h('small', 'muted', `${total} assessments`)
    ),
    track,
    legend
  );
}

function c4ChartDeviceOutcomes(events) {
  const devices = aggregateDevices(events);

  const cards = devices.slice(0, 12).map(d =>
    c4ChartStack(d.device_id, [
      ['ACCEPT', d.accept],
      ['QUARANTINE', d.quarantine],
      ['REJECT', d.reject],
      ['OTHER', d.total - d.accept - d.quarantine - d.reject],
    ])
  );

  return c4Panel(
    'Device security outcomes',
    'Routing outcomes in the matching evidence sample, not permanent device trust scores.',
    h('div', 'c4-detail-chart-cards', cards),
    devices.length > 12
      ? h('p', 'muted', `Showing 12 of ${devices.length} device groups.`)
      : null
  );
}

function c4ChartIntegrityChecks(events) {
  const names = [
    'IDENTITY',
    'AUTHENTICATION',
    'INTEGRITY',
    'FRESHNESS',
    'REPLAY',
  ];

  const cards = names.map(name => {
    const counts = {
      PASS: 0,
      FAIL: 0,
      SKIPPED: 0,
      INVALID: 0,
      MISSING: 0,
    };

    for (const e of events) {
      const checks = c4Payload(e, 'security_checks');

      if (!Array.isArray(checks)) {
        counts.MISSING += 1;
        continue;
      }

      const matching = checks.filter(c => c && c.name === name);

      if (!matching.length) {
        counts.MISSING += 1;
      } else if (
        matching.length !== 1 ||
        !['PASS', 'FAIL', 'SKIPPED'].includes(matching[0].status)
      ) {
        counts.INVALID += 1;
      } else {
        counts[matching[0].status] += 1;
      }
    }

    return c4ChartStack(name, Object.entries(counts));
  });

  return c4Panel(
    'Mandatory security verification',
    'Check outcomes in the matching integrity evidence only. Skipped checks are not passes or failures.',
    h('div', 'c4-detail-chart-cards', cards)
  );
}

function c4ChartBehavioralProbabilities(events) {
  const bins = Array(10).fill(0);

  let scored = 0;
  let excluded = 0;

  for (const e of events) {
    const score = c4Payload(e, 'behavioural_score');

    if (
      c4Payload(e, 'mandatory_security_pass') !== true ||
      c4Payload(e, 'is_idempotent_duplicate') !== false ||
      c4Payload(e, 'security_event_category') === 'MODEL_UNAVAILABLE_QUARANTINE' ||
      c4WorkspaceReasonCodes(e).includes('MODEL_UNAVAILABLE') ||
      typeof score !== 'number' ||
      !Number.isFinite(score) ||
      score < 0 ||
      score > 1
    ) {
      excluded += 1;
      continue;
    }

    bins[Math.min(9, Math.floor(score * 10))] += 1;
    scored += 1;
  }

  if (!scored) {
    return c4Panel(
      'Behavioral score distribution',
      `${excluded} matching records excluded.`,
      c4Empty(
        'No eligible behavioral scores',
        'Valid scored, gate-passed, non-duplicate evidence is required.'
      )
    );
  }

  const entries = bins.map((count, index) => [
    `${(index / 10).toFixed(1)} - ${((index + 1) / 10).toFixed(1)}`,
    count,
  ]);

  return c4ChartBars(
    'Behavioral score distribution',
    `${scored} scored assessments; ${excluded} excluded. Lower bounds are included; upper bounds excluded except 1.0. Scores represent suspicious-class probability, not landslide risk or cryptographic security.`,
    entries,
    'teal'
  );
}

function c4WorkspaceVisuals(route, events) {
  if (!events.length) {
    return c4Empty(
      'No visualization data',
      'No matching stored evidence is available.'
    );
  }

  if (route === 'c4-devices') {
    return c4ChartDeviceOutcomes(events);
  }

  if (route === 'c4-integrity') {
    return c4ChartIntegrityChecks(events);
  }

  if (route === 'c4-anomalies') {
    return c4ChartBehavioralProbabilities(events);
  }

  if (route === 'c4-certificates') {
    const entries = c4ChartCount(events, e => {
      const fp = c4Payload(e, 'certificate_fingerprint');

      return [
        typeof fp === 'string' && /^[a-fA-F0-9]{64}$/.test(fp)
          ? fp.toLowerCase()
          : 'Missing or invalid fingerprint',
      ];
    });

    return c4ChartBars(
      'Certificate evidence distribution',
      'Assessment counts by recorded SHA-256 fingerprint, not current certificate lifecycle status.',
      entries,
      'teal'
    );
  }

  if (['rejections', 'security-alerts', 'c4-replay'].includes(route)) {
    const entries = c4ChartCount(events, e => {
      const reasons = c4WorkspaceReasonCodes(e);

      return reasons.length ? reasons : ['NOT RECORDED'];
    });

    return c4ChartBars(
      route === 'c4-replay'
        ? 'Recorded replay-related reasons'
        : 'Security reason distribution',
      'Matching assessments per reason code. One assessment may contain multiple reasons; reason counts may overlap.',
      entries,
      route === 'rejections' ? 'red' : 'teal'
    );
  }

  if (route === 'c4-assessments') {
    return c4ChartBars(
      'Trust label distribution',
      'Stored trust labels in the matching assessment sample.',
      c4ChartCount(events, e => [
        c4ChartField(e, 'trust_label'),
      ])
    );
  }

  if ([
    'c4-quarantine',
    'c4-evidence',
    'c4-events',
  ].includes(route)) {
    return c4ChartBars(
      route === 'c4-quarantine'
        ? 'Quarantine categories'
        : 'Security event categories',
      'Recorded event categories in the matching evidence sample.',
      c4ChartCount(events, e => [
        c4ChartField(e, 'security_event_category'),
      ])
    );
  }

  const outcomes = ['ACCEPT', 'QUARANTINE', 'REJECT'];
  const counts = outcomes.map(outcome => [
    outcome,
    events.filter(e => c4Payload(e, 'routing_outcome') === outcome).length,
  ]);

  counts.push([
    'OTHER',
    events.length - counts.reduce((sum, entry) => sum + entry[1], 0),
  ]);

  return c4Panel(
    'Routing outcome distribution',
    'Stored routing outcomes for matching assessments, including duplicate records where present.',
    c4ChartStack('Matching assessments', counts)
  );
}
