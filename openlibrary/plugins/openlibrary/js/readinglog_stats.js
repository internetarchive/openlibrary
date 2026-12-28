// @ts-check
import { _, fmt, ngettext } from './i18n.js';
import { uniqBy } from './nonjquery_utils.js';
import { escapeHtml } from './utils.js';
import { BarController, BarElement, CategoryScale, Chart, LinearScale } from 'chart.js';
import ChartDataLabels from 'chartjs-plugin-datalabels';

Chart.register(BarController, BarElement, CategoryScale, LinearScale);

const ROW_HEIGHT = 28;
// Chart.js reserves this much above the first and below the last y-axis label
const AXIS_PADDING = 20;
// Room past the longest bar for its count
const COUNT_GUTTER = 32;

/**
 * Shorten a label with an ellipsis until it fits, so Chart.js doesn't clip it at the canvas edge
 * @param {CanvasRenderingContext2D} ctx
 * @param {string} label
 * @param {number} maxWidth
 */
function truncateToWidth(ctx, label, maxWidth) {
    ctx.save();
    ctx.font = `${Chart.defaults.font.size}px ${Chart.defaults.font.family}`;
    let text = label;
    while (text.length > 1 && ctx.measureText(text.length < label.length ? `${text}…` : text).width > maxWidth) {
        text = text.slice(0, -1);
    }
    ctx.restore();
    return text.length < label.length ? `${text.trimEnd()}…` : label;
}

/**
 * @typedef {object} Work
 * @property {string} key
 * @property {string} title
 * @property {string | null} [subtitle]
 * @property {Author[]} [authors]
 * @property {number | null} first_publish_year
 * @property {string | null} [first_publish_decade]
 * @property {string | null} [first_publish_century]
 */

/**
 * @typedef {object} Author
 * @property {string} key
 * @property {string} name
 */

/**
 * @typedef {object} Config
 * @property {Work[]} works
 * @property {Author[]} authors
 * @property {string} lang
 * @property {string} charts_selector
 */

/**
 * @typedef {object} ChartConfig
 * @property {'wd-chart' | 'work-chart'} type
 * @property {string} key
 * @property {string[]} [exclude]
 */

/**
 * @param {Work[]} works
 * @returns {string} HTML
 */
export function renderWorksList(works) {
    const items = works.map(work => {
        const title = work.subtitle ? `${work.title}: ${work.subtitle}` : work.title;
        const year = work.first_publish_year || '????';
        const yearTitle = fmt(_('First published in %(year)s'), { year });
        const authors = work.authors.map(author => `<a href="${escapeHtml(author.key)}">${escapeHtml(author.name)}</a>`).join(', ');
        const byline = fmt(escapeHtml(_('by %(name)s')), { name: authors });
        return `<li>
            <a class="works-list__title" href="${escapeHtml(work.key)}">${escapeHtml(title)}</a>
            <span title="${escapeHtml(yearTitle)}">(${escapeHtml(year)})</span>
            ${byline}
        </li>`;
    });
    return `<ul class="works-list">${items.join('')}</ul>`;
}

/**
 * @param {Work[]} works the works a chart leaves out
 * @param {number} total how many works there are in all
 * @returns {string} HTML
 */
export function renderExcludedWorks(works, total) {
    const count = works.length;
    if (!count) return '';
    const summary = fmt(ngettext('%(count)s work excluded due to missing data', '%(count)s works excluded due to missing data', count), { count });
    return `<details class="excluded-works">
        <summary class="excluded-works__summary"><meter value="${total - count}" max="${total}"></meter> ${escapeHtml(summary)}</summary>
        ${renderWorksList(works)}
    </details>`;
}

/**
 * @param {Config} config
 */
