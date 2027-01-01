import { getJson } from '../../shared/api.js';
import { renderResearchPredictions } from './research_predictions.js';

const CONFIG = Object.freeze({
    endpoint: '/api/c3/dashboard/research',
});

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

function percent(value) {
    if (
        typeof value !== 'number' ||
        !Number.isFinite(value)
    ) {
        return '—';
    }

    return `${num(value * 100, 2)}%`;
}

function label(value) {
    return value === null || value === undefined

        ? 'Unavailable'

        : String(value).replaceAll('_', ' ');
}

function horizon(seconds) {
    if (
        typeof seconds !== 'number' ||
        !Number.isFinite(seconds)
    ) {
        return '—';
    }

    return `${num(seconds / 3600, 2)}h`;
}

function pill(value, kind = 'neutral') {
    return h(
        'span',
        `pill pill--${kind}`,
        value
    );
}

function panel(title, description, ...children) {
    return h(
        'section',
        'panel',
        h('h2', '', title),
        description
            ? h('p', 'muted', description)
            : null,
        children
    );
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

function empty(title, description) {
    return h(
        'div',
        'empty-state',
        h('h3', '', title),
        h('p', 'muted', description)
    );
}

function renderSummary(report) {
    const test = report.summary ?? {};
    const capability = report.capability ?? {};
    const training = report.model_training ?? {};

    return h(
        'div',
        'page-content',

        h(
            'section',
            'hero c3-research-hero',

            h(
                'div',
                '',
                h('div', 'eyebrow', 'HOLLIN HILL RESEARCH'),
                h('h2', '', 'Environmental Forecast Evaluation'),
                h(
                    'p',
                    '',
                    'Archived historical evidence from independent testing. Not live physical-device forecasts.'
                )
            ),

            h(
                'div',
                'chip-row',
                pill('RESEARCH ONLY', 'info'),
                report.artifact_consistency_verified
                    ? pill('ARTIFACT LINKS VERIFIED', 'green')
                    : pill('UNVERIFIED', 'amber')
            )
        ),

        h(
            'div',
            'metrics',

            metric(
                'Research sensors',
                num(capability.sensor_count, 0),
                'Recorded environmental sensors'
            ),

            metric(
                'Fitted ML candidates',
                num(training.fitted_candidate_count, 0),
                'Historical model training'
            ),

            metric(
                'Independent test predictions',
                num(test.scored_test_predictions, 0),
                'Successfully scored predictions'
            ),

            metric(
                'Independent test coverage',
                percent(test.overall_test_coverage),
                'Coverage, not prediction accuracy'
            ),

            metric(
                'Evaluated groups',
                num(test.target_group_count, 0),
                'Sensor and forecast-horizon groups'
            ),

            metric(
                'Passed research screening',
                num(capability.passed_group_count, 0),
                'Not production-approved models'
            ),

            metric(
                'Validation predictions',
                num(training.validation_prediction_count, 0),
                'Archived validation evidence'
            ),

            metric(
                'Maximum planned horizon',
                horizon(capability.maximum_planned_horizon_seconds),
                'Not a universal reliable horizon'
            )
        )
    );
}

function capabilityCell(sensor, seconds) {
    if (
        sensor.passed_horizons_seconds?.includes(seconds)
    ) {
        return pill('Passed', 'green');
    }

    if (
        sensor.review_required_horizons_seconds?.includes(seconds)
    ) {
        return pill('Review', 'amber');
    }

    if (
        sensor.abstained_horizons_seconds?.includes(seconds)
    ) {
        return pill('Abstained');
    }

    return pill('Unavailable');
}

function renderCapability(report) {
    const sensors =
        report.sensor_capabilities ?? [];

    const horizons =
        report.capability?.planned_horizons_seconds ?? [];

    const rows = sensors.map(sensor => [
        sensor.sensor_instance_id,
        label(sensor.family),

        ...horizons.map(seconds =>
            capabilityCell(sensor, seconds)
        ),

        horizon(sensor.maximum_passed_horizon_seconds),

        horizon(
            sensor.maximum_contiguous_grid_horizon_seconds
        ),
    ]);

    return panel(
        'Sensor forecast capability',
        'Each sensor is evaluated independently at each planned horizon.',

        table(
            [
                'Sensor',
                'Family',
                ...horizons.map(horizon),
                'Maximum passed',
                'Contiguous horizon',
            ],
            rows
        ),

        h(
            'p',
            'muted',
            'A passed longer horizon does not fill missing or failed shorter horizons.'
        )
    );
}

function renderScreening(report) {
    const capability = report.capability ?? {};

    const passed =
        capability.passed_group_count ?? 0;

    const review =
        capability.review_required_group_count ?? 0;

    const abstained =
        capability.abstained_group_count ?? 0;

    const total =
        passed + review + abstained;

    function bar(title, value, color) {
        const track = h('div', 'c3-bar-track');
        const fill = h('div', `c3-bar-fill ${color}`);

        fill.style.width = total
            ? `${value / total * 100}%`
            : '0%';

        track.append(fill);

        return h(
            'div',
            'c3-bar-row',
            h('span', '', title),
            track,
            h('strong', '', num(value, 0))
        );
    }

    return panel(
        'Independent test screening',
        'Historical screening status across evaluated sensor–horizon groups.',

        bar('Passed', passed, 'c3-bar-green'),
        bar('Review required', review, 'c3-bar-amber'),
        bar('Abstained', abstained, 'c3-bar-grey'),

        h(
            'p',
            'muted',
            'Screening results are not landslide accuracy or reliability estimates.'
        )
    );
}

function renderPerformance(
    report,
    sensorId
) {
    const groups =
        report.model_performance ?? [];

    const selected = groups.filter(group =>
        !sensorId ||
        group.sensor_instance_id === sensorId
    );

    return panel(
        'Independent model performance',
        'Metrics remain separated by sensor, horizon and measurement unit.',

        table(
            [
                'Sensor',
                'Horizon',
                'Selected model',
                'Unit',
                'Scored examples',
                'Coverage',
                'MAE',
                'RMSE',
                'Bias',
                'Matched improvement',
                'Result',
            ],

            selected.map(group => [
                group.sensor_instance_id,
                horizon(group.horizon_seconds),
                label(group.selected_model),
                group.canonical_unit ?? '—',
                num(group.scored_examples, 0),
                percent(group.coverage),
                num(group.mae),
                num(group.rmse),
                num(group.bias),

                typeof group.matched_improvement_percent === 'number'
                    ? `${num(group.matched_improvement_percent, 2)}%`
                    : '—',

                pill(
                    label(group.test_status),

                    group.test_status === 'MEETS_RESEARCH_TEST_SCREEN'
                        ? 'green'
                        : 'amber'
                ),
            ])
        )
    );
}

function dateLabel(value) {
    const date = new Date(value);

    if (!Number.isFinite(date.getTime())) {
        return 'Unavailable';
    }

    return new Intl.DateTimeFormat('en-GB', {
        timeZone: 'UTC',
        dateStyle: 'medium',
        timeStyle: 'short',
    }).format(date) + ' UTC';
}

function createTrajectoryChart(points) {
    const canvas = h(
        'canvas',
        'c3-trajectory-chart'
    );

    canvas.width = 1000;
    canvas.height = 340;

    canvas.setAttribute('role', 'img');

    canvas.setAttribute(
        'aria-label',
        'Archived environmental forecast values by forecast horizon'
    );

    const usable = points.filter(point =>
        typeof point.predicted_value === 'number' &&
        Number.isFinite(point.predicted_value) &&
        typeof point.horizon_seconds === 'number' &&
        Number.isFinite(point.horizon_seconds)
    );

    if (!usable.length) {
        return empty(
            'No forecast values available',
            'Unsupported predictions have not been replaced with zero.'
        );
    }

    const ctx = canvas.getContext('2d');

    if (!ctx) {
        return empty(
            'Chart unavailable',
            'Use the forecast values table below.'
        );
    }

    const margin = {
        left: 86,
        right: 40,
        top: 30,
        bottom: 60,
    };

    const width =
        canvas.width - margin.left - margin.right;

    const height =
        canvas.height - margin.top - margin.bottom;

    const values = usable.map(
        point => point.predicted_value
    );

    let lower = Math.min(...values);
    let upper = Math.max(...values);

    if (lower === upper) {
        const padding = Math.max(
            Math.abs(lower) * 0.05,
            0.0001
        );

        lower -= padding;
        upper += padding;
    } else {
        const padding = (upper - lower) * 0.08;
        lower -= padding;
        upper += padding;
    }

    const maxHorizon = Math.max(
        ...points.map(point => point.horizon_seconds),
        1
    );

    const x = seconds =>
        margin.left + seconds / maxHorizon * width;

    const y = value =>
        margin.top +
        height -
        (value - lower) / (upper - lower) * height;

    ctx.fillStyle = '#ffffff';

    ctx.fillRect(
        0,
        0,
        canvas.width,
        canvas.height
    );

    ctx.font = '13px system-ui';
    ctx.textAlign = 'right';

    for (let index = 0; index <= 4; index++) {
        const value =
            lower + (upper - lower) * index / 4;

        const py = y(value);

        ctx.strokeStyle = '#e3e9f1';
        ctx.lineWidth = 1;

        ctx.beginPath();
        ctx.moveTo(margin.left, py);
        ctx.lineTo(margin.left + width, py);
        ctx.stroke();

        ctx.fillStyle = '#66758b';

        ctx.fillText(
            num(value, 6),
            margin.left - 12,
            py + 4
        );
    }

    const horizons = [
        ...new Set(
            points.map(point => point.horizon_seconds)
        ),
    ].sort((a, b) => a - b);

    const labels = horizons.length > 8
        ? horizons.filter(
            (_, index) => index % Math.ceil(horizons.length / 8) === 0
        )
        : horizons;

    ctx.textAlign = 'center';

    for (const seconds of labels) {
        ctx.fillStyle = '#66758b';

        ctx.fillText(
            horizon(seconds),
            x(seconds),
            margin.top + height + 25
        );
    }

    ctx.fillText(
        'Forecast horizon',
        margin.left + width / 2,
        canvas.height - 12
    );

    // Render discrete available forecast points.
    // Do not interpolate across unsupported horizons.

    for (const point of usable) {
        ctx.fillStyle = '#168b87';

        ctx.beginPath();

        ctx.arc(
            x(point.horizon_seconds),
            y(point.predicted_value),
            5,
            0,
            Math.PI * 2
        );

        ctx.fill();
    }

    return canvas;
}

function renderArchivedTimeline(
    report,
    sensorId
) {
    const timeline = report.archived_timeline;

    if (!timeline) {
        return panel(
            'Archived environmental forecasts',
            '',
            empty(
                'No archived timeline found',
                'Independent evaluation results remain available.'
            )
        );
    }

    const selected = (
        report.archived_points ?? []
    ).filter(point =>
        point.sensor_instance_id === sensorId
    );

    selected.sort(
        (a, b) => a.horizon_seconds - b.horizon_seconds
    );

    const unit =
        selected[0]?.canonical_unit ?? 'Unavailable';

    return panel(
        'Archived environmental forecast trajectory',

        `Historical forecast origin: ${dateLabel(timeline.forecast_origin)
        }. Sensor: ${sensorId || 'Select a sensor'}. Unit: ${unit}.`,

        createTrajectoryChart(selected),

        h(
            'p',
            'muted',
            'Points represent discrete archived research predictions. No continuous curve or confidence band is assumed.'
        ),

        table(
            [
                'Target time',
                'Horizon',
                'Prediction',
                'Unit',
                'Forecast status',
                'Reference status',
                'Uncertainty',
            ],

            selected.map(point => [
                dateLabel(point.target_at),
                horizon(point.horizon_seconds),
                num(point.predicted_value),
                point.canonical_unit ?? '—',
                label(point.forecast_status),
                label(point.reference_status),
                label(point.interval_status),
            ])
        )
    );
}

function renderThresholds(
    report,
    sensorId
) {
    const thresholds = report.thresholds;

    if (!thresholds) {
        return panel(
            'Adaptive environmental thresholds',
            '',
            empty(
                'Threshold report unavailable',
                'No linked threshold evidence is available.'
            )
        );
    }

    const sensors = (
        thresholds.sensors ?? []
    ).filter(sensor =>
        !sensorId ||
        sensor.sensor_instance_id === sensorId
    );

    return panel(
        'Adaptive environmental thresholds',
        'Empirical reference distributions learned from eligible historical training observations. Not validated landslide warning thresholds.',

        h(
            'div',
            'metrics',

            metric(
                'Available profiles',
                num(thresholds.available_profiles, 0),
                'Historical reference profiles'
            ),

            metric(
                'Reference observations',
                num(thresholds.total_reference_observations, 0),
                'Eligible historical observations'
            )
        ),

        table(
            [
                'Sensor',
                'Reference observations',
                'Minimum',
                'Median',
                'Maximum',
                'Unit',
                'Status',
            ],

            sensors.map(sensor => [
                sensor.sensor_instance_id,
                num(sensor.reference_observations, 0),
                num(sensor.reference_minimum),
                num(sensor.reference_median),
                num(sensor.reference_maximum),
                sensor.canonical_unit ?? '—',
                label(sensor.threshold_status),
            ])
        ),

        ...sensors.map(sensor => {
            const values = sensor.thresholds;

            if (
                !values ||
                typeof values !== 'object'
            ) {
                return h(
                    'p',
                    'muted',
                    `${sensor.sensor_instance_id}: threshold values unavailable.`
                );
            }

            return h(
                'div',
                '',

                h('h3', '', sensor.sensor_instance_id),

                table(
                    ['Learned reference threshold', 'Value'],

                    Object.entries(values).map(([key, value]) => [
                        label(key),
                        num(value),
                    ])
                )
            );
        })
    );
}

function renderUncertainty(report) {
    const item = report.uncertainty;

    if (!item) {
        return panel(
            'Uncertainty calibration',
            '',
            empty(
                'Calibration evidence unavailable',
                'No linked uncertainty report was retrieved.'
            )
        );
    }

    return panel(
        'Uncertainty calibration readiness',
        'Intervals require separate eligible calibration evidence.',

        table(
            ['Measurement', 'Recorded result'],

            [
                ['Requested coverage', percent(item.requested_coverage)],

                ['Calibration examples', num(item.total_calibration_examples, 0)],

                ['Estimated interval radius groups', num(item.estimated_radius_groups, 0)],

                ['Groups without calibration data', num(item.no_calibration_data_groups, 0)],

                ['Blocked groups', num(item.blocked_groups, 0)],

                [
                    'Calibration completed',
                    item.uncertainty_calibrated === true
                        ? 'Yes'
                        : 'No',
                ],

                [
                    'Independent interval evaluation completed',
                    item.independent_interval_evaluation_completed === true
                        ? 'Yes'
                        : 'No',
                ],
            ]
        )
    );
}

export function renderC3ResearchDashboard() {
    const root = h(
        'div',
        'page-content',

        empty(
            'Loading C3 research results',
            'Reading existing experiment reports.'
        )
    );

    const state = {
        report: null,
        sensorId: '',
        forecastSensorId: '',
    };

    function render() {
        if (!root.isConnected) return;

        const report = state.report;

        if (
            !report ||
            report.status !== 'RESEARCH_EVIDENCE_AVAILABLE'
        ) {
            root.replaceChildren(
                empty(
                    'No evaluated research run',
                    'An independently evaluated research experiment is required.'
                )
            );

            return;
        }

        const sensors =
            report.sensor_capabilities ?? [];

        const select = h(
            'select',
            'evidence-select'
        );

        const all = h(
            'option',
            '',
            'All evaluated sensors'
        );

        all.value = '';

        select.append(all);

        for (const sensor of sensors) {
            const option = h(
                'option',
                '',
                `${sensor.sensor_instance_id} — ${label(sensor.family)}`
            );

            option.value = sensor.sensor_instance_id;

            select.append(option);
        }

        select.value = state.sensorId;

        select.addEventListener('change', () => {
            state.sensorId = select.value;

            if (state.sensorId) {
                state.forecastSensorId = state.sensorId;
            }

            render();
        });

        const forecastSelect = h(
            'select',
            'evidence-select'
        );

        for (const sensor of sensors) {
            const option = h(
                'option',
                '',
                sensor.sensor_instance_id
            );

            option.value = sensor.sensor_instance_id;

            forecastSelect.append(option);
        }

        forecastSelect.value =
            state.forecastSensorId;

        forecastSelect.addEventListener(
            'change',
            () => {
                state.forecastSensorId =
                    forecastSelect.value;

                render();
            }
        );

        const refresh = h(
            'button',
            'button button--subtle',
            'Reload research reports'
        );

        refresh.type = 'button';

        refresh.addEventListener('click', load);

        root.replaceChildren(
            h(
                'div',
                'notice notice--amber',
                'Retrospective research evidence. Not a current physical forecast or landslide warning.'
            ),

            renderSummary(report),

            h(
                'div',
                'evidence-toolbar',

                h(
                    'label',
                    'evidence-filter',
                    h('span', '', 'Performance and threshold sensor'),
                    select
                ),

                h(
                    'label',
                    'evidence-filter',
                    h('span', '', 'Trajectory sensor'),
                    forecastSelect
                ),

                refresh
            ),

            renderCapability(report),

            h(
                'div',
                'two-column',
                renderScreening(report),
                renderUncertainty(report)
            ),

            renderArchivedTimeline(
                report,
                state.forecastSensorId
            ),

            renderResearchPredictions(report),

            renderPerformance(
                report,
                state.sensorId
            ),

            renderPerformance(
                report,
                state.sensorId
            ),

            renderThresholds(
                report,
                state.sensorId
            ),

            h(
                'p',
                'muted',
                `Research run: ${report.run_id}`
            )
        );
    }

    async function load() {
        if (!root.isConnected) return;

        root.replaceChildren(
            empty(
                'Loading research evidence',
                'Reading previously generated reports.'
            )
        );

        try {
            const report = await getJson(
                CONFIG.endpoint
            );

            if (!root.isConnected) return;

            if (
                report.data_purpose !== 'RESEARCH' ||
                report.production_approval !== false
            ) {
                throw new Error(
                    'Invalid research dashboard response'
                );
            }

            state.report = report;

            const sensors =
                report.sensor_capabilities ?? [];

            if (!sensors.some(
                sensor =>
                    sensor.sensor_instance_id === state.sensorId
            )) {
                state.sensorId = '';
            }

            if (!sensors.some(
                sensor =>
                    sensor.sensor_instance_id === state.forecastSensorId
            )) {
                state.forecastSensorId =
                    sensors[0]?.sensor_instance_id ?? '';
            }

            render();

        } catch (error) {
            if (!root.isConnected) return;

            state.report = null;

            root.replaceChildren(
                h(
                    'div',
                    'notice notice--amber',
                    `Unable to read the research reports: ${error.message}`
                )
            );

            const retry = h(
                'button',
                'button',
                'Retry research dashboard'
            );

            retry.type = 'button';
            retry.addEventListener('click', load);

            root.append(retry);
        }
    }

    queueMicrotask(load);

    return root;
}