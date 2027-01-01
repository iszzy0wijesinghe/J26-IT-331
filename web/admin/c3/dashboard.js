import { getJson } from '../../shared/api.js';

const CONFIG = Object.freeze({
  apiBase: '/api/c3/dashboard',
  refreshIntervalMs: 30000,
  timezone: 'Asia/Colombo',
});

const RESOURCES = Object.freeze([
  'overview',
  'timeline',
  'readiness',
  'scheduler',
]);

function element(tag, className = '', ...children) {
  const node = document.createElement(tag);

  if (className) {
    node.className = className;
  }

  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined) {
      continue;
    }

    node.append(
      child instanceof Node
        ? child
        : document.createTextNode(String(child))
    );
  }

  return node;
}

function humanize(value) {
  if (value === null || value === undefined || value === '') {
    return 'Unavailable';
  }

  return String(value)
    .replaceAll('_', ' ')
    .toLowerCase()
    .replace(/^./, character => character.toUpperCase());
}

function numeric(value, decimals = 4) {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    return '—';
  }

  return value.toLocaleString('en-GB', {
    maximumFractionDigits: decimals,
  });
}

function timestamp(value, timezone = CONFIG.timezone) {
  if (!value) {
    return 'Unavailable';
  }

  const date = new Date(value);

  if (!Number.isFinite(date.getTime())) {
    return 'Unavailable';
  }

  try {
    return new Intl.DateTimeFormat('en-GB', {
      timeZone: timezone,
      year: 'numeric',
      month: 'short',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    }).format(date);
  } catch {
    return 'Unavailable';
  }
}

function duration(seconds) {
  if (
    typeof seconds !== 'number' ||
    !Number.isFinite(seconds) ||
    seconds < 0
  ) {
    return 'Unavailable';
  }

  if (seconds < 60) {
    return `${numeric(seconds, 0)} seconds`;
  }

  if (seconds < 3600) {
    return `${numeric(seconds / 60, 1)} minutes`;
  }

  if (seconds < 86400) {
    return `${numeric(seconds / 3600, 2)} hours`;
  }

  return `${numeric(seconds / 86400, 2)} days`;
}

function horizonLabel(seconds) {
  if (
    typeof seconds !== 'number' ||
    !Number.isFinite(seconds) ||
    seconds <= 0
  ) {
    return '—';
  }

  if (seconds % 86400 === 0) {
    return `${seconds / 86400}d`;
  }

  if (seconds % 3600 === 0) {
    return `${seconds / 3600}h`;
  }

  if (seconds % 60 === 0) {
    return `${seconds / 60}m`;
  }

  return `${seconds}s`;
}

function yesNo(value) {
  if (value === true) {
    return 'Yes';
  }

  if (value === false) {
    return 'No';
  }

  return 'Unavailable';
}

function badge(label, kind = 'neutral') {
  return element(
    'span',
    `pill pill--${kind}`,
    label
  );
}

function statusBadge(status) {
  const value = String(status ?? 'UNAVAILABLE');

  let kind = 'neutral';

  if (
    /FAILED|STALE|ERROR|BLOCKED|REJECTED|INVALID/.test(value)
  ) {
    kind = 'amber';
  } else if (
    value === 'COMPLETED' ||
    value === 'VERIFIED' ||
    value === 'FRESH'
  ) {
    kind = 'green';
  } else if (
    /AVAILABLE|READY/.test(value) &&
    !/^NO_|^UN|MISSING/.test(value)
  ) {
    kind = 'info';
  }

  return badge(humanize(value), kind);
}

function panel(title, description, ...children) {
  return element(
    'section',
    'panel',
    element('h2', '', title),
    description
      ? element('p', 'muted', description)
      : null,
    children
  );
}

function metric(label, value, description) {
  return element(
    'div',
    'metric',
    element('span', '', label),
    element('strong', '', value),
    element('small', '', description)
  );
}

