// @ts-check
import { _, fmt } from './i18n.js';
import { BarController, BarElement, CategoryScale, Chart, Filler, LinearScale, LineController, LineElement, PointElement, Tooltip } from 'chart.js';

Chart.register(BarController, BarElement, CategoryScale, Filler, LinearScale, LineController, LineElement, PointElement, Tooltip);

// Enough for a 12-month range; matches MAX_DAYS in openlibrary/fastapi/stats.py.
const FETCH_DAYS = 400;
const BUCKET_DAYS = { day: 1, week: 7, month: 28 };

/**
 * @typedef {object} TasksSeries
 * @property {string[]} dates ISO dates, oldest first, ending today
 * @property {Record<string, (number | null)[]>} series
 * @property {Record<string, (number | null)[]>} initiatives details still open on each initiative's list, by slug
 */

/**
 * @typedef {object} Bucket
 * @property {number} start index of the first day
 * @property {number} end index of the last day
 * @property {number | null} value
 */

/**
 * Group days into periods of `size` days, counting back from the last day so the latest period ends today. Days left
 * over at the start are dropped, since a short period would read as a drop.
 * @param {(number | null)[]} daily
 * @param {number} size
 * @param {(number | null)[]} [rolling] a rolling series to sample at each period's end, for counts that don't add up
 * @returns {Bucket[]}
 */
export function bucketize(daily, size, rolling) {
    const buckets = [];
    for (let end = daily.length - 1; end - size + 1 >= 0; end -= size) {
        const start = end - size + 1;
        let value;
        if (size === 1) value = daily[end];
        else if (rolling) value = rolling[end];
        else {
            const days = daily.slice(start, end + 1).filter(v => v !== null);
            value = days.length ? days.reduce((a, b) => a + b, 0) : null;
        }
        buckets.unshift({ start, end, value });
    }
    return buckets;
}

/**
 * One series less another, day by day: null where either is missing, never below zero.
 * @param {(number | null)[]} a
 * @param {...(number | null)[]} others
 */
export function subtract(a, ...others) {
    return a.map((v, i) =>
        v === null || others.some(o => o[i] === null)
            ? null
            : Math.max(
                  0,
                  others.reduce((rest, o) => rest - /** @type {number} */ (o[i]), v)
              )
    );
}

/**
 * `num` over `den`, period by period, times `scale`: null without both.
 * @param {Bucket[]} num
 * @param {Bucket[]} den
 * @param {number} scale
 * @returns {Bucket[]}
 */
export function ratio(num, den, scale) {
    return num.map((b, i) => ({ ...b, value: b.value !== null && den[i]?.value ? (b.value / /** @type {number} */ (den[i].value)) * scale : null }));
}

/**
 * Point sizes for a line: a dot on the latest value and on any value with no neighbours, which would otherwise draw nothing.
 * @param {(number | null)[]} values
 */
export function pointRadii(values) {
    const last = values.findLastIndex(v => v !== null);
    return values.map((v, i) => (v !== null && (i === last || ((values[i - 1] ?? null) === null && (values[i + 1] ?? null) === null)) ? 3 : 0));
}

/**
 * @typedef {object} Part
 * @property {string} label
 * @property {string} color
 * @property {Bucket[]} buckets
 */

/**
 * @typedef {object} Metric
 * @property {Part[]} parts stacked bottom up
 * @property {Bucket[]} total the stack's height, which the cards and tooltips show
 * @property {'count' | 'percent' | 'decimal'} format
 * @property {(number | null)[][]} [complete] daily series a card needs every day of, or its sum would read as a drop
 * @property {boolean} [additive] whether its days add up to an all-time total
 */

/**
 * @param {HTMLElement} root the page's `.tasks-stats` element
 */