export function init(config) {
    const tokens = getComputedStyle(document.documentElement);
    const token = name => tokens.getPropertyValue(name).trim();
    const barColor = token('--color-chart-bar');
    const selectedBarColor = token('--color-chart-bar-selected');
    Chart.defaults.font.family = token('--font-family-body');
    Chart.defaults.font.size = parseInt(token('--font-size-body-small'), 10);
    Chart.defaults.color = token('--color-text-secondary');
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) Chart.defaults.animation = false;
    /** @type {Chart[]} */
    const charts = [];
    const selectedWorks = /** @type {HTMLDetailsElement} */ (document.querySelector('.selected-works'));
    const selectedWorksList = selectedWorks.querySelector('.selected-works__list');
    const selectedWorksHint = /** @type {HTMLElement} */ (selectedWorks.querySelector('.selected-works__hint'));
    const selectedWorksHeading = /** @type {HTMLElement} */ (selectedWorks.querySelector('.selected-works__heading'));
    const selectedWorksSelection = selectedWorks.querySelector('.selected-works__selection');
    // With nothing selected the panel has nothing to show, so its header shouldn't open it
    selectedWorks.querySelector('summary').addEventListener('click', event => {
        if (!selected) event.preventDefault();
    });
    /** @type {{chart: Chart, index: number} | null} */
    let selected = null;

    /**
     * Select one bar (or none) across every chart, since the works list shows a single selection
     * @param {Chart} [selectedChart]
     * @param {number} [selectedIndex]
     * @param {[string, Work[]]} [bar] the selected bar's label and works
     */
    function selectBar(selectedChart, selectedIndex, bar) {
        selected = selectedChart ? { chart: selectedChart, index: selectedIndex } : null;
        for (const chart of charts) {
            const dataset = chart.data.datasets[0];
            dataset.backgroundColor = dataset.data.map((count, i) => (chart === selectedChart && i === selectedIndex ? selectedBarColor : barColor));
            chart.update('none');
        }
        // The full label, since the chart axis may show it shortened
        selectedWorksSelection.textContent = bar ? `${bar[0]} (${bar[1].length})` : '';
        selectedWorksHint.hidden = Boolean(bar);
        selectedWorksHeading.hidden = !bar;
        selectedWorksList.innerHTML = bar ? renderWorksList(bar[1]) : '';
        // Open the panel to show a new selection, and collapse it when the selection is cleared
        selectedWorks.open = Boolean(bar);
    }
    const authors_by_id = Object.fromEntries(config.authors.map(a => [a.key, a]));

    /**
     *
     * @param {Config} pageConfig
     * @param {ChartConfig} chartConfig
     * @param {Element} container
     * @param {HTMLCanvasElement} canvas
     */
    function createWorkChart(pageConfig, chartConfig, container, canvas) {
        /** @type {{[key: string]: Work[]}} */
        const grouped = {};
        /** @type {Work[]} */
        const excluded = [];

        for (const work of pageConfig.works) {
            const result = getPath(work, chartConfig.key);
            const allKeys = Array.isArray(result) ? result : result ? [result] : [];
            const validKeys = [...new Set(allKeys.filter(key => key !== undefined && !chartConfig.exclude?.includes(key)))];
            if (!validKeys.length) {
                excluded.push(work);
                continue;
            }
            for (const key of validKeys) {
                grouped[key] = grouped[key] || [];
                grouped[key].push(work);
            }
        }

        const bars = Object.entries(grouped)
            .sort((a, b) => b[1].length - a[1].length)
            .slice(0, 20);
        // Let Chart.js size the canvas to the wrapper so its click hit-testing matches what is drawn
        /** @type {HTMLElement} */ (canvas.parentElement).style.height = `${bars.length * ROW_HEIGHT + AXIS_PADDING}px`;
        canvas.setAttribute('role', 'img');
        const title = container.closest('section')?.querySelector('h3')?.textContent.trim() ?? '';
        canvas.setAttribute('aria-label', `${title}: ${bars.map(([label, works]) => `${label} (${works.length})`).join(', ')}`);
        const chart = new Chart(canvas, {
            type: 'bar',
            plugins: [ChartDataLabels],
            data: {
                labels: bars.map(b => b[0]),
                datasets: [
                    {
                        backgroundColor: barColor,
                        hoverBackgroundColor: selectedBarColor,
                        borderRadius: 4,
                        maxBarThickness: 20,
                        categoryPercentage: 0.7,
                        barPercentage: 1,
                        data: bars.map(b => b[1].length)
                    }
                ]
            },
            options: {
                indexAxis: 'y',
                maintainAspectRatio: false,
                layout: { padding: { right: COUNT_GUTTER } },
                scales: {
                    x: { display: false },
                    y: {
                        grid: { display: false },
                        border: { display: false },
                        ticks: {
                            // Chart.js caps the label column at half the width left after layout padding;
                            // leave room for the tick padding inside it
                            callback(value) {
                                return truncateToWidth(this.ctx, this.getLabelForValue(Number(value)), (this.chart.width - COUNT_GUTTER) / 2 - 12);
                            }
                        }
                    }
                },
                // Pick the nearest bar by height, so a tap anywhere across a row counts, not just on the bar
                interaction: { axis: 'y', intersect: false },
                // Leave out Chart.js's default touchstart/touchmove: they hover-highlight whatever bar a scroll
                // starts on, and touch never sends the mouseout that would clear it. Taps still arrive as clicks.
                events: ['mousemove', 'mouseout', 'click'],
                onHover: (e, elements) => {
                    canvas.style.cursor = elements.length ? 'pointer' : 'default';
                },
                onClick: (e, [chartEl]) => {
                    // Tapping the selected bar again clears the selection
                    if (!chartEl || (selected?.chart === chart && selected.index === chartEl.index)) {
                        selectBar();
                    } else {
                        selectBar(chart, chartEl.index, bars[chartEl.index]);
                    }
                },
                plugins: {
                    tooltip: { enabled: false },
                    datalabels: {
                        color: token('--color-text'),
                        font: { weight: 600 },
                        anchor: 'end',
                        align: 'end',
                        offset: 4
                    }
                }
            }
        });
        charts.push(chart);

        container.insertAdjacentHTML('beforeend', renderExcludedWorks(excluded, pageConfig.works.length));
    }

    const defaultFieldRender = field => `OPTIONAL { ?x ${field.relation} ?${field.name}. }`;

    const SPARQL_FIELDS = [
        { name: 'sex', type: 'uri', relation: 'wdt:P21' },
        { name: 'dob', type: 'literal', relation: 'wdt:P569' },
        { name: 'country_of_citizenship', type: 'uri', relation: 'wdt:P27' },
        {
            name: 'country_of_birth',
            type: 'uri',
            relation: 'wdt:P19/wdt:P131*/wdt:P17',
            render: field => `
                OPTIONAL {
                    ?x ${field.relation} ?${field.name}.
                    OPTIONAL { ?country_of_birth wdt:P571 ?country_inception. }
                    OPTIONAL { ?country_of_birth wdt:P576 ?country_dissolution. }
                }
                # Limit to modern-day countries or the country that existed at the time
                # of the author's birth
                FILTER(!BOUND(?country_dissolution) || !BOUND(?dob) || (?dob >= ?country_inception && ?dob <= ?country_dissolution) ).
            `
        }
    ];

    function buildSparql(authors) {
        return `
            SELECT DISTINCT ?x ?xLabel ?olid
                ${SPARQL_FIELDS.map(f => `?${f.name} ${f.type === 'uri' ? `?${f.name}Label ` : ''}`).join('')}
            WHERE {
              VALUES ?olids { ${authors.map(a => `"${a.key.split('/')[2]}"`).join(' ')} }
              ?x wdt:P648 ?olids;
                 wdt:P648 ?olid.

              ${SPARQL_FIELDS.map(f => (f.render || defaultFieldRender)(f)).join('\n')}

              SERVICE wikibase:label { bd:serviceParam wikibase:language "[AUTO_LANGUAGE],${config.lang},en". }
            }
        `;
    }

    document.getElementById('wd-query-sample').href = `https://query.wikidata.org/#${encodeURIComponent(buildSparql(config.authors.slice(0, 20)))}`;

    const wdPromise = fetch('https://query.wikidata.org/sparql?format=json', {
        method: 'POST',
        body: new URLSearchParams({ query: buildSparql(config.authors) })
    })
        .then(r => r.json())
        .then(resp => {
            const bindings = resp.results.bindings;
            const grouped = {};
            for (const binding of bindings) {
                const qid = binding.x.value.split('/')[4];
                (grouped[qid] = grouped[qid] || []).push(binding);
            }
            const records = Object.entries(grouped).map(([qid, group]) => {
                const record = { qid, olids: [...new Set(group.map(x => x.olid.value))] };
                // { qid: Q123, olids: [ { value: }, {value: }], blah: [ {value:}, {value:} ], blahLabel: [{value:}, {value:},
                for (const { name, type } of SPARQL_FIELDS) {
                    if (type === 'uri') {
                        // need to dedupe whilst keeping labels in mind
                        const deduped = uniqBy(
                            group.filter(x => x[name]).map(x => ({ [name]: x[name], [`${name}Label`]: x[`${name}Label`] })),
                            x => x[name].value
                        );
                        record[name] = deduped.map(x => x[name]);
                        record[`${name}Label`] = deduped.map(x => x[`${name}Label`]);
                    } else {
                        record[name] = uniqBy(
                            group.map(x => x[name]),
                            x => x?.value
                        );
                    }
                }
                return record;
            });

            for (const record of records) {
                for (const olid of record.olids) {
                    if (`/authors/${olid}` in authors_by_id) {
                        authors_by_id[`/authors/${olid}`].wd = record;
                    }
                }
            }
        });

    // Add full authors to the works objects for easy reference
    for (const work of config.works) {
        work.authors = work.author_keys.map(key => authors_by_id[key]);
        work.first_publish_decade = work.first_publish_year ? `${Math.floor(work.first_publish_year / 10) * 10}s` : null;
        work.first_publish_century = work.first_publish_year ? `${Math.floor(work.first_publish_year / 100) * 100}s` : null;
    }

    for (const container of document.querySelectorAll(config.charts_selector)) {
        const chartConfig = JSON.parse(container.dataset['config']);
        const wrapper = document.createElement('div');
        wrapper.style.position = 'relative';
        const canvas = document.createElement('canvas');
        wrapper.append(canvas);
        container.append(wrapper);

        // Wait for the web font so canvas text isn't drawn in the fallback face
        if (chartConfig.type === 'work-chart') {
            document.fonts.ready.then(() => createWorkChart(config, chartConfig, container, canvas));
        } else if (chartConfig.type === 'wd-chart') {
            Promise.all([wdPromise, document.fonts.ready]).then(() => createWorkChart(config, chartConfig, container, canvas));
        }
    }
}

/**
 * @param {object} obj
 * @param {string} key
 * @return {any}
 */
function getPath(obj, key) {
    /**
     * @param {object} node
     * @param {string[]} param1
     * @return {any}
     */
    function main(node, [head, ...rest]) {
        if (node === undefined) return undefined;
        if (!head) return node;
        if (head.endsWith('[]')) return node[head.slice(0, -2)].flatMap(x => main(x, rest));
        return main(node[head], rest);
    }
    return main(obj, key.split('.'));
}