function notice(message, warning = false) {
  return element(
    'div',
    warning ? 'notice notice--amber' : 'notice',
    message
  );
}

function emptyState(title, description) {
  return element(
    'div',
    'empty-state',
    element('h3', '', title),
    element('p', 'muted', description)
  );
}

function statusLine(label, value) {
  return element(
    'div',
    'status-line',
    element('span', '', label),
    value
  );
}

function statusList(rows) {
  return element(
    'div',
    'status-list',
    rows.map(([label, value]) =>
      statusLine(label, value)
    )
  );
}

function dataTable(headers, rows) {
  const table = element('table', 'data-table');

  const header = element(
    'tr',
    '',
    headers.map(value =>
      element('th', '', value)
    )
  );

  table.append(
    element('thead', '', header)
  );

  const body = element('tbody');

  for (const row of rows) {
    body.append(
      element(
        'tr',
        '',
        row.map(value =>
          element('td', '', value)
        )
      )
    );
  }

  table.append(body);

  return element(
    'div',
    'table-wrap',
    table
  );
}

function selectFilter(label, options, value, onChange) {
  const select = element(
    'select',
    'evidence-select'
  );

  for (const [optionValue, optionLabel] of options) {
    const option = element(
      'option',
      '',
      optionLabel
    );

    option.value = optionValue;

    select.append(option);
  }

  const available = options.some(
    ([optionValue]) => optionValue === value
  );

  select.value = available ? value : '';

  select.addEventListener('change', () => {
    onChange(select.value);
  });

  return element(
    'label',
    'evidence-filter',
    element('span', '', label),
    select
  );
}

function getForecastPoints(timeline, elapsedMs = 0) {
  if (!timeline) {
    return [];
  }

  if (
    timeline.publication_verified !== true ||
    timeline.forecast_freshness !== 'FRESH' ||
    timeline.production_approval !== false ||
    timeline.automatic_warning_authorized !== false
  ) {
    return [];
  }

  const cutoff = Date.parse(
    timeline.dashboard_as_of
  );

  if (!Number.isFinite(cutoff)) {
    return [];
  }

  const currentTime = cutoff + elapsedMs;

  const age = timeline.forecast_age_seconds;

  const maximumAge = timeline.maximum_forecast_age_seconds;

  if (
    typeof age !== 'number' ||
    typeof maximumAge !== 'number' ||
    !Number.isFinite(age) ||
    !Number.isFinite(maximumAge) ||
    age < 0 ||
    maximumAge <= 0 ||
    age + elapsedMs / 1000 > maximumAge
  ) {
    return [];
  }

  if (!Array.isArray(timeline.days)) {
    return [];
  }

  const points = [];

  for (const day of timeline.days) {
    if (!Array.isArray(day.forecast_points)) {
      continue;
    }

    for (const point of day.forecast_points) {
      const targetTime = Date.parse(
        point.target_at
      );

      if (
        !Number.isFinite(targetTime) ||
        targetTime <= currentTime ||
        point.production_approval !== false ||
        !['ENVIRONMENTAL', 'LANDSLIDE'].includes(point.kind) ||
        typeof point.zone_id !== 'string' ||
        typeof point.horizon_seconds !== 'number' ||
        !Number.isInteger(point.horizon_seconds) ||
        point.horizon_seconds <= 0
      ) {
        continue;
      }

      if (
        point.kind === 'ENVIRONMENTAL' &&
        (
          typeof point.predicted_value !== 'number' ||
          !Number.isFinite(point.predicted_value)
        )
      ) {
        continue;
      }

      if (
        point.kind === 'LANDSLIDE' &&
        (
          typeof point.landslide_development_score !== 'number' ||
          !Number.isFinite(point.landslide_development_score) ||
          point.landslide_development_score < 0 ||
          point.landslide_development_score > 1
        )
      ) {
        continue;
      }

      points.push({
        ...point,
        target_local_date:
          point.target_local_date ?? day.local_date,
      });
    }
  }

  return points.sort(
    (left, right) =>
      Date.parse(left.target_at) -
      Date.parse(right.target_at)
  );
}