export async function init(root) {
    // The list and series stats share this page's markup. Chosen here, not in main.js, which every page loads.
    if (root.dataset.activityUrl) return (await import('./activity_stats')).init(root);

    const style = getComputedStyle(root);
    const token = (/** @type {string} */ name) => style.getPropertyValue(name).trim();
    const bar = resolveColor(root, 'var(--color-stats-chart-bar)');
    const accent = resolveColor(root, 'var(--color-stats-chart-accent)');
    const colors = {
        bar,
        accent,
        area: withAlpha(bar, 0.25),
        previous: resolveColor(root, 'var(--color-text-secondary)'),
        grid: token('--color-border-subtle'),
        text: resolveColor(root, 'var(--color-text)'),
        surface: token('--color-surface')
    };
    Chart.defaults.font.family = token('--font-family-body');
    Chart.defaults.font.size = parseInt(token('--font-size-body-small'), 10);
    Chart.defaults.color = colors.previous;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) Chart.defaults.animation = false;

    /** @type {TasksSeries} */
    let data;
    try {
        const response = await fetch(`/stats/tasks.json?days=${FETCH_DAYS}`);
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
    const decimalFormat = new Intl.NumberFormat(lang, { minimumFractionDigits: 1, maximumFractionDigits: 1 });
    const percentFormat = new Intl.NumberFormat(lang, { style: 'percent', maximumFractionDigits: 1 });
    const compactFormat = new Intl.NumberFormat(lang, { notation: 'compact', maximumFractionDigits: 1 });
    const formats = {
        count: (/** @type {number} */ v) => numberFormat.format(v),
        decimal: (/** @type {number} */ v) => decimalFormat.format(v),
        percent: (/** @type {number} */ v) => percentFormat.format(v / 100)
    };
    const dates = data.dates.map(d => new Date(`${d}T00:00:00Z`));
    const lastDay = dates.length - 1;
    const fullSeries = (/** @type {string} */ key) => data.series[key] || dates.map(() => null);
    const series = fullSeries;

    /**
     * Every chart and card metric, over the days up to `n`. The cards end on the last day the stats script has gathered,
     * like the server's, so a late run reads as the latest counts rather than a dash.
     * @param {number} n
     */
    function buildMetrics(n) {
        const trimmedSeries = (/** @type {string} */ key) => fullSeries(key).slice(0, n);
        // Edits to editions and works, and the Tasks counts, which began before the edit totals did.
        const edits = trimmedSeries('book_edits');
        const rawSaves = trimmedSeries('tasks_saves_1d');
        // A gathered day without a count for a door had no saves there, as before the book page's drawer existed.
        const orZero = (/** @type {(number | null)[]} */ values) => values.map((v, i) => (edits[i] === null && rawSaves[i] === null ? null : (v ?? 0)));
        const tasksSaves = orZero(rawSaves);
        const bookPageSaves = orZero(trimmedSeries('book_page_saves_1d'));
        const tasksPageSaves = subtract(tasksSaves, bookPageSaves);
        // For the edits stack, whose Tasks parts mean nothing on a day without the whole.
        const withEdits = (/** @type {(number | null)[]} */ values) => values.map((v, i) => (edits[i] === null ? null : v));
        const notFound = { tasks_page: orZero(trimmedSeries('tasks_page_not_found_1d')), book_page: orZero(trimmedSeries('book_page_not_found_1d')) };
        // The stored 28-day save counts, which the daily counts fall a little short of.
        const allRolling = trimmedSeries('tasks_saves_28d');
        const bookPageRolling = trimmedSeries('book_page_saves_28d').map((v, i) => (allRolling[i] === null ? null : (v ?? 0)));
        const rolling = { all: allRolling, book_page: bookPageRolling, tasks_page: subtract(allRolling, bookPageRolling) };
        const doorEditors = () => (state.door === 'all' ? 'tasks_editors' : `${state.door}_editors`);

        /**
         * People can't be added up across days, so week and month views of them take the stored 7- or 28-day window ending on
         * the period's last day instead.
         * @param {string} prefix e.g. `book_editors`, with `_1d`, `_7d` and `_28d` keys
         * @param {number} size
         */
        const people = (prefix, size) =>
            bucketize(trimmedSeries(`${prefix}_1d`), size, size === 1 ? undefined : trimmedSeries(`${prefix}_${size === 7 ? 7 : 28}d`));
        const sum = (/** @type {(number | null)[]} */ daily, /** @type {number} */ size) => bucketize(daily, size);
        /**
         * Saves through a door: 28-day periods take the stored count ending that day where there is one, like the server's card.
         * @param {'all' | 'tasks_page' | 'book_page'} door
         * @param {number} size
         */
        const savesFor = (door, size) => {
            const daily = door === 'book_page' ? bookPageSaves : door === 'tasks_page' ? tasksPageSaves : tasksSaves;
            const buckets = sum(daily, size);
            return size === 28 ? buckets.map(b => ({ ...b, value: rolling[door][b.end] ?? b.value })) : buckets;
        };
        /** @param {Part[]} parts */
        const stackTotal = parts =>
            parts[0].buckets.map((b, i) => {
                const values = parts.map(p => p.buckets[i].value);
                return { ...b, value: values.every(v => v === null) ? null : values.reduce((a, v) => /** @type {number} */ (a) + (v ?? 0), 0) };
            });

        /**
         * A Tasks count for the chosen door: both doors stacked, or the one chosen.
         * @param {(door: 'tasks_page' | 'book_page') => Bucket[]} bucketsFor the count's periods through one door
         * @returns {Metric}
         */
        const byDoor = bucketsFor => {
            if (state.door !== 'all') return { ...single(bucketsFor(state.door), 'count'), additive: true };
            const parts = [
                { label: _('Tasks page'), color: colors.bar, buckets: bucketsFor('tasks_page') },
                { label: _('Book page'), color: colors.accent, buckets: bucketsFor('book_page') }
            ];
            return { parts, total: stackTotal(parts), format: 'count', additive: true };
        };

        /** @type {Record<string, (size: number) => Metric>} */
        const METRICS = {
            editors: size => {
                const all = people('book_editors', size);
                const firstTime = people('new_book_editors', size);
                const returning = all.map((b, i) => ({
                    ...b,
                    value: b.value === null || firstTime[i].value === null ? null : Math.max(0, b.value - firstTime[i].value)
                }));
                return {
                    parts: [
                        { label: _('Returning'), color: colors.bar, buckets: returning },
                        { label: _('First edit ever'), color: colors.accent, buckets: firstTime }
                    ],
                    total: all,
                    format: 'count'
                };
            },
            edits: size => {
                const parts = [
                    { label: _('Outside Tasks'), color: colors.bar, buckets: sum(subtract(edits, tasksSaves), size) },
                    { label: _('Tasks page'), color: colors.accent, buckets: sum(withEdits(tasksPageSaves), size) },
                    { label: _('Book page'), color: colors.previous, buckets: sum(withEdits(bookPageSaves), size) }
                ];
                return { parts, total: stackTotal(parts), format: 'count', complete: [edits], additive: true };
            },
            new_editors: size => single(people('new_book_editors', size), 'count', colors.accent),
            tasks_share: size => ({
                ...single(ratio(size === 28 ? savesFor('all', size) : sum(tasksSaves, size), sum(edits, size), 100), 'percent'),
                complete: [edits]
            }),
            saves: size => byDoor(door => savesFor(door, size)),
            tasks_editors: size => single(people(doorEditors(), size), 'count'),
            saves_per_editor: size => single(ratio(savesFor(state.door, size), people(doorEditors(), size), 1), 'decimal'),
            not_found: size => byDoor(door => sum(notFound[door], size))
        };
        /**
         * The Through Tasks share of edits over every day both were counted, and the first such day.
         * @returns {{value: number | null, since: number}}
         */
        const allTimeShare = () => {
            const known = edits.map((v, i) => v !== null && tasksSaves[i] !== null);
            const total = (/** @type {(number | null)[]} */ values) => values.reduce((a, v, i) => a + (known[i] ? /** @type {number} */ (v) : 0), 0);
            const all = total(edits);
            return { value: all ? (total(tasksSaves) / all) * 100 : null, since: known.indexOf(true) };
        };
        return { METRICS, edits, tasksSaves, allTimeShare };
    }
    const { METRICS, edits, tasksSaves } = buildMetrics(dates.length);
    const gathered = Math.max(...['book_editors_1d', 'book_edits', 'tasks_saves_1d'].map(key => fullSeries(key).findLastIndex(v => v !== null)));
    const { METRICS: CARD_METRICS, allTimeShare } = gathered >= 0 ? buildMetrics(gathered + 1) : buildMetrics(dates.length);

    /**
     * @param {Bucket[]} buckets
     * @param {Metric['format']} format
     * @param {string} [color]
     * @returns {Metric}
     */
    function single(buckets, format, color = colors.bar) {
        return { parts: [{ label: '', color, buckets }], total: buckets, format };
    }

    const state = {
        scope: root.dataset.scope || 'all',
        // Which way into Tasks the Through Tasks view counts: `all`, `tasks_page` or `book_page`
        door: /** @type {'all' | 'tasks_page' | 'book_page'} */ (root.dataset.door || 'all'),
        days: 90,
        granularity: 'day',
        metric: '',
        // The cards' window: 7 or 28 days, or `all`
        window: /** @type {number | 'all'} */ (28)
    };

    /** @param {Bucket} bucket */
    const shortLabel = bucket =>
        bucket.start === bucket.end ? dayFormat.format(dates[bucket.end]) : `${dayFormat.format(dates[bucket.start])} – ${dayFormat.format(dates[bucket.end])}`;
    /** @param {Bucket} bucket */
    const fullLabel = bucket =>
        bucket.start === bucket.end
            ? fullFormat.format(dates[bucket.end])
            : `${fullFormat.format(dates[bucket.start])} – ${fullFormat.format(dates[bucket.end])}`;
    /** @param {Bucket} bucket */
    const inProgressNote = bucket => (bucket.end !== lastDay ? '' : bucket.start === bucket.end ? _('Today so far, updated hourly') : _('Still in progress'));
    // Rounded down, so the chart never reaches back further than the chosen range.
    const bucketCount = () => Math.max(1, Math.floor(state.days / BUCKET_DAYS[state.granularity]));

    /**
     * @param {string | HTMLCanvasElement} target a `data-chart` name, or the canvas itself
     * @param {import('chart.js').ChartConfiguration} config
     */
    function draw(target, config) {
        const canvas = typeof target === 'string' ? /** @type {HTMLCanvasElement} */ (root.querySelector(`canvas[data-chart="${target}"]`)) : target;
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
     * @param {object} [overrides]
     * @param {Partial<import('chart.js').TooltipCallbacks<any>>} [overrides.tooltip]
     * @param {object} [overrides.y]
     * @param {object} [overrides.xTickOptions]
     * @param {boolean} [overrides.stacked]
     * @param {number} [overrides.xTicks]
     */
    function options({ tooltip = {}, y = {}, xTickOptions = {}, stacked = false, xTicks = 8 } = {}) {
        return {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: /** @type {const} */ ('index'), intersect: false },
            scales: {
                x: { stacked, grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: xTicks, ...xTickOptions } },
                y: { stacked, beginAtZero: true, border: { display: false }, grid: { color: colors.grid }, ticks: { precision: 0 }, ...y }
            },
            plugins: {
                tooltip: {
                    backgroundColor: colors.surface,
                    titleColor: colors.text,
                    bodyColor: colors.text,
                    footerColor: colors.previous,
                    borderColor: colors.grid,
                    borderWidth: 1,
                    padding: 10,
                    displayColors: false,
                    callbacks: tooltip
                }
            }
        };
    }

    /** @param {Metric['format']} format */
    const axis = format => (format === 'count' ? {} : { ticks: { callback: (/** @type {number} */ v) => formats[format](v) } });

    function drawMain() {
        const metric = METRICS[state.metric](BUCKET_DAYS[state.granularity]);
        const count = bucketCount();
        const format = formats[metric.format];
        const current = metric.total.slice(-count);
        const stacked = metric.parts.length > 1;
        const datasets = metric.parts.map(part => {
            const buckets = part.buckets.slice(-count);
            return {
                type: /** @type {const} */ ('bar'),
                label: part.label,
                data: buckets.map(b => b.value),
                // The day or period still being counted is paler
                backgroundColor: buckets.map(b => (b.end === lastDay ? withAlpha(part.color, 0.45) : part.color)),
                borderRadius: stacked ? 0 : 2,
                barPercentage: buckets.length > 120 ? 1 : 0.8,
                categoryPercentage: 0.9,
                stack: 'parts'
            };
        });
        draw('main', {
            type: 'bar',
            data: { labels: current.map(shortLabel), datasets },
            options: options({
                stacked,
                y: axis(metric.format),
                tooltip: {
                    title: items => fullLabel(current[items[0].dataIndex]),
                    label: item => (stacked ? `${item.dataset.label}: ${format(item.raw)}` : format(item.raw)),
                    footer: items => {
                        const index = items[0].dataIndex;
                        const total = current[index].value;
                        const lines = [];
                        if (stacked && total !== null) lines.push(fmt(_('Total: %(count)s'), { count: format(total) }));
                        lines.push(inProgressNote(current[index]));
                        return lines.filter(Boolean);
                    }
                }
            })
        });
        unit.textContent = units[state.granularity];
        parts.replaceChildren(
            ...(stacked ? metric.parts : []).map(part => {
                const item = document.createElement('span');
                item.className = 'tasks-stats__part';
                item.style.setProperty('--swatch', part.color);
                item.textContent = part.label;
                return item;
            })
        );
    }

    /**
     * A daily line over the chosen range.
     * @param {string} name
     * @param {{values: (number | null)[], color: string, dashed?: boolean, label?: string}[]} lines
     * @param {Metric['format']} format
     */
    function drawLines(name, lines, format) {
        const days = bucketize(lines[0].values, 1).slice(-state.days);
        draw(name, {
            type: 'line',
            data: {
                labels: days.map(shortLabel),
                datasets: lines.map(line => {
                    // Today is still being counted, so a line would end in a false drop.
                    const values = days.map(d => (d.end === lastDay ? null : line.values[d.end]));
                    return {
                        label: line.label,
                        data: values,
                        borderColor: line.color,
                        backgroundColor: withAlpha(line.color, 0.2),
                        pointBackgroundColor: line.color,
                        borderDash: line.dashed ? [4, 4] : [],
                        borderWidth: line.dashed ? 1.5 : 2,
                        pointRadius: pointRadii(values),
                        tension: 0.25
                    };
                })
            },
            options: options({
                xTicks: 8,
                y: axis(format),
                tooltip: {
                    title: items => fullLabel(days[items[0].dataIndex]),
                    label: item => (item.dataset.label ? `${item.dataset.label}: ` : '') + formats[format](item.raw)
                }
            })
        });
    }

    // Daily lines follow the range but not the grouping.
    function drawAllPanels() {
        const perDay = (/** @type {(number | null)[]} */ num, /** @type {(number | null)[]} */ den, /** @type {number} */ scale) =>
            num.map((v, i) => (v !== null && den[i] ? (v / /** @type {number} */ (den[i])) * scale : null));
        drawLines(
            'share',
            [
                { values: perDay(tasksSaves, edits, 100), color: colors.accent, label: _('Of edits') },
                {
                    values: perDay(series('tasks_editors_1d'), series('book_editors_1d'), 100),
                    color: colors.previous,
                    dashed: true,
                    label: _('Of editors')
                }
            ],
            'percent'
        );
    }

    /**
     * One project's open details from its first snapshot to today, on an axis from zero to the details open when it
     * started, so the line's distance from the floor is how much is left.
     * @param {HTMLCanvasElement} canvas
     */
    function drawProject(canvas) {
        const openGaps = data.initiatives?.[canvas.dataset.initiative || ''] || [];
        const first = openGaps.findIndex(v => v !== null);
        const days = first < 0 ? [] : bucketize(openGaps, 1).slice(first);
        const values = days.map(b => b.value);
        const top = Math.max(Number(canvas.dataset.start) || 0, ...values.map(v => v ?? 0)) || 1;
        const labels = days.map(shortLabel);
        draw(canvas, {
            type: 'line',
            data: {
                labels,
                datasets: [
                    {
                        data: values,
                        borderColor: colors.bar,
                        backgroundColor: colors.area,
                        pointBackgroundColor: colors.bar,
                        fill: true,
                        borderWidth: 2,
                        pointRadius: values.map((_value, i) => (i === values.length - 1 ? 3 : 0)),
                        // A missed nightly count shouldn't break the line
                        spanGaps: true,
                        tension: 0.2
                    }
                ]
            },
            options: options({
                // A sparkline has room to label only the first and last day.
                xTickOptions: {
                    autoSkip: false,
                    align: 'inner',
                    callback: (/** @type {number} */ _tick, /** @type {number} */ i) => (i === 0 || i === days.length - 1 ? labels[i] : '')
                },
                y: {
                    min: 0,
                    max: top,
                    afterBuildTicks: (/** @type {import('chart.js').Scale} */ scale) => {
                        scale.ticks = [{ value: 0 }, { value: top }];
                    },
                    ticks: { callback: (/** @type {number} */ v) => compactFormat.format(v) }
                },
                tooltip: {
                    title: items => fullLabel(days[items[0].dataIndex]),
                    label: item => fmt(_('%(count)s details still open'), { count: numberFormat.format(item.raw) })
                }
            })
        });
    }

    function drawTasksPanels() {
        root.querySelectorAll('canvas[data-chart="initiative"]').forEach(canvas => drawProject(/** @type {HTMLCanvasElement} */ (canvas)));

        // Each line is a share of the 28 days to that day, left out where fewer than `minSample` saves stand behind it.
        const minSample = Number(root.dataset.minSample) || 0;
        // A Tasks page's own are both doors' less the book page's; before the drawer existed, the book page had none.
        const book = (/** @type {(number | null)[]} */ values, /** @type {(number | null)[]} */ like) =>
            values.map((v, i) => (like[i] === null ? null : (v ?? 0)));
        const [allUndone, allTotal] = ['tasks_saves_undone_28d', 'tasks_saves_28d'].map(key => series(key));
        const [bookUndone, bookTotal] = [book(series('book_page_saves_undone_28d'), allUndone), book(series('book_page_saves_28d'), allTotal)];
        const doorRate = {
            all: { undone: allUndone, total: allTotal },
            tasks_page: { undone: subtract(allUndone, bookUndone), total: subtract(allTotal, bookTotal) },
            book_page: { undone: bookUndone, total: bookTotal }
        }[state.door];
        const rates = [
            { ...doorRate, label: _('Tasks: %(share)s undone, %(undone)s of %(total)s saves') },
            {
                undone: series('other_fills_undone_28d'),
                total: series('other_fills_28d'),
                label: _('Outside Tasks: %(share)s undone, %(undone)s of %(total)s fills')
            }
        ];
        const undoneDays = bucketize(rates[0].undone, 1).slice(-state.days);
        const shares = rates.map(({ undone, total }) =>
            undoneDays.map(({ end }) => {
                const count = undone[end];
                const of = total[end];
                return count !== null && of !== null && of >= minSample && of > 0 ? (count / of) * 100 : null;
            })
        );
        draw('undone', {
            type: 'line',
            data: {
                labels: undoneDays.map(shortLabel),
                datasets: [
                    {
                        data: shares[0],
                        borderColor: colors.bar,
                        pointBackgroundColor: colors.bar,
                        borderWidth: 2.5,
                        pointRadius: pointRadii(shares[0]),
                        tension: 0.25
                    },
                    {
                        data: shares[1],
                        borderColor: colors.previous,
                        pointBackgroundColor: colors.previous,
                        borderDash: [4, 4],
                        borderWidth: 1.5,
                        pointRadius: pointRadii(shares[1]),
                        tension: 0.25
                    }
                ]
            },
            options: options({
                y: { suggestedMax: 25, ticks: { callback: (/** @type {number} */ v) => percentFormat.format(v / 100) } },
                tooltip: {
                    title: items => fullLabel(undoneDays[items[0].dataIndex]),
                    label: item => {
                        const { undone, total, label } = rates[item.datasetIndex];
                        const day = undoneDays[item.dataIndex].end;
                        return fmt(label, {
                            share: percentFormat.format(item.raw / 100),
                            undone: numberFormat.format(/** @type {number} */ (undone[day])),
                            total: numberFormat.format(/** @type {number} */ (total[day]))
                        });
                    }
                }
            })
        });
    }

    const drawPanels = () => (state.scope === 'tasks' ? drawTasksPanels() : drawAllPanels());

    const title = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__chart-title'));
    const unit = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__chart-unit'));
    const parts = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__parts'));
    const note = /** @type {HTMLElement} */ (root.querySelector('.tasks-stats__chart-note'));
    const cards = /** @type {NodeListOf<HTMLButtonElement>} */ (root.querySelectorAll('.tasks-stats__card[data-metric]'));
    const units = { day: _('Per day'), week: _('Per week'), month: _('Per 4 weeks') };

    /** @param {HTMLButtonElement} card */
    function choose(card) {
        state.metric = card.dataset.metric || 'editors';
        card.closest('[data-scope]')
            ?.querySelectorAll('.tasks-stats__card[data-metric]')
            .forEach(other => other.setAttribute('aria-pressed', String(other === card)));
        title.textContent = card.querySelector('.tasks-stats__card-label')?.textContent || '';
        note.textContent = card.querySelector('.tasks-stats__card-note')?.textContent || '';
        drawMain();
    }

    /** @param {string} scope */
    function showScope(scope) {
        state.scope = scope;
        root.dataset.scope = scope;
        root.querySelectorAll('[data-scope]').forEach(el => {
            /** @type {HTMLElement} */ (el).hidden = /** @type {HTMLElement} */ (el).dataset.scope !== scope;
        });
        const group = root.querySelector(`.tasks-stats__cards[data-scope="${scope}"]`);
        const card = group?.querySelector('[aria-pressed="true"]') || group?.querySelector('.tasks-stats__card');
        if (card) choose(/** @type {HTMLButtonElement} */ (card));
        drawPanels();
    }

    // The panels the server renders once per door, of which the chosen one shows.
    function showDoor() {
        root.dataset.door = state.door;
        root.querySelectorAll('[data-door]').forEach(el => {
            /** @type {HTMLElement} */ (el).hidden = /** @type {HTMLElement} */ (el).dataset.door !== state.door;
        });
    }

    cards.forEach(card => card.addEventListener('click', () => choose(card)));
    root.querySelector('.tasks-stats__scope')?.addEventListener('ol-segmented-control-change', event => {
        const scope = /** @type {CustomEvent} */ (event).detail.value;
        const url = new URL(window.location.href);
        url.searchParams.set('scope', scope);
        history.replaceState(null, '', url);
        showScope(scope);
    });
    root.querySelector('.tasks-stats__door')?.addEventListener('ol-segmented-control-change', event => {
        state.door = /** @type {CustomEvent} */ (event).detail.value;
        const url = new URL(window.location.href);
        if (state.door === 'all') url.searchParams.delete('door');
        else url.searchParams.set('door', state.door);
        history.replaceState(null, '', url);
        showDoor();
        updateCards();
        drawMain();
        drawPanels();
    });
    root.querySelector('.tasks-stats__range')?.addEventListener('ol-segmented-control-change', event => {
        state.days = Number(/** @type {CustomEvent} */ (event).detail.value);
        drawMain();
        drawPanels();
    });
    root.querySelector('.tasks-stats__granularity')?.addEventListener('ol-segmented-control-change', event => {
        state.granularity = /** @type {CustomEvent} */ (event).detail.value;
        drawMain();
    });
    root.querySelector('.tasks-stats__window')?.addEventListener('ol-segmented-control-change', event => {
        const value = /** @type {CustomEvent} */ (event).detail.value;
        state.window = value === 'all' ? 'all' : Number(value);
        updateCards();
        drawMain();
    });

    /**
     * A card's value over the window ending today.
     * @param {string} name
     */
    function cardValues(name) {
        if (state.window === 'all') return allTimeValues(name);
        const metric = CARD_METRICS[name](state.window);
        const now = metric.total.at(-1);
        const covered = now && (metric.complete || []).every(daily => daily.slice(now.start, now.end + 1).every(v => v !== null));
        return { metric, value: covered ? (now?.value ?? null) : null, since: -1 };
    }

    /**
     * A card's value over every day it was counted, and the first of them. People can't be added up across days, so a
     * count of people, or a figure over one, has none. Nor do first-time editors, whose daily counts began after their 28-day ones.
     * @param {string} name
     */
    function allTimeValues(name) {
        const metric = CARD_METRICS[name](1);
        if (name === 'tasks_share') return { metric, ...allTimeShare() };
        const daily = metric.total.map(b => b.value);
        // Counts were stored as zeros for a while before Tasks opened.
        const since = daily.some(v => v) ? daily.findIndex(v => v) : daily.findIndex(v => v !== null);
        if (!metric.additive || since < 0) return { metric, value: null, since: -1 };
        return { metric, value: daily.reduce((a, v) => /** @type {number} */ (a) + (v ?? 0), 0), since };
    }

    // Card figures match the server's: whole numbers, and percentages to one decimal.
    const cardPercent = new Intl.NumberFormat(lang, { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 });
    const cardFormats = { ...formats, percent: (/** @type {number} */ v) => cardPercent.format(v / 100) };

    // Refill every card for the chosen window. The server renders the 28-day figures, so this runs only when the window changes.
    function updateCards() {
        /** @type {Record<string, number | null>} */
        const value = {};
        for (const name of Object.keys(METRICS)) value[name] = cardValues(name).value;
        const share = (/** @type {number | null} */ part, /** @type {number | null} */ whole) =>
            part !== null && whole ? cardPercent.format(part / whole) : null;
        const perEditor = value.edits !== null && value.editors ? numberFormat.format(value.edits / value.editors) : null;
        /** @type {Record<string, string | null | undefined>} */
        const details = {
            edits: perEditor && fmt(_('≈ %(count)s per editor'), { count: perEditor }),
            new_editors: (s => s && fmt(_('%(share)s of editors'), { share: s }))(share(value.new_editors, value.editors)),
            tasks_share:
                value.tasks_share !== null
                    ? (s => s && fmt(_('of edits · %(share)s of editors'), { share: s }))(share(value.tasks_editors, value.editors))
                    : '',
            saves: (s => s && fmt(_('%(share)s of all edits'), { share: s }))(share(value.saves, value.edits)),
            tasks_editors: (s => s && fmt(_('%(share)s of all editors'), { share: s }))(share(value.tasks_editors, value.editors)),
            saves_per_editor: perEditor && fmt(_('vs ≈ %(count)s edits per editor overall'), { count: perEditor }),
            not_found: (s => s && fmt(_('%(share)s of answers'), { share: s }))(
                share(value.not_found, value.not_found !== null && value.saves !== null ? value.not_found + value.saves : null)
            )
        };
        cards.forEach(card => {
            const name = card.dataset.metric || '';
            const { metric, value: now, since } = cardValues(name);
            const field = (/** @type {string} */ part) => /** @type {HTMLElement | null} */ (card.querySelector(`.tasks-stats__card-${part}`));
            const valueEl = field('value');
            if (valueEl) valueEl.textContent = now === null ? '—' : cardFormats[metric.format](now);
            const detailEl = field('detail');
            const splitBar = /** @type {HTMLElement | null} */ (card.querySelector('.tasks-stats__split'));
            if (splitBar) splitBar.hidden = state.window === 'all';
            if (state.window === 'all') {
                if (detailEl) {
                    detailEl.textContent =
                        since >= 0 ? fmt(_('Since %(date)s'), { date: fullFormat.format(dates[since]) }) : _('Counted for 7 or 28 days at a time only');
                }
            } else if (name === 'editors') {
                const [returning, firstTime] = metric.parts.map(part => part.buckets.at(-1)?.value ?? null);
                const split = /** @type {HTMLElement | null} */ (card.querySelector('.tasks-stats__split-first'));
                if (split && now) split.style.width = `${((firstTime ?? 0) / now) * 100}%`;
                if (detailEl) {
                    detailEl.textContent =
                        returning !== null && firstTime !== null
                            ? fmt(_('%(returning)s returning · %(first_time)s first-time'), {
                                  returning: numberFormat.format(returning),
                                  first_time: numberFormat.format(firstTime)
                              })
                            : '';
                }
            } else if (detailEl && details[name] !== undefined) {
                detailEl.textContent = details[name] || '';
            }
        });
    }

    // The server renders the cards for both doors.
    if (state.door !== 'all') updateCards();
    showScope(state.scope);
}

/**
 * A colour as `rgb(…)`, so it can take an alpha. Resolved through a probe so token chains and any colour syntax work.
 * @param {HTMLElement} root
 * @param {string} value
 */
export function resolveColor(root, value) {
    const probe = document.createElement('span');
    probe.style.color = value;
    probe.hidden = true;
    root.append(probe);
    const color = getComputedStyle(probe).color;
    probe.remove();
    return color;
}

/**
 * @param {string} rgb an `rgb(r, g, b)` string
 * @param {number} alpha
 */
export function withAlpha(rgb, alpha) {
    const [r, g, b] = rgb.match(/[\d.]+/g) || [];
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}
