import { getJson } from '../../shared/api.js';

const ENDPOINT =
    '/api/c3/dashboard/research/predictions';

function h(tag, className = '', ...children) {
    const node = document.createElement(tag);

    if (className) node.className = className;

    for (const child of children.flat(Infinity)) {
        if (child === null || child === undefined) continue;

        node.append(
            child instanceof Node
                ? child
                : document.createTextNode(String(child))
        );
    }

    return node;
}

function num(value, digits = 6) {
    return typeof value === 'number' &&
        Number.isFinite(value)

        ? value.toLocaleString('en-GB', {
            maximumFractionDigits: digits,
        })

        : '—';
}

function metric(title, value, description) {
    return h(
        'div',
        'metric',
        h('span', '', title),
        h('strong', '', value),
        h('small', '', description)
    );
}

function table(headers, rows) {
    return h(
        'div',
        'table-wrap',

        h(
            'table',
            'data-table',

            h(
                'thead',
                '',
                h(
                    'tr',
                    '',
                    headers.map(value => h('th', '', value))
                )
            ),

            h(
                'tbody',
                '',
                rows.map(row => h(
                    'tr',
                    '',
                    row.map(value => h('td', '', value))
                ))
            )
        )
    );
}

function createChart(records, series, unit) {
    const canvas = h(
        'canvas',
        'c3-trajectory-chart'
    );

    canvas.width = 1100;
    canvas.height = 360;

    canvas.setAttribute('role', 'img');

    canvas.setAttribute(
        'aria-label',
        series.map(item => item.label).join(', ')
        + ' by historical target time'
    );

    const times = records
        .map(record => Date.parse(record.target_at))
        .filter(Number.isFinite);

    const values = records.flatMap(record =>
        series.map(item => record[item.key])
    ).filter(value =>
        typeof value === 'number' &&
        Number.isFinite(value)
    );

    if (!times.length || !values.length) {
        return h(
            'div',
            'empty-state',
            'No numerical records to plot.'
        );
    }

    const ctx = canvas.getContext('2d');

    if (!ctx) {
        return h(
            'p',
            'muted',
            'Chart unavailable. Values are listed in the table.'
        );
    }

    const left = 100;
    const right = 35;
    const top = 55;
    const bottom = 65;

    const width =
        canvas.width - left - right;

    const height =
        canvas.height - top - bottom;

    const minTime = Math.min(...times);

    const maxTime = Math.max(...times);

    let minValue = Math.min(...values);

    let maxValue = Math.max(...values);

    const padding = minValue === maxValue

        ? Math.max(
            Math.abs(minValue) * 0.05,
            0.0001
        )

        : (maxValue - minValue) * 0.08;

    minValue -= padding;
    maxValue += padding;

    const x = timestamp =>
        maxTime === minTime

            ? left + width / 2

            : left +
            (timestamp - minTime) /
            (maxTime - minTime) * width;

    const y = value =>
        top + height -
        (value - minValue) /
        (maxValue - minValue) * height;

    ctx.fillStyle = '#ffffff';

    ctx.fillRect(
        0,
        0,
        canvas.width,
        canvas.height
    );

    ctx.font = '13px system-ui';

    ctx.textAlign = 'right';

    for (let index = 0; index <= 5; index++) {
        const value =
            minValue + (maxValue - minValue) * index / 5;

        const py = y(value);

        ctx.strokeStyle = '#e2e8f0';

        ctx.beginPath();
        ctx.moveTo(left, py);
        ctx.lineTo(left + width, py);
        ctx.stroke();

        ctx.fillStyle = '#64748b';

        ctx.fillText(
            num(value),
            left - 12,
            py + 4
        );
    }

    ctx.textAlign = 'center';

    for (let index = 0; index <= 4; index++) {
        const timestamp =
            minTime + (maxTime - minTime) * index / 4;

        const date = new Date(timestamp);

        const text = date.toISOString().slice(0, 10);

        ctx.fillText(
            text,
            x(timestamp),
            top + height + 23
        );
    }

    ctx.fillText(
        'Historical target date (UTC)',
        left + width / 2,
        canvas.height - 12
    );

    // Discrete points preserve missing intervals.
    // No invented intermediate predictions are plotted.

    series.forEach((item, index) => {
        ctx.fillStyle = item.color;

        for (const record of records) {
            const value = record[item.key];

            const timestamp = Date.parse(
                record.target_at
            );

            if (
                typeof value !== 'number' ||
                !Number.isFinite(value) ||
                !Number.isFinite(timestamp)
            ) {
                continue;
            }

            ctx.beginPath();

            ctx.arc(
                x(timestamp),
                y(value),
                3,
                0,
                Math.PI * 2
            );

            ctx.fill();
        }

        const legendX =
            left + index * 260;

        ctx.fillRect(
            legendX,
            20,
            12,
            12
        );

        ctx.textAlign = 'left';

        ctx.fillStyle = '#334155';

        ctx.fillText(
            item.label,
            legendX + 20,
            31
        );
    });

    ctx.fillStyle = '#64748b';

    ctx.fillText(
        `Unit: ${unit ?? 'Unavailable'}`,
        left,
        49
    );

    return canvas;
}