function uniqueSorted(values) {
  return [
    ...new Set(
      values.filter(
        value =>
          value !== null &&
          value !== undefined &&
          value !== ''
      )
    ),
  ].sort();
}

function renderOverview(overview, readiness, points) {
  const horizons = points.map(
    point => point.horizon_seconds
  );

  const maximumHorizon = horizons.length
    ? Math.max(...horizons)
    : null;

  const zoneCount = new Set(
    points.map(point => point.zone_id)
  ).size;

  return element(
    'div',
    'metrics',

    metric(
      'Available forecast points',
      overview ? numeric(points.length, 0) : '—',
      'Development forecasts only'
    ),

    metric(
      'Maximum available horizon',
      horizonLabel(maximumHorizon),
      'Based on actual available forecasts'
    ),

    metric(
      'Forecast zones',
      overview ? numeric(zoneCount, 0) : '—',
      'Zones with available forecast points'
    ),

    metric(
      'Registered sensors',
      numeric(readiness?.registered_sensor_count, 0),
      'Last reported sensor snapshot'
    )
  );
}

function renderPublication(overview) {
  if (!overview) {
    return panel(
      'Forecast publication',
      '',
      emptyState(
        'Publication unavailable',
        'The dashboard could not retrieve the overview report.'
      )
    );
  }

  return panel(
    'Forecast publication',
    'Verified publication metadata from the C3 backend.',

    statusList([
      [
        'Publication status',
        statusBadge(overview.status),
      ],
      [
        'Source origin',
        humanize(overview.source_origin),
      ],
      [
        'Publication integrity verified',
        yesNo(overview.publication_verified),
      ],
      [
        'Forecast freshness',
        statusBadge(overview.forecast_freshness),
      ],
      [
        'Forecast origin',
        timestamp(
          overview.forecast_origin,
          overview.timezone
        ),
      ],
      [
        'Published at',
        timestamp(
          overview.published_at,
          overview.timezone
        ),
      ],
      [
        'Forecast age at API read',
        duration(overview.forecast_age_seconds),
      ],
      [
        'Maximum permitted age',
        duration(overview.maximum_forecast_age_seconds),
      ],
      [
        'Published forecast count',
        numeric(
          overview.published_available_forecast_count,
          0
        ),
      ],
      [
        'Forecasting cycle',
        statusBadge(overview.cycle_status),
      ],
    ])
  );
}

function renderPipeline(overview) {
  if (!overview) {
    return panel(
      'Forecast pipeline',
      '',
      emptyState(
        'Pipeline status unavailable',
        'No overview report was returned.'
      )
    );
  }

  return panel(
    'Forecast pipeline',
    'Last published forecasting cycle.',

    statusList([
      [
        'Golden sensor snapshot',
        statusBadge(overview.sensor_snapshot_status),
      ],
      [
        'Cross-sensor features',
        statusBadge(overview.cross_sensor_snapshot_status),
      ],
      [
        'Adaptive threshold learning',
        statusBadge(overview.threshold_learning_status),
      ],
      [
        'Model lifecycle inference',
        statusBadge(overview.lifecycle_inference_status),
      ],
      [
        'Dynamic horizons enabled',
        yesNo(overview.dynamic_horizon_enabled),
      ],
      [
        'Production approval',
        overview.production_approval === false
          ? badge('Not approved', 'amber')
          : badge('Not established', 'neutral'),
      ],
      [
        'Automatic warnings',
        overview.automatic_warning_authorized === false
          ? badge('Not authorized', 'amber')
          : badge('Not established', 'neutral'),
      ],
    ])
  );
}

