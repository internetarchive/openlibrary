import { expect, test, vi } from 'vitest';
import { Chart } from 'chart.js';
import { init } from '../../openlibrary/plugins/openlibrary/js/readinglog_stats.js';

function renderChart(labels) {
    document.documentElement.style.cssText = `
        --font-size-body-small: 12px;
        --font-family-body: sans-serif;
        --color-text-secondary: #555;
        --color-chart-bar: #f08;
        --color-chart-bar-selected: #a06;
        --color-text: #222;
    `;
    document.body.innerHTML = `
        <a id="wd-query-sample" href=""></a>
        <div class="readinglog-charts__plot" data-config='{"type":"work-chart","key":"authors[].name"}'></div>
        <details class="selected-works">
            <summary class="selected-works__summary">
                <span class="selected-works__hint">Hint</span>
                <span class="selected-works__heading" hidden>Matching works · <span class="selected-works__selection"></span></span>
            </summary>
            <div class="selected-works__body"><div class="selected-works__list"></div></div>
        </details>
    `;
    window.fetch = async () => ({ json: async () => ({ results: { bindings: [] } }) });
    const authors = labels.map((label, i) => ({ key: `/authors/OL${i}A`, name: label }));
    const works = labels.map((_, i) => ({
        key: `/works/OL${i}W`,
        title: `Book ${i}`,
        first_publish_year: 2000,
        author_keys: [`/authors/OL${i}A`]
    }));
    init({ works, authors, lang: 'en', charts_selector: '.readinglog-charts__plot' });
}

async function firstBar(labels) {
    renderChart(labels);
    await vi.waitFor(() => expect(Chart.getChart(document.querySelector('canvas'))).toBeTruthy());
    const chart = Chart.getChart(document.querySelector('canvas'));
    return { height: chart.getDatasetMeta(0).data[0].height, chartArea: chart.chartArea };
}

test('a chart with one bar draws it as tall as bars in a multi-bar chart', async () => {
    const single = await firstBar(['Only Author']);
    const multiple = await firstBar(['Author A', 'Author B', 'Author C', 'Author D']);
    expect(Math.abs(single.height - multiple.height)).toBeLessThan(1);
    expect(single.height).toBeGreaterThan(18);
});