export function renderResearchPredictions(report) {
    const sensors =
        report.sensor_capabilities ?? [];

    const root = h(
        'section',
        'panel',

        h(
            'h2',
            '',
            'Prediction vs Actual'
        ),

        h(
            'p',
            'muted',
            'Archived independent test observations, selected model predictions and persistence baseline.'
        )
    );

    if (!sensors.length) {
        root.append(
            h(
                'div',
                'empty-state',
                'No evaluated research sensors are available.'
            )
        );

        return root;
    }

    const sensorSelect = h(
        'select',
        'evidence-select'
    );

    const horizonSelect = h(
        'select',
        'evidence-select'
    );

    const start = h(
        'input',
        'evidence-select'
    );

    start.type = 'date';

    const end = h(
        'input',
        'evidence-select'
    );

    end.type = 'date';

    const loadButton = h(
        'button',
        'button',
        'Load predictions'
    );

    loadButton.type = 'button';

    const results = h(
        'div',
        'page-content'
    );

    let offset = 0;

    const limit = 300;

    let requestId = 0;

    for (const sensor of sensors) {
        const option = h(
            'option',
            '',
            `${sensor.sensor_instance_id} — ${sensor.family}`
        );

        option.value =
            sensor.sensor_instance_id;

        sensorSelect.append(option);
    }

    function refreshHorizonOptions() {
        const sensor = sensors.find(item =>
            item.sensor_instance_id === sensorSelect.value
        );

        horizonSelect.replaceChildren();

        for (const seconds of (
            sensor?.planned_horizons_seconds ?? []
        )) {
            const option = h(
                'option',
                '',
                `${seconds / 3600} hours`
            );

            option.value = String(seconds);

            horizonSelect.append(option);
        }
    }

    function field(title, input) {
        return h(
            'label',
            'evidence-filter',
            h('span', '', title),
            input
        );
    }

    function renderResult(data) {
        const metrics = data.metrics ?? {};
        const records = data.records ?? [];

        const coverage =
            typeof metrics.archived_record_coverage === 'number'

                ? `${num(metrics.archived_record_coverage * 100, 2)}%`

                : '—';

        const improvement =
            typeof metrics.matched_persistence_improvement_percent === 'number'

                ? `${num(metrics.matched_persistence_improvement_percent, 2)}%`

                : '—';

        const previous = h(
            'button',
            'button button--subtle',
            'Previous page'
        );

        const next = h(
            'button',
            'button button--subtle',
            'Next page'
        );

        previous.type = 'button';
        next.type = 'button';

        previous.disabled = data.offset === 0;

        next.disabled = !data.has_more;

        previous.addEventListener('click', () => {
            offset = Math.max(
                0,
                data.offset - limit
            );

            load();
        });

        next.addEventListener('click', () => {
            offset =
                data.offset + data.returned_record_count;

            load();
        });

        results.replaceChildren(
            h(
                'p',
                'muted',
                'Metrics apply to the complete selected date window. Charts and table display one page of the matching archive records.'
            ),

            h(
                'div',
                'metrics',

                metric(
                    'Matching archived records',
                    num(data.total_matching_records, 0),
                    'Selected sensor and horizon'
                ),

                metric(
                    'Mean absolute error',
                    num(metrics.mae),
                    data.canonical_unit ?? 'Unavailable'
                ),

                metric(
                    'Root mean squared error',
                    num(metrics.rmse),
                    data.canonical_unit ?? 'Unavailable'
                ),

                metric(
                    'Mean signed error',
                    num(metrics.bias),
                    'Prediction minus actual'
                ),

                metric(
                    'Archived record coverage',
                    coverage,
                    'Scored records in the selected window'
                ),

                metric(
                    'Persistence improvement',
                    improvement,
                    'Matched-target MAE comparison'
                )
            ),

            h(
                'h3',
                '',
                'Observed and predicted values'
            ),

            createChart(
                records,

                [
                    {
                        key: 'actual_value',
                        label: 'Actual observation',
                        color: '#334155',
                    },
                    {
                        key: 'predicted_value',
                        label: 'Selected model',
                        color: '#168b87',
                    },
                    {
                        key: 'persistence_prediction',
                        label: 'Persistence baseline',
                        color: '#d1953f',
                    },
                ],

                data.canonical_unit
            ),

            h(
                'h3',
                '',
                'Historical forecast errors'
            ),

            createChart(
                records,

                [
                    {
                        key: 'absolute_error',
                        label: 'Absolute error',
                        color: '#d1953f',
                    },
                    {
                        key: 'signed_error',
                        label: 'Signed error',
                        color: '#168b87',
                    },
                ],

                data.canonical_unit
            ),

            h(
                'div',
                'evidence-toolbar',

                previous,

                next,

                h(
                    'span',
                    'muted',

                    records.length
                        ? `Showing ${data.offset + 1}–${data.offset + records.length
                        } of ${data.total_matching_records}`

                        : 'No matching records'
                )
            ),

            table(
                [
                    'Target time (UTC)',
                    'Selected model',
                    'Actual',
                    'Predicted',
                    'Persistence',
                    'Absolute error',
                    'Signed error',
                    'Evaluation',
                ],

                records.map(record => [
                    record.target_at,
                    record.selected_model ?? 'Abstained',
                    num(record.actual_value),
                    num(record.predicted_value),
                    num(record.persistence_prediction),
                    num(record.absolute_error),
                    num(record.signed_error),
                    record.scored
                        ? 'Scored'
                        : 'Unscored',
                ])
            )
        );
    }

    async function load() {
        const currentRequest = ++requestId;

        if (!root.isConnected) return;

        if (
            start.value &&
            end.value &&
            start.value > end.value
        ) {
            results.replaceChildren(
                h(
                    'div',
                    'notice notice--amber',
                    'Start date must not be later than end date.'
                )
            );

            return;
        }

        loadButton.disabled = true;

        loadButton.textContent = 'Loading...';

        results.replaceChildren(
            h(
                'p',
                'muted',
                'Reading archived research predictions...'
            )
        );

        const params = new URLSearchParams({
            run_id: report.run_id,
            sensor_instance_id: sensorSelect.value,
            horizon_seconds: horizonSelect.value,
            limit: String(limit),
            offset: String(offset),
        });

        if (start.value) {
            params.set('start_date', start.value);
        }

        if (end.value) {
            params.set('end_date', end.value);
        }

        try {
            const data = await getJson(
                `${ENDPOINT}?${params.toString()}`
            );

            if (
                currentRequest !== requestId ||
                !root.isConnected
            ) {
                return;
            }

            if (
                data.production_approval !== false ||
                data.data_purpose !== 'RESEARCH' ||
                data.run_id !== report.run_id
            ) {
                throw new Error(
                    'Research prediction identity mismatch'
                );
            }

            if (
                data.status !== 'RESEARCH_PREDICTIONS_AVAILABLE'
            ) {
                results.replaceChildren(
                    h(
                        'div',
                        'empty-state',
                        'No matching archived predictions.'
                    )
                );

                return;
            }

            renderResult(data);

        } catch (error) {
            if (
                currentRequest === requestId &&
                root.isConnected
            ) {
                results.replaceChildren(
                    h(
                        'div',
                        'notice notice--amber',
                        `Prediction archive unavailable: ${error.message}`
                    )
                );
            }

        } finally {
            if (currentRequest === requestId) {
                loadButton.disabled = false;

                loadButton.textContent =
                    'Load predictions';
            }
        }
    }

    function invalidateResults() {
        requestId += 1;

        offset = 0;

        loadButton.disabled = false;

        loadButton.textContent = 'Load predictions';

        results.replaceChildren(
            h(
                'div',
                'notice',
                'Filters changed. Click Load predictions to view the selected research records.'
            )
        );
    }

    sensorSelect.addEventListener(
        'change',
        () => {
            refreshHorizonOptions();

            invalidateResults();
        }
    );

    horizonSelect.addEventListener(
        'change',
        invalidateResults
    );

    start.addEventListener(
        'change',
        invalidateResults
    );

    end.addEventListener(
        'change',
        invalidateResults
    );

    loadButton.addEventListener(
        'click',
        () => {
            offset = 0;

            load();
        }
    );

    refreshHorizonOptions();

    root.append(
        h(
            'div',
            'evidence-toolbar',

            field('Research sensor', sensorSelect),

            field('Forecast horizon', horizonSelect),

            field('Start date (UTC)', start),

            field('End date (UTC)', end),

            loadButton
        ),

        results
    );

    queueMicrotask(load);

    return root;
}