function renderTimeline(
  timeline,
  points,
  filters,
  updateFilter
) {
  if (!timeline) {
    return panel(
      'Future forecast timeline',
      '',
      emptyState(
        'Timeline unavailable',
        'The dashboard could not retrieve the timeline report.'
      )
    );
  }

  const zoneOptions = [
    ['', 'All zones'],
    ...uniqueSorted(
      points.map(point => point.zone_id)
    ).map(value => [value, value]),
  ];

  const dateOptions = [
    ['', 'All available dates'],
    ...uniqueSorted(
      points.map(point => point.target_local_date)
    ).map(value => [value, value]),
  ];

  const kindOptions = [
    ['', 'All forecast types'],
    ['ENVIRONMENTAL', 'Environmental forecasts'],
    ['LANDSLIDE', 'Landslide development scores'],
  ];

  if (!zoneOptions.some(([value]) => value === filters.zone)) {
    filters.zone = '';
  }

  if (!dateOptions.some(([value]) => value === filters.date)) {
    filters.date = '';
  }

  const toolbar = element(
    'div',
    'evidence-toolbar',

    selectFilter(
      'Monitoring zone',
      zoneOptions,
      filters.zone,
      value => updateFilter('zone', value)
    ),

    selectFilter(
      'Forecast date',
      dateOptions,
      filters.date,
      value => updateFilter('date', value)
    ),

    selectFilter(
      'Forecast type',
      kindOptions,
      filters.kind,
      value => updateFilter('kind', value)
    )
  );

  const filtered = points.filter(point => {
    return (
      (!filters.zone || point.zone_id === filters.zone) &&
      (!filters.date || point.target_local_date === filters.date) &&
      (!filters.kind || point.kind === filters.kind)
    );
  });

  const supportedHorizons = [
    ...new Set(
      points.map(point => point.horizon_seconds)
    ),
  ].sort((left, right) => left - right);

  const horizonChips = supportedHorizons.length

    ? element(
        'div',
        'chip-row',
        supportedHorizons.map(
          value => badge(horizonLabel(value), 'info')
        )
      )

    : element(
        'p',
        'muted',
        'No currently available forecast horizons.'
      );

  const content = element(
    'div',
    'page-content',

    statusList([
      [
        'Timeline status at API read',
        statusBadge(timeline.status),
      ],
      [
        'Source',
        humanize(timeline.source_origin),
      ],
      [
        'Timezone',
        timeline.timezone ?? CONFIG.timezone,
      ],
      [
        'Available forecast horizons',
        horizonChips,
      ],
      [
        'Matching forecast points',
        numeric(filtered.length, 0),
      ],
    ]),

    toolbar
  );

  if (!filtered.length) {
    const stale =
      timeline.forecast_freshness === 'STALE';

    content.append(
      emptyState(
        stale
          ? 'Forecast publication is stale'
          : points.length
            ? 'No matching forecast points'
            : 'No active forecasts',

        stale
          ? 'Previous forecasts are not displayed as current forecasts. A fresh, verified publication is required.'
          : points.length
            ? 'Change the zone, date or forecast-type filters.'
            : 'No eligible active forecast points are available.'
      )
    );

    return panel(
      'Future forecast timeline',
      'Forecasts are displayed only at supported target times.',
      content
    );
  }

  const dates = uniqueSorted(
    filtered.map(point => point.target_local_date)
  );

  for (const date of dates) {
    const daily = filtered.filter(
      point => point.target_local_date === date
    );

    const rows = daily.map(point => {
      const environmental =
        point.kind === 'ENVIRONMENTAL';

      const value = environmental

        ? numeric(point.predicted_value, 6)

        : numeric(
            point.landslide_development_score,
            4
          );

      return [
        timestamp(
          point.target_at,
          timeline.timezone
        ),

        horizonLabel(point.horizon_seconds),

        point.zone_id,

        point.sensor_instance_id ?? 'Zone-level',

        environmental
          ? humanize(point.family)
          : 'Landslide development score',

        value,

        environmental
          ? point.canonical_unit ?? 'Unavailable'
          : 'Unverified score (0–1)',

        badge('Development', 'info'),
      ];
    });

    content.append(
      element(
        'section',
        '',

        element('h3', '', date),

        dataTable(
          [
            'Target time',
            'Horizon',
            'Zone',
            'Sensor',
            'Forecast variable',
            'Predicted value',
            'Unit / interpretation',
            'Status',
          ],
          rows
        )
      )
    );
  }

  content.append(
    notice(
      'Landslide development scores are not field-verified landslide probabilities. Missing or unsupported forecasts do not indicate safe conditions.',
      true
    )
  );

  return panel(
    'Future forecast timeline',
    'Discrete forecast points grouped by local target date. No interpolation or extrapolation is performed.',
    content
  );
}

