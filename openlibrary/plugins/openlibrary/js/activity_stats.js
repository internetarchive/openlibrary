// @ts-check
import { Chart } from 'chart.js';
import { _, fmt } from './i18n.js';
import { bucketize, pointRadii, ratio, resolveColor, subtract, withAlpha } from './tasks_stats.js';

// Enough for a 12-month range; matches MAX_DAYS in openlibrary/fastapi/stats.py.
const FETCH_DAYS = 400;
const BUCKET_DAYS = { day: 1, week: 7, month: 28 };

/**
 * @typedef {import('./tasks_stats.js').Bucket} Bucket
 * @typedef {{label: string, color: string, buckets: Bucket[]}} Part
 */

/**
 * Draws the charts on /stats/lists and /stats/series.
 * @param {HTMLElement} root the page's `.activity-stats` element
 */
export async function init(root) {
    const token = (/** @type {string} */ name) => getComputedStyle(root).getPropertyValue(name).trim();
    const colors = {
        bar: resolveColor(root, 'var(--color-stats-chart-bar)'),
        accent: resolveColor(root, 'var(--color-stats-chart-accent)'),
        secondary: resolveColor(root, 'var(--color-text-secondary)'),
        text: resolveColor(root, 'var(--color-text)'),
        grid: token('--color-border-subtle'),
        surface: token('--color-surface')
    };
    Chart.defaults.font.family = token('--font-family-body');
    Chart.defaults.font.size = parseInt(token('--font-size-body-small'), 10);
    Chart.defaults.color = colors.secondary;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) Chart.defaults.animation = false;

    /** @type {{dates: string[], series: Record<string, (number | null)[]>}} */
    let data;
    try {
        const response = await fetch(`${root.dataset.url}?days=${FETCH_DAYS}`);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        data = await response.json();
    } catch {
        const error = document.createElement('p');
        error.className = 'tasks-stats__error';
        error.textContent = _("The charts couldn't load. Reload the page to try again.");
        root.querySelector('.tasks-stats__main')?.before(error);
        return;
    }

    const lang = document.documentElement.lang || undefined;
    const dayFormat = new Intl.DateTimeFormat(lang, { month: 'short', day: 'numeric', timeZone: 'UTC' });
    const fullFormat = new Intl.DateTimeFormat(lang, { year: 'numeric', month: 'short', day: 'numeric', timeZone: 'UTC' });
    const numberFormat = new Intl.NumberFormat(lang, { maximumFractionDigits: 0 });
    const percentFormat = new Intl.NumberFormat(lang, { style: 'percent', maximumFractionDigits: 1 });
    const dates = data.dates.map(d => new Date(`${d}T00:00:00Z`));
    const lastDay = dates.length - 1;
    const series = (/** @type {string} */ key) => data.series[key] || dates.map(() => null);

    const state = { days: 90, granularity: /** @type {keyof typeof BUCKET_DAYS} */ ('day'), metric: '' };

    /**
     * @param {Bucket} bucket
     * @param {Intl.DateTimeFormat} format
     */
    const label = (bucket, format) =>
        bucket.start === bucket.end ? format.format(dates[bucket.end]) : `${format.format(dates[bucket.start])} – ${format.format(dates[bucket.end])}`;

    /**
     * The stacked parts of a metric. People can't be added up across days, so week and month views of them take the
     * 7- or 28-day window ending on the period's last day.
     * @param {string} metric
     * @param {number} size days per bar
     * @returns {Part[]}
     */
    function partsOf(metric, size) {
        if (metric !== 'editors') return [{ label: '', color: colors.bar, buckets: bucketize(series(metric), size) }];
        const people = (/** @type {string} */ prefix) => (size === 1 ? series(`${prefix}_1d`) : series(`${prefix}_${size === 7 ? 7 : 28}d`));
        const buckets = (/** @type {(number | null)[]} */ values) => bucketize(values, size, values);
        if (!data.series.new_editors_1d) return [{ label: '', color: colors.bar, buckets: buckets(people('editors')) }];
        return [
            { label: _('Returning'), color: colors.bar, buckets: buckets(subtract(people('editors'), people('new_editors'))) },
            { label: _('First list change ever'), color: colors.accent, buckets: buckets(people('new_editors')) }
        ];
    }

    /**
     * @param {string} name a `data-chart` name
     * @param {import('chart.js').ChartConfiguration} config
     */
    function draw(name, config) {
        const canvas = /** @type {HTMLCanvasElement} */ (root.querySelector(`canvas[data-chart="${name}"]`));
        const existing = Chart.getChart(canvas);
        if (existing) {
            existing.data = config.data;
            existing.options = config.options || {};
            existing.update();
        } else {
            new Chart(canvas, config);
        }
        const hasData = config.data.datasets.some(dataset => dataset.data.some(v => v !== null));
        let empty = canvas.parentElement?.querySelector('.tasks-stats__empty');
        if (!hasData && !empty) {
            empty = document.createElement('p');
            empty.className = 'tasks-stats__note tasks-stats__empty';
            empty.textContent = _('No counts for this range yet.');
            canvas.parentElement?.append(empty);
        }
        if (hasData) empty?.remove();
    }

    /**
     * @param {Partial<import('chart.js').TooltipCallbacks<any>>} tooltip
     * @param {{stacked?: boolean, percent?: boolean}} [settings]
     */
    const options = (tooltip, { stacked = false, percent = false } = {}) => ({
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: /** @type {const} */ ('index'), intersect: false },
        scales: {
            x: { stacked, grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 8 } },
            y: {
                stacked,
                beginAtZero: true,
                suggestedMax: percent ? 10 : undefined,
                border: { display: false },
                grid: { color: colors.grid },
                ticks: percent ? { callback: (/** @type {any} */ v) => percentFormat.format(v / 100) } : { precision: 0 }
            }
        },
        plugins: {
            tooltip: {
                backgroundColor: colors.surface,
                titleColor: colors.text,
                bodyColor: colors.text,
                footerColor: colors.secondary,
                borderColor: colors.grid,
                borderWidth: 1,
                padding: 10,
                displayColors: false,
                callbacks: tooltip
            }
        }
    });

    const title = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__chart-title'));
    const unit = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__chart-unit'));
    const legend = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__parts'));
    const note = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__chart-note'));
    const cards = /** @type {NodeListOf<HTMLButtonElement>} */ (root.querySelectorAll('.tasks-stats__card'));
    const units = { day: _('Per day'), week: _('Per week'), month: _('Per 4 weeks') };

    function drawMain() {
        const size = BUCKET_DAYS[state.granularity];
        // Rounded down, so the chart never reaches back further than the chosen range.
        const count = Math.max(1, Math.floor(state.days / size));
        const parts = partsOf(state.metric, size).map(part => ({ label: part.label, color: part.color, buckets: part.buckets.slice(-count) }));
        const buckets = parts[0].buckets;
        const stacked = parts.length > 1;
        draw('main', {
            type: 'bar',
            data: {
                labels: buckets.map(b => label(b, dayFormat)),
                datasets: parts.map(part => ({
                    label: part.label,
                    data: part.buckets.map(b => b.value),
                    // The day or period still being counted is paler
                    backgroundColor: part.buckets.map(b => (b.end === lastDay ? withAlpha(part.color, 0.45) : part.color)),
                    borderRadius: stacked ? 0 : 2,
                    barPercentage: buckets.length > 120 ? 1 : 0.8,
                    categoryPercentage: 0.9
                }))
            },
            options: options(
                {
                    title: items => label(buckets[items[0].dataIndex], fullFormat),
                    label: item => (stacked ? `${item.dataset.label}: ` : '') + numberFormat.format(item.raw),
                    footer: items => {
                        const lines = [];
                        if (stacked) lines.push(fmt(_('Total: %(count)s'), { count: numberFormat.format(items.reduce((sum, item) => sum + item.raw, 0)) }));
                        if (buckets[items[0].dataIndex].end === lastDay) lines.push(size === 1 ? _('Today so far, updated hourly') : _('Still in progress'));
                        return lines;
                    }
                },
                { stacked }
            )
        });
        unit.textContent = units[state.granularity];
        legend.replaceChildren(
            ...(stacked ? parts : []).map(part => {
                const item = document.createElement('span');
                item.className = 'tasks-stats__part';
                item.style.setProperty('--swatch', part.color);
                item.textContent = part.label;
                return item;
            })
        );
    }

    function drawGrowth() {
        if (!root.querySelector('canvas[data-chart="growth"]')) return;
        const weeks = Math.max(1, Math.floor(state.days / 7));
        // Lists too new to have had their week end the series early, so the weeks count back from the last day with a figure.
        const created = series('growth_created');
        const end = created.findLastIndex(v => v !== null) + 1;
        const weekly = (/** @type {string} */ key) => bucketize(series(key).slice(0, end), 7);
        const made = weekly('growth_created');
        const lines = [
            { label: _('2 or more items'), color: colors.accent, dash: [], values: ratio(weekly('growth_two'), made, 100).slice(-weeks) },
            { label: _('5 or more items'), color: colors.secondary, dash: [4, 4], values: ratio(weekly('growth_five'), made, 100).slice(-weeks) }
        ];
        const buckets = lines[0].values;
        draw('growth', {
            type: 'line',
            data: {
                labels: buckets.map(b => label(b, dayFormat)),
                datasets: lines.map(line => {
                    const values = line.values.map(b => b.value);
                    return {
                        label: line.label,
                        data: values,
                        borderColor: line.color,
                        pointBackgroundColor: line.color,
                        borderDash: line.dash,
                        borderWidth: 2,
                        pointRadius: pointRadii(values),
                        tension: 0.25
                    };
                })
            },
            options: options(
                {
                    title: items => label(buckets[items[0].dataIndex], fullFormat),
                    label: item => `${item.dataset.label}: ${percentFormat.format(item.raw / 100)}`
                },
                { percent: true }
            )
        });
    }

    /** @param {HTMLButtonElement} card */
    function choose(card) {
        state.metric = card.dataset.metric || '';
        cards.forEach(other => other.setAttribute('aria-pressed', String(other === card)));
        title.textContent = card.querySelector('.tasks-stats__card-label')?.textContent || '';
        note.textContent = card.querySelector('.tasks-stats__card-note')?.textContent || '';
        drawMain();
    }

    cards.forEach(card => card.addEventListener('click', () => choose(card)));
    root.querySelector('.tasks-stats__range')?.addEventListener('ol-segmented-control-change', event => {
        state.days = Number(/** @type {CustomEvent} */ (event).detail.value);
        drawMain();
        drawGrowth();
    });
    root.querySelector('.tasks-stats__granularity')?.addEventListener('ol-segmented-control-change', event => {
        state.granularity = /** @type {CustomEvent} */ (event).detail.value;
        drawMain();
    });

    choose(cards[0]);
    drawGrowth();
}
