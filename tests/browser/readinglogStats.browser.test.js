import { Chart } from 'chart.js';
import { afterEach, expect, test, vi } from 'vitest';
import { page } from 'vitest/browser';
import { init } from '../../openlibrary/plugins/openlibrary/js/readinglog_stats.js';

afterEach(() => {
    document.querySelectorAll('canvas').forEach(canvas => Chart.getChart(canvas)?.destroy());
    document.body.replaceChildren();
    vi.restoreAllMocks();
});

test('a single bar is as thick as a bar in a multi-row chart', async () => {
    vi.spyOn(window, 'fetch').mockResolvedValue(Response.json({ results: { bindings: [] } }));
    document.body.innerHTML = `<style>
        :root { --font-size-body-small: 12px; --font-family-body: sans-serif; }
    </style>
    <main style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 24px; max-width: 880px; padding: 16px; font-family: sans-serif">
        <section><h3>Works by Decade Published</h3><div class="plot" data-config='{"type":"work-chart","key":"first_publish_decade"}'></div></section>
        <section><h3>Most Read Authors</h3><div class="plot" data-config='{"type":"work-chart","key":"authors[].name"}'></div></section>
    </main>
    <a id="wd-query-sample"></a>
    <details class="selected-works">
        <summary><span class="selected-works__hint"></span><span class="selected-works__heading"><span class="selected-works__selection"></span></span></summary>
        <div class="selected-works__list"></div>
    </details>`;

    const authors = ['Octavia Butler', 'Ursula Le Guin', 'Toni Morrison', 'James Baldwin'].map((name, index) => ({ key: `/authors/OL${index}A`, name }));
    const works = authors.map((author, index) => ({ key: `/works/OL${index}W`, title: `Work ${index}`, first_publish_year: 1970, author_keys: [author.key] }));
    init({ authors, works, lang: 'en', charts_selector: '.plot' });

    await expect.element(page.getByRole('img', { name: /Works by Decade Published/ })).toBeVisible();
    await expect.element(page.getByRole('img', { name: /Most Read Authors/ })).toBeVisible();
    const [single, multiple] = Array.from(document.querySelectorAll('canvas'), canvas => Chart.getChart(canvas).getDatasetMeta(0).data);
    expect(single).toHaveLength(1);
    expect(multiple).toHaveLength(4);
    expect(single[0].height).toBeCloseTo(multiple[0].height, 0);
});