function renderReadiness(readiness) {
  if (!readiness) {
    return panel(
      'Sensor and feature readiness',
      '',
      emptyState(
        'Readiness unavailable',
        'The dashboard could not retrieve the sensor readiness report.'
      )
    );
  }

  const fraction =
    readiness.primary_sensor_ready_fraction;

  const coverage =
    typeof fraction === 'number' &&
    Number.isFinite(fraction) &&
    fraction >= 0 &&
    fraction <= 1

      ? `${numeric(fraction * 100, 1)}%`

      : 'Unavailable';

  const rows = [
    [
      'Registered sensors',
      numeric(readiness.registered_sensor_count, 0),
    ],
    [
      'Enabled primary sensors',
      numeric(readiness.enabled_primary_sensor_count, 0),
    ],
    [
      'Ready primary sensors',
      numeric(readiness.ready_primary_sensor_count, 0),
    ],
    [
      'Unready primary sensors',
      numeric(readiness.unready_primary_sensor_count, 0),
    ],
    [
      'Enabled backup sensors',
      numeric(readiness.enabled_backup_sensor_count, 0),
    ],
    [
      'Ready backup sensors',
      numeric(readiness.ready_backup_sensor_count, 0),
    ],
    [
      'Primary readiness coverage',
      coverage,
    ],
    [
      'Source evidence points',
      numeric(readiness.source_evidence_point_count, 0),
    ],
    [
      'Generated sensor feature rows',
      numeric(readiness.generated_feature_row_count, 0),
    ],
    [
      'Generated zone feature rows',
      numeric(readiness.generated_zone_feature_row_count, 0),
    ],
    [
      'Available features',
      numeric(readiness.total_available_features, 0),
    ],
    [
      'Missing features',
      numeric(readiness.total_missing_features, 0),
    ],
    [
      'Rejected records',
      numeric(readiness.rejected_record_count, 0),
    ],
    [
      'Unknown sensor histories',
      numeric(readiness.unknown_history_count, 0),
    ],
  ];

  return panel(
    'Sensor and feature readiness',
    'Counts describe the last reported snapshot, not independently verified current device connectivity.',

    element(
      'div',
      'page-content',

      statusList([
        [
          'Readiness status',
          statusBadge(readiness.status),
        ],
        [
          'Source',
          humanize(readiness.source_origin),
        ],
        [
          'Snapshot integrity verified',
          yesNo(readiness.snapshot_verified),
        ],
        [
          'Snapshot freshness',
          statusBadge(readiness.snapshot_freshness),
        ],
        [
          'Current readiness verified',
          yesNo(readiness.current_sensor_readiness_verified),
        ],
        [
          'Snapshot timestamp',
          timestamp(readiness.snapshot_forecast_origin),
        ],
      ]),

      dataTable(
        ['Readiness measurement', 'Recorded value'],
        rows
      )
    )
  );
}

function renderScheduler(scheduler) {
  if (!scheduler) {
    return panel(
      'Autonomous scheduler',
      '',
      emptyState(
        'Scheduler report unavailable',
        'No scheduler response could be retrieved.'
      )
    );
  }

  return panel(
    'Autonomous scheduler',
    'Last recorded scheduler execution. This is not a live process heartbeat.',

    element(
      'div',
      'page-content',

      statusList([
        [
          'Recorded execution status',
          statusBadge(scheduler.status),
        ],
        [
          'Source origin',
          humanize(scheduler.source_origin),
        ],
        [
          'Currently running',
          scheduler.scheduler_running === true
            ? badge('Running', 'info')
            : scheduler.scheduler_running === false
              ? badge('Not running')
              : badge('Not independently verified'),
        ],
        [
          'Started at',
          timestamp(scheduler.started_at),
        ],
        [
          'Completed at',
          timestamp(scheduler.completed_at),
        ],
        [
          'Completed stages',
          numeric(scheduler.completed_stage_count, 0),
        ],
        [
          'Failed stages',
          numeric(scheduler.failed_stage_count, 0),
        ],
        [
          'Skipped stages',
          numeric(scheduler.skipped_stage_count, 0),
        ],
      ]),

      element(
        'p',
        'muted',
        'Scheduler run ID: ',
        scheduler.run_id ?? 'Unavailable'
      )
    )
  );
}

export function renderC3Dashboard() {
  const root = element(
    'div',
    'page-content'
  );

  const controls = element(
    'div',
    'evidence-toolbar'
  );

  const refreshButton = element(
    'button',
    'button',
    'Refresh dashboard'
  );

  refreshButton.type = 'button';

  const autoRefreshButton = element(
    'button',
    'button button--subtle',
    'Enable automatic refresh'
  );

  autoRefreshButton.type = 'button';

  autoRefreshButton.setAttribute(
    'aria-pressed',
    'false'
  );

  const updateLabel = element(
    'span',
    'muted',
    'Waiting for dashboard data...'
  );

  updateLabel.setAttribute(
    'role',
    'status'
  );

  controls.append(
    refreshButton,
    autoRefreshButton,
    updateLabel
  );

  const content = element(
    'div',
    'page-content'
  );

  root.append(
    controls,
    content
  );

  const state = {
    overview: null,
    timeline: null,
    readiness: null,
    scheduler: null,
    errors: [],
    lastRefresh: null,
    timelineReceivedAt: null,
    loading: false,
    filters: {
      zone: '',
      date: '',
      kind: '',
    },
  };

  let autoRefreshTimer = null;
  let expiryTimer = null;

  function currentPoints() {
    const elapsedMs = state.timelineReceivedAt === null

      ? 0

      : Math.max(
          0,
          performance.now() - state.timelineReceivedAt
        );

    return getForecastPoints(
      state.timeline,
      elapsedMs
    );
  }

  function updateFilter(name, value) {
    state.filters[name] = value;

    render();
  }

  function stopAutoRefresh() {
    if (autoRefreshTimer !== null) {
      clearInterval(autoRefreshTimer);
    }

    autoRefreshTimer = null;

    autoRefreshButton.textContent =
      'Enable automatic refresh';

    autoRefreshButton.setAttribute(
      'aria-pressed',
      'false'
    );
  }

  function render() {
    if (!root.isConnected) {
      return;
    }

    const points = currentPoints();

    const nodes = [];

    nodes.push(
      notice(
        'Read-only development dashboard. No automatic warnings, operational commands or production approvals are issued.',
        true
      )
    );

    if (state.errors.length) {
      nodes.push(
        notice(
          `Unavailable dashboard resources: ${state.errors.join(', ')}. Use Refresh dashboard to retry.`,
          true
        )
      );
    }

    if (
      state.overview?.forecast_freshness === 'STALE' ||
      state.timeline?.forecast_freshness === 'STALE'
    ) {
      nodes.push(
        notice(
          'The published forecast is stale. Outdated forecasts are not displayed as current forecasts.',
          true
        )
      );
    }

    if (
      state.overview &&
      state.timeline &&
      (
        state.overview.run_id !== state.timeline.run_id ||
        state.overview.source_origin !== state.timeline.source_origin
      )
    ) {
      nodes.push(
        notice(
          'Overview and timeline refer to different publications. Refresh again after the forecasting cycle completes.',
          true
        )
      );
    }

    nodes.push(
      renderOverview(
        state.timeline,
        state.readiness,
        points
      )
    );

    nodes.push(
      element(
        'div',
        'two-column',
        renderPublication(state.overview),
        renderPipeline(state.overview)
      )
    );

    nodes.push(
      renderTimeline(
        state.timeline,
        points,
        state.filters,
        updateFilter
      )
    );

    nodes.push(
      element(
        'div',
        'two-column',
        renderReadiness(state.readiness),
        renderScheduler(state.scheduler)
      )
    );

    content.replaceChildren(...nodes);
  }

  async function refresh() {
    if (
      state.loading ||
      !root.isConnected
    ) {
      return;
    }

    state.loading = true;

    refreshButton.disabled = true;
    refreshButton.textContent = 'Refreshing...';

    updateLabel.textContent =
      'Reading latest C3 reports...';

    // Clear the earlier timeline while requesting its replacement.
    // Failed requests must not leave an old forecast visible.

    for (const resource of RESOURCES) {
      state[resource] = null;
    }

    state.timelineReceivedAt = null;
    state.errors = [];

    content.replaceChildren(
      emptyState(
        'Loading C3 dashboard',
        'Reading existing verified backend reports.'
      )
    );

    try {
      const results = await Promise.allSettled(
        RESOURCES.map(async resource => {
          const response = await getJson(
            `${CONFIG.apiBase}/${resource}`
          );

          if (
            !response ||
            typeof response !== 'object' ||
            typeof response.status !== 'string'
          ) {
            throw new Error('Invalid dashboard response');
          }

          return {
            response,
            receivedAt: performance.now(),
          };
        })
      );

      if (!root.isConnected) {
        return;
      }

      results.forEach((result, index) => {
        const resource = RESOURCES[index];

        if (result.status === 'fulfilled') {
          state[resource] = result.value.response;

          if (resource === 'timeline') {
            state.timelineReceivedAt =
              result.value.receivedAt;
          }
        } else {
          state[resource] = null;
          state.errors.push(resource);

          console.error(
            `C3 dashboard ${resource}:`,
            result.reason
          );
        }
      });

      state.lastRefresh =
        new Date().toISOString();

      render();

      updateLabel.textContent =
        `Last dashboard refresh: ${
          timestamp(state.lastRefresh)
        }`;

    } catch (error) {
      state.errors = [...RESOURCES];

      content.replaceChildren(
        notice(
          'The C3 dashboard could not be loaded.',
          true
        )
      );

      updateLabel.textContent =
        'Dashboard refresh failed.';

      console.error(error);

    } finally {
      state.loading = false;

      refreshButton.disabled = false;

      refreshButton.textContent =
        'Refresh dashboard';
    }
  }

  refreshButton.addEventListener(
    'click',
    refresh
  );

  autoRefreshButton.addEventListener(
    'click',
    () => {
      if (autoRefreshTimer !== null) {
        stopAutoRefresh();

        return;
      }

      autoRefreshTimer = setInterval(() => {
        if (!root.isConnected) {
          stopAutoRefresh();

          return;
        }

        if (
          document.visibilityState === 'visible'
        ) {
          refresh();
        }
      }, CONFIG.refreshIntervalMs);

      autoRefreshButton.textContent =
        'Pause automatic refresh';

      autoRefreshButton.setAttribute(
        'aria-pressed',
        'true'
      );

      refresh();
    }
  );

  // Remove expired forecast points even with auto-refresh disabled.
  // This timer makes no API requests.

  let previousPointCount = 0;

  expiryTimer = setInterval(() => {
    if (!root.isConnected) {
      clearInterval(expiryTimer);

      stopAutoRefresh();

      return;
    }

    if (state.loading) {
      return;
    }

    const pointCount =
      currentPoints().length;

    if (pointCount !== previousPointCount) {
      previousPointCount = pointCount;

      render();
    }
  }, 1000);

  queueMicrotask(refresh);

  return root;
}